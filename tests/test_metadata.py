import json
from pathlib import Path

import pytest

from src.metadata import (
    MetadataValidationError,
    map_asset_metadata,
    normalize_asset_datetime,
    normalize_immich_datetime,
)

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.mark.parametrize(
    ("source", "photo_local", "fraction", "offset", "video_utc"),
    [
        ("2024-02-29T23:59:58Z", "2024:02:29 23:59:58", "", "+00:00", "2024:02:29 23:59:58"),
        ("2024-01-02T03:04:05.1+05:30", "2024:01:02 03:04:05", "1", "+05:30", "2024:01:01 21:34:05"),
        ("2024-01-02T03:04:05.123456789-0330", "2024:01:02 03:04:05", "123456789", "-03:30", "2024:01:02 06:34:05"),
        ("2024-01-02 03:04:05", "2024:01:02 03:04:05", "", "", "2024:01:02 03:04:05"),
    ],
)
def test_compatibility_datetime_parsing(source, photo_local, fraction, offset, video_utc):
    value = normalize_immich_datetime(source)
    assert value["source"] == source
    assert value["photo_local"] == photo_local
    assert value["photo_fraction"] == fraction
    assert value["photo_offset"] == offset
    assert value["video_utc"] == video_utc


@pytest.mark.parametrize("value", ["2023-02-29T00:00:00Z", "2024-13-01T00:00:00Z", "not-a-date", ""])
def test_invalid_datetime_rejected(value):
    with pytest.raises(MetadataValidationError):
        normalize_immich_datetime(value)


def test_immich_2_7_5_regression_uses_local_wall_clock_and_derives_offset():
    asset = json.loads((FIXTURES / "immich-2.7.5-utc-local-date.json").read_text())
    metadata = map_asset_metadata(asset, [])
    date = metadata["date_time"]
    # Regression: dateTimeOriginal is a normalized instant, not photo EXIF wall
    # time. Writing 04:12 here recreated a seven-hour shift.
    assert date["photo_local"] == "2019:07:03 21:12:24"
    assert date["photo_fraction"] == "000"
    assert date["photo_offset"] == "-07:00"
    assert date["offset_source"] == "instant-vs-local"
    assert date["video_utc"] == "2019:07:04 04:12:24"


@pytest.mark.parametrize(
    ("fraction", "expected"),
    [("", ""), ("1", "1"), ("123456", "123456"), ("123456789", "123456789")],
)
def test_local_wall_clock_preserves_variable_fraction(fraction, expected):
    suffix = f".{fraction}" if fraction else ""
    date = normalize_asset_datetime(
        "2019-07-04T04:12:24+00:00",
        f"2019-07-03T21:12:24{suffix}Z",
    )
    assert date["photo_fraction"] == expected
    assert date["photo_local"] == "2019:07:03 21:12:24"


def test_explicit_timezone_is_preferred_over_derived_offset():
    # IANA zone derives DST-aware offset at the source instant.
    date = normalize_asset_datetime(
        "2019-07-04T04:12:24+00:00",
        "2019-07-03T21:12:24.000Z",
        "America/Los_Angeles",
    )
    assert date["photo_offset"] == "-07:00"
    assert date["offset_source"] == "timeZone"


@pytest.mark.parametrize(
    ("zone", "local", "expected"),
    [
        ("UTC-7", "2019-07-03T21:12:24.000Z", "-07:00"),
        ("UTC+5:30", "2019-07-04T09:42:24.000Z", "+05:30"),
        ("UTC+0", "2019-07-04T04:12:24.000Z", "+00:00"),
    ],
)
def test_immich_fixed_timezone_formats(zone, local, expected):
    date = normalize_asset_datetime(
        "2019-07-04T04:12:24+00:00",
        local,
        zone,
    )
    assert date["photo_offset"] == expected


def test_equal_instant_and_wall_clock_without_timezone_does_not_claim_utc_offset():
    date = normalize_asset_datetime(
        "2019-07-04T04:12:24+00:00",
        "2019-07-04T04:12:24.000Z",
    )
    assert date["photo_offset"] == ""
    assert date["offset_source"] is None


def test_conflicting_timezone_and_wall_clock_fail_closed():
    with pytest.raises(MetadataValidationError, match="conflicts"):
        normalize_asset_datetime(
            "2019-07-04T04:12:24+00:00",
            "2019-07-03T21:12:24.000Z",
            "UTC-8",
        )


def test_absent_date_is_preserve_not_clear():
    metadata = map_asset_metadata({"id": "x", "exifInfo": {}, "originalPath": "x.jpg"}, [])
    assert metadata["date_action"] == "preserve"
    assert metadata["date_time"] is None


def test_explicit_null_date_is_clear():
    metadata = map_asset_metadata(
        {"id": "x", "exifInfo": {"dateTimeOriginal": None}, "originalPath": "x.jpg"}, []
    )
    assert metadata["date_action"] == "clear"


def test_set_date_without_local_datetime_fails_closed():
    with pytest.raises(MetadataValidationError, match="localDateTime"):
        map_asset_metadata(
            {
                "id": "x",
                "exifInfo": {"dateTimeOriginal": "2019-07-04T04:12:24Z"},
                "originalPath": "x.jpg",
            },
            [],
        )
