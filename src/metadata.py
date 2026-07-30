"""Metadata normalization helpers.

Copyright (c) jmathai/immich-exif contributors.
Hardened implementation retains upstream attribution; see README.md.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


ISO_DATETIME_RE = re.compile(
    r"^(?P<date>\d{4}-\d{2}-\d{2})[T ]"
    r"(?P<time>\d{2}:\d{2}:\d{2})"
    r"(?:\.(?P<fraction>\d+))?"
    r"(?P<offset>Z|[+-]\d{2}:?\d{2})?$"
)
FIXED_ZONE_RE = re.compile(
    r"^(?:(?:UTC|GMT)\s*)?(?P<sign>[+-])(?P<hours>\d{1,2})(?::?(?P<minutes>\d{2}))?$",
    re.IGNORECASE,
)


class MetadataValidationError(ValueError):
    """Raised when API metadata cannot be represented safely."""


def _canonical_offset(offset: str) -> str:
    if offset == "Z":
        return "+00:00"
    if offset and ":" not in offset:
        return f"{offset[:3]}:{offset[-2:]}"
    return offset


def _offset_text(delta: timedelta) -> str:
    seconds = int(delta.total_seconds())
    if seconds % 60:
        raise MetadataValidationError("timezone offset includes unsupported seconds")
    sign = "+" if seconds >= 0 else "-"
    minutes = abs(seconds) // 60
    hours, minutes = divmod(minutes, 60)
    if hours > 14 or (hours == 14 and minutes != 0):
        raise MetadataValidationError("timezone offset is outside the EXIF range")
    return f"{sign}{hours:02d}:{minutes:02d}"


def parse_immich_datetime(value: str, *, field: str) -> Dict[str, Any]:
    """Parse ISO text while retaining arbitrary fractional precision.

    ``localDateTime`` is serialized with ``Z`` by Immich because PostgreSQL and
    the API transport use a date-time value, but its fields are explicitly a
    timezone-agnostic wall clock. Callers therefore choose whether the parsed
    offset is instant semantics or merely transport representation.
    """
    if not isinstance(value, str) or not value.strip():
        raise MetadataValidationError(f"{field} must be a non-empty string")
    raw = value.strip()
    match = ISO_DATETIME_RE.fullmatch(raw)
    if not match:
        raise MetadataValidationError(f"unsupported {field} format: {value!r}")

    date_part = match.group("date")
    time_part = match.group("time")
    fraction = match.group("fraction") or ""
    offset = _canonical_offset(match.group("offset") or "")
    validation = f"{date_part}T{time_part}"
    if fraction:
        validation += "." + fraction[:6].ljust(6, "0")
    if offset:
        validation += offset
    try:
        parsed = datetime.fromisoformat(validation)
    except ValueError as exc:
        raise MetadataValidationError(f"invalid {field}: {value!r}") from exc

    return {
        "source": raw,
        "date": date_part,
        "time": time_part,
        "fraction": fraction,
        "offset": offset,
        "datetime": parsed,
        "exif": f"{date_part.replace('-', ':')} {time_part}",
    }


def _timezone_offset(time_zone: str, instant: datetime) -> str:
    """Resolve Immich's fixed (UTC-7) or IANA timezone at the source instant."""
    value = time_zone.strip()
    if not value:
        raise MetadataValidationError("exifInfo.timeZone must not be empty")
    if value.upper() in {"UTC", "GMT", "Z", "ETC/UTC"}:
        return "+00:00"
    fixed = FIXED_ZONE_RE.fullmatch(value)
    if fixed:
        hours = int(fixed.group("hours"))
        minutes = int(fixed.group("minutes") or "0")
        if minutes > 59:
            raise MetadataValidationError(f"invalid exifInfo.timeZone: {time_zone!r}")
        delta = timedelta(hours=hours, minutes=minutes)
        if fixed.group("sign") == "-":
            delta = -delta
        return _offset_text(delta)
    try:
        zone = ZoneInfo(value)
    except ZoneInfoNotFoundError as exc:
        raise MetadataValidationError(f"unsupported exifInfo.timeZone: {time_zone!r}") from exc
    aware_instant = instant if instant.tzinfo else instant.replace(tzinfo=timezone.utc)
    offset = aware_instant.astimezone(zone).utcoffset()
    if offset is None:
        raise MetadataValidationError(f"could not resolve exifInfo.timeZone: {time_zone!r}")
    return _offset_text(offset)


def _derive_offset(source_instant: datetime, local_wall: datetime) -> Optional[str]:
    """Derive a fixed offset from Immich's instant and wall-clock pair.

    A zero delta is deliberately not asserted as UTC without an explicit
    ``timeZone``: equal values can also mean that the source file lacked zone
    data and Immich stored its wall clock as UTC.
    """
    if source_instant.tzinfo is None:
        return None
    instant_utc = source_instant.astimezone(timezone.utc).replace(tzinfo=None)
    local_naive = local_wall.replace(tzinfo=None)
    delta = local_naive - instant_utc
    if delta == timedelta(0):
        return None
    try:
        return _offset_text(delta)
    except MetadataValidationError:
        return None


def normalize_asset_datetime(
    source_value: str,
    local_value: str,
    time_zone: Optional[str] = None,
) -> Dict[str, Any]:
    """Build separate photo-wall-clock and QuickTime-instant representations."""
    source = parse_immich_datetime(source_value, field="exifInfo.dateTimeOriginal")
    local = parse_immich_datetime(local_value, field="asset.localDateTime")

    source_dt: datetime = source["datetime"]
    if source_dt.tzinfo is None:
        # Current Immich emits a normalized instant. If an old/partial payload
        # does not, it is unsuitable for UTC QuickTime conversion.
        video_utc = source["exif"]
        source_instant = source_dt.replace(tzinfo=timezone.utc)
    else:
        source_instant = source_dt.astimezone(timezone.utc)
        video_utc = source_instant.strftime("%Y:%m:%d %H:%M:%S")

    derived_offset = _derive_offset(source_dt, local["datetime"])
    if time_zone is not None:
        photo_offset = _timezone_offset(str(time_zone), source_instant)
        if derived_offset and derived_offset != photo_offset:
            raise MetadataValidationError(
                "exifInfo.timeZone conflicts with the source-instant/local-wall-clock pair: "
                f"{photo_offset} != {derived_offset}"
            )
        offset_source = "timeZone"
    else:
        photo_offset = derived_offset
        offset_source = "instant-vs-local" if photo_offset else None

    return {
        "source": source["source"],
        "local_source": local["source"],
        "photo_local": local["exif"],
        "photo_fraction": local["fraction"],
        "photo_offset": photo_offset or "",
        "offset_source": offset_source,
        "video_utc": video_utc,
        "video_fraction": source["fraction"],
    }


def normalize_immich_datetime(value: str) -> Dict[str, Any]:
    """Compatibility helper for tests/callers with a true local+instant value.

    New asset mapping must use :func:`normalize_asset_datetime`, because Immich
    2.7's ``dateTimeOriginal`` alone no longer carries the desired photo wall
    clock.
    """
    parsed = parse_immich_datetime(value, field="dateTimeOriginal")
    return normalize_asset_datetime(value, value, parsed["offset"] or None)


def map_asset_metadata(asset: Dict[str, Any], albums: list[str]) -> Dict[str, Any]:
    """Map an Immich asset payload to explicit, state-safe metadata.

    Date presence is represented separately from its value. An absent
    ``dateTimeOriginal`` means preserve; explicit null/empty means clear. A set
    date requires ``asset.localDateTime`` so photo EXIF receives Immich's local
    wall clock instead of the normalized UTC instant.
    """
    exif_info = asset.get("exifInfo") or {}
    if not isinstance(exif_info, dict):
        raise MetadataValidationError("asset exifInfo must be an object or null")

    if "dateTimeOriginal" not in exif_info:
        date_action = "preserve"
        normalized_date = None
    else:
        raw_date = exif_info.get("dateTimeOriginal")
        if raw_date is None or raw_date == "":
            date_action = "clear"
            normalized_date = None
        else:
            local_date = asset.get("localDateTime")
            if not local_date:
                raise MetadataValidationError(
                    "asset.localDateTime is required when exifInfo.dateTimeOriginal is set"
                )
            date_action = "set"
            normalized_date = normalize_asset_datetime(
                str(raw_date), str(local_date), exif_info.get("timeZone")
            )

    return {
        "albums": sorted({str(album) for album in (albums or []) if str(album)}),
        "is_favorite": bool(asset.get("isFavorite", False)),
        "description": str(exif_info.get("description") or ""),
        "latitude": exif_info.get("latitude"),
        "longitude": exif_info.get("longitude"),
        "date_action": date_action,
        "date_time": normalized_date,
        "original_path": str(asset.get("originalPath") or ""),
    }
