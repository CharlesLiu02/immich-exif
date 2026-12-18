"""Validated, backed-up ExifTool metadata operations."""
from __future__ import annotations

import hashlib
import json
import logging
import mimetypes
import os
import re
import shlex
import shutil
import stat
import subprocess
import time
import unicodedata
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


class ExifToolError(RuntimeError):
    """ExifTool failed or returned an unverifiable result."""


class UnsupportedFormatError(ValueError):
    """A file is not safe/supported for metadata writes."""


@dataclass
class WriteResult:
    ok: bool
    status: str
    changed_fields: List[str] = field(default_factory=list)
    backup_path: Optional[str] = None
    message: str = ""


@dataclass(frozen=True)
class PayloadDigest:
    """A format-aware digest of media essence, excluding mutable metadata."""

    method: str
    digest: str


@dataclass(frozen=True)
class GpsCoordinates:
    """Expected ISO 6709 GPSCoordinates value for readback verification."""

    latitude: float
    longitude: float
    altitude: Optional[float] = None


class ExifWriter:
    """Plan and perform narrowly-owned metadata changes.

    Album additions are represented by safe top-level values in the canonical
    ``XMP-digiKam:TagsList`` field. Album removals never remove file tags, and
    unrelated flat or hierarchical tag values are always preserved.
    """

    PHOTO_EXTENSIONS = {
        ".jpg", ".jpeg", ".png", ".webp", ".tiff", ".tif", ".heic",
        ".heif", ".dng", ".cr2", ".nef", ".arw",
    }
    VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v", ".3gp"}
    # ExifTool cannot write EXIF GPS into QuickTime containers. Video location
    # lives in ISO 6709 GPSCoordinates atoms: Apple writes Keys, Android/other
    # cameras write UserData (and occasionally ItemList). Keys is always
    # written; the others are updated only when already present so no reader
    # sees a stale coordinate.
    VIDEO_GPS_PRIMARY = "Keys:GPSCoordinates"
    VIDEO_GPS_OPTIONAL = ("UserData:GPSCoordinates", "ItemList:GPSCoordinates")
    # Device capture dates that Immich (DateTimeOriginal > CreationDate >
    # CreateDate) and most readers prefer over QuickTime:CreateDate. A date edit
    # must update whichever of these the file already carries.
    VIDEO_CAPTURE_DATE_TAGS = ("Keys:CreationDate", "UserData:DateTimeOriginal")
    ALBUM_TAG = "XMP-digiKam:TagsList"
    # Safe roots are deliberately ASCII. This makes the display-name transform
    # reversible and prevents Unicode punctuation or slash-like characters from
    # creating surprising roots in the manual tag-to-album synchronizer.
    SAFE_ALBUM_ROOT = re.compile(r"[a-z0-9]+(?:_[a-z0-9]+)*")
    RESTORE_ATTEMPTS = 5
    RESTORE_RETRY_DELAY = 0.1
    WRITE_ATTEMPTS = 2
    WRITE_RETRY_DELAY = 0.25
    # AVI/MKV/WebM/GIF are intentionally excluded: ExifTool commonly cannot
    # update the requested standard fields safely/in-place for those containers.

    def __init__(
        self,
        mode: str = "dry-run",
        backup_dir: Optional[str] = None,
        exiftool_path: str = "exiftool",
        ffmpeg_path: str = "ffmpeg",
        ffprobe_path: str = "ffprobe",
        write_albums: bool = True,
    ):
        if mode not in {"dry-run", "baseline", "write"}:
            raise ValueError(f"invalid operation mode: {mode}")
        self.mode = mode
        self.backup_dir = backup_dir
        self.exiftool_path = exiftool_path
        self.ffmpeg_path = ffmpeg_path
        self.ffprobe_path = ffprobe_path
        self.write_albums = write_albums
        if mode == "write" and not backup_dir:
            raise ValueError("write mode requires a backup directory")
        if mode == "write":
            self._assert_no_retained_transactions()

    def _assert_no_retained_transactions(self) -> None:
        """Block writes while any prior transaction requires operator recovery."""
        backup_root = Path(str(self.backup_dir)).expanduser()
        if not backup_root.exists():
            return
        if not backup_root.is_dir():
            raise ExifToolError(f"backup directory is not a directory: {backup_root}")

        artifacts: list[Path] = []

        def walk_error(exc: OSError) -> None:
            raise ExifToolError(
                f"cannot inspect backup directory for retained transactions: {exc}"
            ) from exc

        for directory, _subdirectories, filenames in os.walk(
            backup_root, onerror=walk_error, followlinks=False
        ):
            artifacts.extend(
                Path(directory) / name
                for name in filenames
                if name.endswith((".bak", ".bak.json"))
            )
        if artifacts:
            preview = ", ".join(str(path) for path in sorted(artifacts)[:3])
            remainder = len(artifacts) - 3
            suffix = f" (+{remainder} more)" if remainder > 0 else ""
            raise ExifToolError(
                "retained transaction artifact blocks write mode until operator "
                f"recovery: {preview}{suffix}"
            )

    def classify_file(self, file_path: str) -> str:
        path = Path(file_path)
        try:
            info = path.lstat()
        except FileNotFoundError as exc:
            raise UnsupportedFormatError(f"file does not exist: {file_path}") from exc
        if stat.S_ISLNK(info.st_mode):
            raise UnsupportedFormatError(f"symbolic links are not writable: {file_path}")
        if not stat.S_ISREG(info.st_mode):
            raise UnsupportedFormatError(f"not a regular file: {file_path}")
        ext = path.suffix.lower()
        if ext in self.PHOTO_EXTENSIONS:
            return "photo"
        if ext in self.VIDEO_EXTENSIONS:
            return "video"
        guessed = mimetypes.guess_type(path.name)[0] or "unknown"
        raise UnsupportedFormatError(
            f"unsupported metadata-write format {ext or '<none>'} ({guessed}): {file_path}"
        )

    def is_supported_file(self, file_path: str) -> bool:
        try:
            self.classify_file(file_path)
            return True
        except UnsupportedFormatError:
            return False

    @staticmethod
    def root_to_album_name(root: str) -> str:
        """Equivalent to photo-helper's root display-name conversion."""
        return (
            " ".join(word.capitalize() for word in root.split("_"))
            if "_" in root and " " not in root
            else root
        )

    @classmethod
    def album_name_to_root(cls, album_name: str) -> str:
        """Map an Immich display name to one safe, reversible tag root.

        NFKC/casefold and whitespace-to-underscore provide deterministic input
        normalization. A root is accepted only when photo-helper's inverse
        display mapping reproduces the normalized album name case-insensitively.
        This rejects punctuation, hierarchy separators, repeated/edge spacing,
        non-ASCII roots, and already-snake-cased multiword display names whose
        meaning would be ambiguous after title conversion.
        """
        if not isinstance(album_name, str):
            raise ValueError("album name must be a string")
        normalized = unicodedata.normalize("NFKC", album_name.strip()).casefold()
        root = re.sub(r"\s", "_", normalized)
        if not normalized or not cls.SAFE_ALBUM_ROOT.fullmatch(root):
            raise ValueError(
                f"unsafe album name cannot map to a reversible tag root: {album_name!r}"
            )
        round_trip = unicodedata.normalize(
            "NFKC", cls.root_to_album_name(root).strip()
        ).casefold()
        if round_trip != normalized:
            raise ValueError(
                f"ambiguous album name does not round-trip through tag root {root!r}: "
                f"{album_name!r}"
            )
        return root

    @staticmethod
    def _as_list(value: Any) -> List[str]:
        if value is None:
            return []
        if isinstance(value, list):
            return [str(item) for item in value if str(item)]
        return [str(value)] if str(value) else []

    def read_metadata(self, file_path: str) -> Dict[str, Any]:
        """Read the exact tags this program can own. This never writes."""
        self.classify_file(file_path)
        command = [
            self.exiftool_path, "-j", "-G1", "-n", "-api", "QuickTimeUTC=1",
            f"-{self.ALBUM_TAG}", "-XMP:Rating", "-QuickTime:Rating",
            "-EXIF:ImageDescription", "-XMP-dc:Description", "-QuickTime:Description",
            "-ItemList:Description",
            "-EXIF:GPSLatitude", "-EXIF:GPSLongitude", "-EXIF:GPSLatitudeRef", "-EXIF:GPSLongitudeRef",
            "-EXIF:DateTimeOriginal", "-EXIF:CreateDate",
            "-EXIF:OffsetTimeOriginal", "-EXIF:OffsetTimeDigitized",
            "-EXIF:SubSecTimeOriginal", "-EXIF:SubSecTimeDigitized",
            "-QuickTime:CreateDate", "-QuickTime:ModifyDate",
            f"-{self.VIDEO_GPS_PRIMARY}", *(f"-{tag}" for tag in self.VIDEO_GPS_OPTIONAL),
            *(f"-{tag}" for tag in self.VIDEO_CAPTURE_DATE_TAGS),
            "-Composite:GPSLatitude", "-Composite:GPSLongitude", file_path,
        ]
        completed = subprocess.run(command, capture_output=True, text=True, check=False)
        if completed.returncode != 0:
            raise ExifToolError(
                f"ExifTool read failed ({completed.returncode}): {completed.stderr.strip()}"
            )
        try:
            payload = json.loads(completed.stdout)
        except json.JSONDecodeError as exc:
            raise ExifToolError("ExifTool read returned invalid JSON") from exc
        if not isinstance(payload, list) or len(payload) != 1 or not isinstance(payload[0], dict):
            raise ExifToolError(f"ExifTool read returned {len(payload) if isinstance(payload, list) else 'invalid'} records")
        record = payload[0]
        if record.get("SourceFile") != file_path:
            raise ExifToolError("ExifTool readback SourceFile mismatch")
        return record

    @staticmethod
    def _tag(record: Dict[str, Any], *names: str) -> Any:
        """Resolve family names against ExifTool's concrete group names.

        ``-G1`` reports e.g. ``ExifIFD:DateTimeOriginal`` for a requested
        ``EXIF:DateTimeOriginal``. Family-aware matching avoids accidentally
        selecting a same-named QuickTime or XMP tag during verification.
        """
        for name in names:
            if name in record:
                return record[name]
        matches = []
        for requested in names:
            family, tag = requested.split(":", 1)
            for key, value in record.items():
                group, actual_tag = key.split(":", 1) if ":" in key else ("", key)
                if actual_tag != tag:
                    continue
                family_match = (
                    (family == "EXIF" and group in {"IFD0", "ExifIFD", "GPS"})
                    or (family == "XMP" and group.startswith("XMP-"))
                    or (family.startswith("XMP-") and group == family)
                    or group == family
                )
                if family_match:
                    matches.append(value)
        return matches[0] if len(matches) == 1 else None

    def _build_plan(
        self,
        metadata: Dict[str, Any],
        previous_metadata: Optional[Dict[str, Any]],
        is_video: bool,
        existing: Dict[str, Any],
    ) -> tuple[List[str], List[str], Dict[str, Any]]:
        previous = previous_metadata or {}
        args: List[str] = []
        changed: List[str] = []
        expected: Dict[str, Any] = {}

        current_albums = sorted(set(self._as_list(metadata.get("albums"))), key=str.casefold)
        previous_albums = sorted(set(self._as_list(previous.get("albums"))), key=str.casefold)
        if current_albums != previous_albums:
            removed = sorted(set(previous_albums) - set(current_albums), key=str.casefold)
            added = sorted(set(current_albums) - set(previous_albums), key=str.casefold)
            for album in removed:
                logger.warning(
                    "Album removed from Immich membership but file tags are additions-only; "
                    "preserving album=%r and descendants because tag-derived membership may "
                    "re-add the album",
                    album,
                )
            if self.write_albums:
                # Validate every addition before any backup can be created. A
                # rename is removal+addition, so only its new name needs a root.
                album_roots = {
                    album: self.album_name_to_root(album) for album in added
                }
                if len(set(album_roots.values())) != len(album_roots):
                    raise ValueError(
                        "ambiguous album additions map to the same tag root: "
                        f"{album_roots!r}"
                    )
                existing_tags = self._as_list(self._tag(existing, self.ALBUM_TAG))
                missing_roots = [
                    root
                    for root in album_roots.values()
                    if not any(tag == root or tag.startswith(f"{root}/") for tag in existing_tags)
                ]
                for root in missing_roots:
                    args.append(f"-{self.ALBUM_TAG}+={root}")
            else:
                missing_roots = []
                if added:
                    logger.info(
                        "Album writeback disabled; advancing state without TagsList update "
                        "for additions=%r",
                        added,
                    )
            if missing_roots:
                changed.append("albums")
                expected[self.ALBUM_TAG] = [*existing_tags, *missing_roots]

        if metadata.get("is_favorite", False) != previous.get("is_favorite", False):
            tag = "QuickTime:Rating" if is_video else "XMP:Rating"
            value = 5 if metadata.get("is_favorite", False) else None
            args.append(f"-{tag}={'' if value is None else value}")
            expected[tag] = value
            changed.append("is_favorite")

        current_desc = str(metadata.get("description") or "")
        previous_desc = str(previous.get("description") or "")
        if current_desc != previous_desc:
            # ExifTool writes QuickTime:Description into the ItemList group for
            # MP4/MOV. Verify that concrete standard container location.
            tags = ["ItemList:Description"] if is_video else [
                "EXIF:ImageDescription", "XMP-dc:Description"
            ]
            for tag in tags:
                args.append(f"-{tag}={current_desc}")
                expected[tag] = current_desc or None
            changed.append("description")

        coordinates = (metadata.get("latitude"), metadata.get("longitude"))
        previous_coordinates = (previous.get("latitude"), previous.get("longitude"))
        if coordinates != previous_coordinates:
            if (coordinates[0] is None) != (coordinates[1] is None):
                raise ValueError("latitude and longitude must both be set or both be null")
            if is_video:
                self._plan_video_location(coordinates, existing, args, expected)
            elif coordinates[0] is None:
                for tag in ("EXIF:GPSLatitude", "EXIF:GPSLongitude", "EXIF:GPSLatitudeRef", "EXIF:GPSLongitudeRef"):
                    args.append(f"-{tag}=")
                expected["EXIF:GPSLatitude"] = None
                expected["EXIF:GPSLongitude"] = None
                expected["EXIF:GPSLatitudeRef"] = None
                expected["EXIF:GPSLongitudeRef"] = None
            else:
                latitude, longitude = float(coordinates[0]), float(coordinates[1])
                if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
                    raise ValueError("GPS coordinates are out of range")
                # EXIF stores unsigned rationals plus explicit hemisphere refs.
                args += [
                    f"-EXIF:GPSLatitude={abs(latitude)}",
                    f"-EXIF:GPSLatitudeRef={'N' if latitude >= 0 else 'S'}",
                    f"-EXIF:GPSLongitude={abs(longitude)}",
                    f"-EXIF:GPSLongitudeRef={'E' if longitude >= 0 else 'W'}",
                ]
                expected["EXIF:GPSLatitude"] = abs(latitude)
                expected["EXIF:GPSLatitudeRef"] = "N" if latitude >= 0 else "S"
                expected["EXIF:GPSLongitude"] = abs(longitude)
                expected["EXIF:GPSLongitudeRef"] = "E" if longitude >= 0 else "W"
            changed.append("location")

        date_action = metadata.get("date_action", "preserve")
        previous_date = previous.get("date_time")
        current_date = metadata.get("date_time")
        date_changed = date_action == "clear" or (date_action == "set" and current_date != previous_date)
        if date_action not in {"preserve", "set", "clear"}:
            raise ValueError(f"invalid date_action: {date_action}")
        if date_changed:
            if is_video:
                tags = ["QuickTime:CreateDate", "QuickTime:ModifyDate"]
                value = current_date["video_utc"] if date_action == "set" else ""
                for tag in tags:
                    args.append(f"-{tag}={value}")
                    expected[tag] = value or None
                capture = self._video_capture_date(current_date) if date_action == "set" else ""
                for tag in self.VIDEO_CAPTURE_DATE_TAGS:
                    if self._tag(existing, tag) in (None, ""):
                        continue
                    args.append(f"-{tag}={capture}")
                    expected[tag] = capture or None
            else:
                main_tags = ["EXIF:DateTimeOriginal", "EXIF:CreateDate"]
                offset_tags = ["EXIF:OffsetTimeOriginal", "EXIF:OffsetTimeDigitized"]
                subsec_tags = ["EXIF:SubSecTimeOriginal", "EXIF:SubSecTimeDigitized"]
                main = current_date["photo_local"] if date_action == "set" else ""
                offset = current_date["photo_offset"] if date_action == "set" else ""
                fraction = current_date["photo_fraction"] if date_action == "set" else ""
                for tag in main_tags:
                    args.append(f"-{tag}={main}")
                    expected[tag] = main or None
                for tag in offset_tags:
                    args.append(f"-{tag}={offset}")
                    expected[tag] = offset or None
                for tag in subsec_tags:
                    args.append(f"-{tag}={fraction}")
                    expected[tag] = fraction or None
            changed.append("date_time")

        return args, changed, expected

    @staticmethod
    def _format_degrees(value: float) -> str:
        """Fixed-point text; repr() can emit exponents ExifTool won't parse."""
        text = f"{value:.10f}".rstrip("0").rstrip(".")
        return "0" if text in {"-0", ""} else text

    @staticmethod
    def _coordinate_altitude(value: Any) -> Optional[float]:
        """Altitude from a numeric (-n) ISO 6709 readback, failing closed."""
        if value is None or value == "":
            return None
        parts = str(value).split()
        try:
            numbers = [float(part) for part in parts]
        except ValueError as exc:
            raise ValueError(f"unparseable existing GPSCoordinates: {value!r}") from exc
        if len(numbers) not in {2, 3}:
            raise ValueError(f"unparseable existing GPSCoordinates: {value!r}")
        return numbers[2] if len(numbers) == 3 else None

    def _plan_video_location(
        self,
        coordinates: tuple[Any, Any],
        existing: Dict[str, Any],
        args: List[str],
        expected: Dict[str, Any],
    ) -> None:
        """Write video location to QuickTime GPSCoordinates atoms.

        Keys is always written. UserData/ItemList atoms are rewritten only when
        present so a stale camera coordinate cannot shadow the edit. Existing
        per-atom altitude is preserved because a two-value write drops it. The
        Composite position (what Immich's ExifTool reader resolves) is verified
        as well, so any other location source that wins fails closed.
        """
        groups = [self.VIDEO_GPS_PRIMARY] + [
            tag for tag in self.VIDEO_GPS_OPTIONAL if self._tag(existing, tag) not in (None, "")
        ]
        if coordinates[0] is None:
            for tag in groups:
                args.append(f"-{tag}=")
                expected[tag] = None
            expected["Composite:GPSLatitude"] = None
            expected["Composite:GPSLongitude"] = None
            return
        latitude, longitude = float(coordinates[0]), float(coordinates[1])
        if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
            raise ValueError("GPS coordinates are out of range")
        for tag in groups:
            altitude = self._coordinate_altitude(self._tag(existing, tag))
            parts = [self._format_degrees(latitude), self._format_degrees(longitude)]
            if altitude is not None:
                parts.append(self._format_degrees(altitude))
            args.append(f"-{tag}={', '.join(parts)}")
            expected[tag] = GpsCoordinates(latitude, longitude, altitude)
        expected["Composite:GPSLatitude"] = latitude
        expected["Composite:GPSLongitude"] = longitude

    @staticmethod
    def _video_capture_date(date: Optional[Dict[str, Any]]) -> str:
        """Device capture date: Immich's wall clock plus offset, else the UTC instant."""
        if not date:
            raise ValueError("a set video date requires normalized date data")
        if date.get("photo_offset"):
            return f"{date['photo_local']}{date['photo_offset']}"
        return f"{date['video_utc']}+00:00"

    @staticmethod
    def _sha256(path: str) -> str:
        digest = hashlib.sha256()
        with open(path, "rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        return digest.hexdigest()

    @staticmethod
    def _fsync_directory(path: Path) -> None:
        """Persist directory entry changes where the host filesystem permits it."""
        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
        try:
            descriptor = os.open(path, flags)
        except OSError as exc:
            logger.warning("Could not open directory for fsync path=%s error=%s", path, exc)
            return
        try:
            os.fsync(descriptor)
        except OSError as exc:
            logger.warning("Could not fsync directory path=%s error=%s", path, exc)
        finally:
            os.close(descriptor)

    def _create_backup(self, file_path: str) -> tuple[str, str]:
        backup_root = Path(str(self.backup_dir)).expanduser().resolve()
        backup_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
        source = Path(file_path)
        backup = backup_root / f"{source.name}.{stamp}.{uuid.uuid4().hex}.bak"
        source_stat_before = source.stat()
        with open(source, "rb") as source_stream, open(backup, "xb") as backup_stream:
            shutil.copyfileobj(source_stream, backup_stream)
            backup_stream.flush()
            os.fsync(backup_stream.fileno())
        shutil.copystat(source, backup, follow_symlinks=False)
        with open(backup, "rb") as backup_stream:
            os.fsync(backup_stream.fileno())
        source_stat_after = source.stat()
        backup_sha256 = self._sha256(str(backup))
        source_sha256 = self._sha256(str(source))
        source_stat_final = source.stat()
        stable_source = (
            source_stat_before.st_dev,
            source_stat_before.st_ino,
            source_stat_before.st_size,
            source_stat_before.st_mtime_ns,
        ) == (
            source_stat_after.st_dev,
            source_stat_after.st_ino,
            source_stat_after.st_size,
            source_stat_after.st_mtime_ns,
        ) == (
            source_stat_final.st_dev,
            source_stat_final.st_ino,
            source_stat_final.st_size,
            source_stat_final.st_mtime_ns,
        )
        manifest = {
            "version": 1,
            "source": str(source.resolve()),
            "backup": str(backup),
            "created_at": datetime.now(timezone.utc).isoformat(),
            "source_sha256": source_sha256,
            "backup_sha256": backup_sha256,
            "backup_verified": stable_source and source_sha256 == backup_sha256,
            "restore": (
                f"cp --preserve=all -- {shlex.quote(str(backup))} "
                f"{shlex.quote(str(source.resolve()))}"
            ),
        }
        manifest_path = Path(str(backup) + ".json")
        with open(manifest_path, "x", encoding="utf-8") as stream:
            json.dump(manifest, stream, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        self._fsync_directory(backup_root)
        if not manifest["backup_verified"]:
            raise ExifToolError(
                "backup verification failed because the source changed during backup "
                "or the full-file hashes differ"
            )
        return str(backup), str(manifest_path)

    def _image_payload_digest(self, file_path: str) -> PayloadDigest:
        """Use ExifTool's format-aware image-data hash, not a whole-file hash."""
        command = [self.exiftool_path, "-j", "-G1", "-ImageDataHash", file_path]
        completed = subprocess.run(command, capture_output=True, text=True, check=False)
        if completed.returncode != 0:
            raise ExifToolError(
                "ExifTool ImageDataHash failed "
                f"({completed.returncode}): {completed.stderr.strip()}"
            )
        try:
            payload = json.loads(completed.stdout)
        except json.JSONDecodeError as exc:
            raise ExifToolError("ExifTool ImageDataHash returned invalid JSON") from exc
        if not isinstance(payload, list) or len(payload) != 1 or not isinstance(payload[0], dict):
            raise ExifToolError("ExifTool ImageDataHash did not return exactly one record")
        record = payload[0]
        if record.get("SourceFile") != file_path:
            raise ExifToolError("ExifTool ImageDataHash SourceFile mismatch")
        digest = next(
            (
                str(value).lower()
                for key, value in record.items()
                if key.split(":")[-1] == "ImageDataHash" and value
            ),
            "",
        )
        if not re.fullmatch(r"[0-9a-f]{32,128}", digest):
            raise ExifToolError(
                "payload verification unavailable: ExifTool returned no valid ImageDataHash"
            )
        return PayloadDigest("exiftool:ImageDataHash", digest)

    def _video_payload_digest(self, file_path: str) -> PayloadDigest:
        """Hash encoded audio/video stream payloads, excluding container metadata."""
        probe_command = [
            self.ffprobe_path, "-v", "error", "-show_entries",
            "stream=index,codec_type,codec_name", "-of", "json", file_path,
        ]
        probed = subprocess.run(probe_command, capture_output=True, text=True, check=False)
        if probed.returncode != 0:
            raise ExifToolError(
                f"ffprobe payload inspection failed ({probed.returncode}): {probed.stderr.strip()}"
            )
        try:
            probe_payload = json.loads(probed.stdout)
            streams = probe_payload["streams"]
        except (json.JSONDecodeError, KeyError, TypeError) as exc:
            raise ExifToolError("ffprobe payload inspection returned invalid JSON") from exc
        media_streams = [
            stream for stream in streams
            if isinstance(stream, dict) and stream.get("codec_type") in {"video", "audio"}
        ]
        if not any(stream.get("codec_type") == "video" for stream in media_streams):
            raise ExifToolError("payload verification unavailable: file has no video stream")
        if any(not stream.get("codec_name") for stream in media_streams):
            raise ExifToolError("payload verification unavailable: media stream codec is unknown")

        hash_command = [
            self.ffmpeg_path, "-v", "error", "-i", file_path,
            "-map", "0:v?", "-map", "0:a?", "-c", "copy",
            "-f", "streamhash", "-hash", "sha256", "-",
        ]
        hashed = subprocess.run(hash_command, capture_output=True, text=True, check=False)
        if hashed.returncode != 0:
            raise ExifToolError(
                f"ffmpeg stream hash failed ({hashed.returncode}): {hashed.stderr.strip()}"
            )
        hash_lines = [line.strip() for line in hashed.stdout.splitlines() if line.strip()]
        if len(hash_lines) != len(media_streams) or any(
            not re.fullmatch(r"\d+,[av],SHA256=[0-9a-fA-F]{64}", line)
            for line in hash_lines
        ):
            raise ExifToolError(
                "payload verification unavailable: ffmpeg did not hash every audio/video stream"
            )
        descriptors = [
            {"codec_type": stream["codec_type"], "codec_name": stream["codec_name"]}
            for stream in sorted(
                media_streams,
                key=lambda item: (item["codec_type"] != "video", int(item["index"])),
            )
        ]
        canonical = json.dumps(
            {"streams": descriptors, "hashes": hash_lines},
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return PayloadDigest("ffmpeg:streamhash-sha256", hashlib.sha256(canonical).hexdigest())

    def _media_payload_digest(self, file_path: str, kind: str) -> PayloadDigest:
        if kind == "photo":
            return self._image_payload_digest(file_path)
        if kind == "video":
            return self._video_payload_digest(file_path)
        raise UnsupportedFormatError(f"no payload verifier for media kind: {kind}")

    @staticmethod
    def _open_restore_destination(destination: Path):
        """Open an existing or missing destination without rename semantics."""
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        flags |= getattr(os, "O_BINARY", 0)
        flags |= getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(destination, flags, 0o600)
        return os.fdopen(descriptor, "wb")

    def _restore_backup(self, backup_path: str, file_path: str) -> None:
        """Restore bytes directly for CIFS/SMB and verify the complete result.

        CIFS can reject or briefly lose ExifTool's rename targets, and a failed
        server-side rename may leave a destination whose directory entry exists
        while its reported link count is zero. Avoid another rename entirely:
        retry opening the destination, truncate/write it in place, fsync, copy
        stat where supported, then require a full SHA-256 match.
        """
        backup = Path(backup_path)
        destination = Path(file_path)
        expected_sha256 = self._sha256(str(backup))
        last_error: Optional[BaseException] = None
        for attempt in range(1, self.RESTORE_ATTEMPTS + 1):
            try:
                with open(backup, "rb") as source_stream, self._open_restore_destination(
                    destination
                ) as target_stream:
                    shutil.copyfileobj(source_stream, target_stream)
                    target_stream.flush()
                    os.fsync(target_stream.fileno())
                try:
                    shutil.copystat(backup, destination, follow_symlinks=False)
                except OSError as exc:
                    # CIFS mounts commonly prohibit ownership/timestamp updates;
                    # content recovery is still valid and hash-verified.
                    logger.warning(
                        "Rollback restored bytes but could not copy stat path=%s error=%s",
                        destination,
                        exc,
                    )
                with open(destination, "rb") as restored_stream:
                    os.fsync(restored_stream.fileno())
                if self._sha256(str(destination)) != expected_sha256:
                    raise ExifToolError(
                        "automatic rollback full-file hash verification failed"
                    )
                self._fsync_directory(destination.parent)
                return
            except (OSError, ExifToolError) as exc:
                last_error = exc
                if attempt == self.RESTORE_ATTEMPTS:
                    break
                delay = self.RESTORE_RETRY_DELAY * (2 ** (attempt - 1))
                logger.warning(
                    "Rollback attempt %d/%d failed for %s; retrying in %.2fs: %s",
                    attempt,
                    self.RESTORE_ATTEMPTS,
                    destination,
                    delay,
                    exc,
                )
                time.sleep(delay)
        raise ExifToolError(
            f"automatic rollback failed after {self.RESTORE_ATTEMPTS} attempts: {last_error}"
        ) from last_error

    def _cleanup_transaction(self, backup_path: str, manifest_path: str) -> None:
        """Remove completed transaction artifacts, preserving the pair on failure."""
        backup = Path(backup_path)
        manifest = Path(manifest_path)
        manifest_payload = manifest.read_bytes()
        try:
            manifest.unlink()
        except OSError as exc:
            raise ExifToolError(f"transaction manifest cleanup failed: {exc}") from exc
        try:
            backup.unlink()
        except OSError as exc:
            # Reconstitute the manifest so a cleanup error never leaves an
            # unexplained backup without its recovery instructions.
            with open(manifest, "xb") as stream:
                stream.write(manifest_payload)
                stream.flush()
                os.fsync(stream.fileno())
            self._fsync_directory(backup.parent)
            raise ExifToolError(f"transaction backup cleanup failed: {exc}") from exc
        self._fsync_directory(backup.parent)

    @staticmethod
    def _equivalent(actual: Any, expected: Any) -> bool:
        if expected is None:
            return actual is None or actual == ""
        if isinstance(expected, GpsCoordinates):
            try:
                numbers = [float(part) for part in str(actual).split()]
            except ValueError:
                return False
            want = [expected.latitude, expected.longitude]
            if expected.altitude is not None:
                want.append(expected.altitude)
            return len(numbers) == len(want) and all(
                abs(got - target) < 1e-6 for got, target in zip(numbers, want)
            )
        if isinstance(expected, list):
            actual_list = actual if isinstance(actual, list) else ([] if actual is None else [actual])
            return sorted(str(item) for item in actual_list) == sorted(str(item) for item in expected)
        if isinstance(expected, (int, float)):
            try:
                return abs(float(actual) - float(expected)) < 1e-6
            except (TypeError, ValueError):
                return False
        if (
            isinstance(expected, str)
            and re.fullmatch(r"\d{4}:\d{2}:\d{2} \d{2}:\d{2}:\d{2}", expected)
            and isinstance(actual, str)
            and actual == expected + "+00:00"
        ):
            # Reading with QuickTimeUTC=1 reports the explicit UTC suffix.
            return True
        return str(actual) == str(expected)

    def _verify(self, file_path: str, expected: Dict[str, Any]) -> None:
        actual = self.read_metadata(file_path)
        aliases = {
            "XMP-dc:Description": ("XMP-dc:Description", "XMP:Description"),
        }
        failures = []
        for tag, value in expected.items():
            actual_value = self._tag(actual, *aliases.get(tag, (tag,)))
            if not self._equivalent(actual_value, value):
                failures.append(f"{tag}: expected {value!r}, got {actual_value!r}")
        if failures:
            raise ExifToolError("post-write verification failed: " + "; ".join(failures))

    @staticmethod
    def _is_retryable_write_failure(completed: subprocess.CompletedProcess) -> bool:
        """Recognize only transient filesystem failures observed on SMB/CIFS."""
        message = "\n".join((completed.stdout or "", completed.stderr or ""))
        patterns = (
            r"error renaming temporary file",
            r"resource temporarily unavailable",
            r"device or resource busy",
            r"stale file handle",
            r"transport endpoint.*(?:unavailable|disconnected)",
            r"input/output error",
            r"sharing violation",
        )
        return completed.returncode != 0 and any(
            re.search(pattern, message, re.IGNORECASE) for pattern in patterns
        )

    def _log_field_diffs(
        self,
        file_path: str,
        existing: Dict[str, Any],
        expected: Dict[str, Any],
    ) -> None:
        aliases = {
            "XMP-dc:Description": ("XMP-dc:Description", "XMP:Description"),
        }
        for tag, intended in expected.items():
            current = self._tag(existing, *aliases.get(tag, (tag,)))
            logger.info(
                "metadata_diff file=%s field=%s current=%r intended=%r",
                file_path,
                tag,
                current,
                intended,
            )

    def write_metadata(
        self,
        file_path: str,
        metadata: Dict[str, Any],
        previous_metadata: Optional[Dict[str, Any]] = None,
    ) -> WriteResult:
        if self.mode == "write":
            # Re-check before every transaction so one unrecoverable rollback
            # halts later assets in the same process as well as future restarts.
            self._assert_no_retained_transactions()
        kind = self.classify_file(file_path)
        if self.mode == "baseline":
            return WriteResult(True, "baseline", message="read-only baseline; no ExifTool write")

        existing = self.read_metadata(file_path)
        args, changed, expected = self._build_plan(
            metadata,
            previous_metadata,
            kind == "video",
            existing,
        )
        if not args:
            return WriteResult(True, "unchanged")
        self._log_field_diffs(file_path, existing, expected)
        if self.mode == "dry-run":
            logger.info("DRY RUN: would update %s fields=%s", file_path, changed)
            return WriteResult(True, "dry-run", changed_fields=changed)

        backup, manifest = self._create_backup(file_path)
        command = [
            self.exiftool_path, "-api", "QuickTimeUTC=1",
            # ExifTool documents that this mode copies its completed temporary
            # file over the original instead of replacing it by rename. That is
            # slower, but avoids CIFS rename/unlink races and preserves the
            # destination directory entry.
            "-overwrite_original_in_place", *args, file_path,
        ]
        logger.info("Writing metadata to %s fields=%s backup=%s", file_path, changed, backup)
        write_attempted = False
        try:
            payload_before = self._media_payload_digest(backup, kind)
            if self._sha256(file_path) != self._sha256(backup):
                raise ExifToolError(
                    "source changed after transactional backup; refusing metadata write"
                )
            write_attempted = True
            completed = None
            for attempt in range(1, self.WRITE_ATTEMPTS + 1):
                completed = subprocess.run(
                    command, capture_output=True, text=True, check=False
                )
                if completed.returncode == 0:
                    break
                if (
                    attempt == self.WRITE_ATTEMPTS
                    or not self._is_retryable_write_failure(completed)
                ):
                    break
                # An ExifTool filesystem error has ambiguous effects. A retry is
                # safe only after direct rollback has restored and hash-verified
                # the exact transaction backup.
                self._restore_backup(backup, file_path)
                logger.warning(
                    "Transient ExifTool filesystem failure; restored verified "
                    "backup and retrying write transaction in %.2fs",
                    self.WRITE_RETRY_DELAY,
                )
                time.sleep(self.WRITE_RETRY_DELAY)
            assert completed is not None
            combined = "\n".join((completed.stdout, completed.stderr)).strip()
            if completed.returncode != 0:
                raise ExifToolError(
                    f"ExifTool write failed ({completed.returncode}): {combined}"
                )
            if not re.search(r"\b1 (?:image )?files? updated\b", combined, re.IGNORECASE):
                raise ExifToolError(f"ExifTool did not confirm one updated file: {combined!r}")
            if re.search(r"\b(?:error|failed)\b", completed.stderr, re.IGNORECASE):
                raise ExifToolError(f"ExifTool reported an error: {completed.stderr.strip()}")
            self._verify(file_path, expected)
            payload_after = self._media_payload_digest(file_path, kind)
            if payload_after != payload_before:
                raise ExifToolError(
                    "post-write payload verification failed: "
                    f"before={payload_before} after={payload_after}"
                )
        except Exception as exc:
            rollback_completed = False
            if write_attempted:
                try:
                    self._restore_backup(backup, file_path)
                    rollback_completed = True
                    logger.warning(
                        "Write failed; restored and hash-verified %s from %s",
                        file_path,
                        backup,
                    )
                except Exception as rollback_exc:
                    logger.exception("Write and automatic rollback both failed")
                    raise ExifToolError(
                        f"{exc}; automatic rollback failed: {rollback_exc}; "
                        f"backup retained at {backup}"
                    ) from exc
            try:
                self._cleanup_transaction(backup, manifest)
            except Exception as cleanup_exc:
                phase = "verified rollback" if rollback_completed else "pre-write failure"
                raise ExifToolError(
                    f"{exc}; transaction cleanup failed after {phase}: {cleanup_exc}; "
                    f"recovery artifacts retained at {backup}"
                ) from exc
            raise
        self._cleanup_transaction(backup, manifest)
        return WriteResult(True, "written", changed_fields=changed)
