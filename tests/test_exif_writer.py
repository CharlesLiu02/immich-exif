from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from src.exif_writer import ExifToolError, ExifWriter, PayloadDigest, UnsupportedFormatError
from src.metadata import normalize_asset_datetime, normalize_immich_datetime


def run_exiftool(*args):
    return subprocess.run(["exiftool", *map(str, args)], capture_output=True, text=True, check=True)


def base_metadata(**overrides):
    value = {
        "albums": [], "is_favorite": False, "description": "",
        "latitude": None, "longitude": None, "date_action": "preserve",
        "date_time": None, "original_path": "fixture.jpg",
    }
    value.update(overrides)
    return value


def test_dry_run_is_default_and_does_not_modify(jpeg_file):
    before = jpeg_file.read_bytes()
    writer = ExifWriter()
    result = writer.write_metadata(str(jpeg_file), base_metadata(description="preview"), base_metadata())
    assert result.status == "dry-run"
    assert jpeg_file.read_bytes() == before
    assert run_exiftool("-s3", "-ImageDescription", jpeg_file).stdout.strip() == ""


def test_keyword_ownership_preserves_foreign_keywords(jpeg_file, tmp_path):
    run_exiftool(
        "-overwrite_original", "-IPTC:Keywords=Personal", "-XMP-dc:Subject=Personal",
        "-IPTC:Keywords=OwnedOld", "-XMP-dc:Subject=OwnedOld", jpeg_file,
    )
    writer = ExifWriter("write", str(tmp_path / "backups"))
    previous = base_metadata(albums=["OwnedOld"])
    current = base_metadata(albums=["OwnedNew"])
    result = writer.write_metadata(str(jpeg_file), current, previous)
    assert result.status == "written"
    tags = writer.read_metadata(str(jpeg_file))
    assert sorted(writer._as_list(tags["IPTC:Keywords"])) == ["OwnedNew", "Personal"]
    assert sorted(writer._as_list(tags["XMP-dc:Subject"])) == ["OwnedNew", "Personal"]
    assert result.backup_path is None
    assert list((tmp_path / "backups").iterdir()) == []


@pytest.mark.parametrize(
    ("extension", "namespaces"),
    [
        (".jpg", ("IPTC:Keywords", "XMP-dc:Subject")),
        (".jpeg", ("IPTC:Keywords", "XMP-dc:Subject")),
        (".tif", ("IPTC:Keywords", "XMP-dc:Subject")),
        (".tiff", ("IPTC:Keywords", "XMP-dc:Subject")),
        (".heic", ("XMP-dc:Subject",)),
        (".heif", ("XMP-dc:Subject",)),
        (".png", ("XMP-dc:Subject",)),
        (".webp", ("XMP-dc:Subject",)),
        (".dng", ()),
        (".cr2", ()),
        (".nef", ()),
        (".arw", ()),
        (".mp4", ()),
        (".mov", ()),
        (".m4v", ()),
        (".3gp", ()),
        (".unknown", ()),
    ],
)
def test_keyword_capability_policy_is_explicit_and_conservative(extension, namespaces):
    assert ExifWriter.keyword_namespaces_for_path(f"fixture{extension}") == namespaces


@pytest.mark.parametrize("extension", [".heic", ".heif", ".png", ".webp"])
def test_xmp_only_album_plan_never_writes_or_verifies_iptc(extension):
    writer = ExifWriter("dry-run")
    existing = {
        "IPTC:Keywords": ["OwnedOld", "Foreign IPTC"],
        "XMP-dc:Subject": ["OwnedOld", "Foreign XMP"],
    }
    args, changed, expected = writer._build_plan(
        base_metadata(albums=["OwnedNew"]),
        base_metadata(albums=["OwnedOld"]),
        False,
        existing,
        writer.keyword_namespaces_for_path(f"fixture{extension}"),
    )
    assert args == [
        "-XMP-dc:Subject-=OwnedOld",
        "-XMP-dc:Subject+=OwnedNew",
    ]
    assert changed == ["albums"]
    assert expected == {"XMP-dc:Subject": ["Foreign XMP", "OwnedNew"]}
    assert not any("IPTC" in arg for arg in args)


def test_heic_fixture_album_roundtrip_is_xmp_only_and_value_owned(
    staged_heic_copy, tmp_path
):
    run_exiftool(
        "-overwrite_original_in_place",
        "-XMP-dc:Subject=Foreign",
        "-XMP-dc:Subject=OwnedOld",
        staged_heic_copy,
    )
    writer = ExifWriter("write", str(tmp_path / "backups"))
    payload_before = writer._image_payload_digest(str(staged_heic_copy))
    result = writer.write_metadata(
        str(staged_heic_copy),
        base_metadata(albums=["OwnedNew"]),
        base_metadata(albums=["OwnedOld"]),
    )
    assert result.status == "written"
    tags = writer.read_metadata(str(staged_heic_copy))
    assert writer._tag(tags, "IPTC:Keywords") is None
    assert sorted(writer._as_list(writer._tag(tags, "XMP-dc:Subject"))) == [
        "Foreign",
        "OwnedNew",
    ]
    assert writer._image_payload_digest(str(staged_heic_copy)) == payload_before
    assert list((tmp_path / "backups").iterdir()) == []


@pytest.mark.parametrize("extension", [".dng", ".cr2", ".nef", ".arw", ".mp4"])
def test_album_change_fails_closed_without_approved_namespace(extension):
    writer = ExifWriter("dry-run")
    with pytest.raises(UnsupportedFormatError, match="no approved keyword namespace"):
        writer._build_plan(
            base_metadata(albums=["OwnedNew"]),
            base_metadata(albums=[]),
            extension in ExifWriter.VIDEO_EXTENSIONS,
            {},
            writer.keyword_namespaces_for_path(f"fixture{extension}"),
        )


def test_write_metadata_album_change_fails_before_backup_for_unapproved_format(
    mp4_file, tmp_path
):
    writer = ExifWriter("write", str(tmp_path / "backups"))
    with pytest.raises(UnsupportedFormatError, match="no approved keyword namespace"):
        writer.write_metadata(
            str(mp4_file),
            base_metadata(albums=["OwnedNew"]),
            base_metadata(albums=[]),
        )
    assert not (tmp_path / "backups").exists()


def test_real_write_roundtrip_date_offset_fraction_and_other_fields(jpeg_file, tmp_path):
    writer = ExifWriter("write", str(tmp_path / "backups"))
    current = base_metadata(
        is_favorite=True,
        description="verified description",
        latitude=37.7749,
        longitude=-122.4194,
        date_action="set",
        date_time=normalize_asset_datetime(
            "2024-04-05T13:07:08+00:00",
            "2024-04-05T06:07:08.123456789Z",
            "UTC-7",
        ),
    )
    result = writer.write_metadata(str(jpeg_file), current, base_metadata())
    assert result.status == "written"
    tags = writer.read_metadata(str(jpeg_file))
    assert writer._tag(tags, "EXIF:DateTimeOriginal") == "2024:04:05 06:07:08"
    assert writer._tag(tags, "EXIF:OffsetTimeOriginal") == "-07:00"
    assert str(writer._tag(tags, "EXIF:SubSecTimeOriginal")) == "123456789"
    assert writer._tag(tags, "XMP:Rating") == 5
    assert writer._tag(tags, "EXIF:ImageDescription") == "verified description"


def test_success_deletes_backup_manifest_and_fsyncs_directory(jpeg_file, tmp_path, monkeypatch):
    writer = ExifWriter("write", str(tmp_path / "backups"))
    fsynced = []
    original = writer._fsync_directory

    def observed(path):
        fsynced.append(Path(path))
        original(path)

    monkeypatch.setattr(writer, "_fsync_directory", observed)
    writer.write_metadata(str(jpeg_file), base_metadata(description="success"), base_metadata())
    assert list((tmp_path / "backups").iterdir()) == []
    assert fsynced.count((tmp_path / "backups").resolve()) >= 2


def test_write_logs_exact_field_diff(jpeg_file, tmp_path, caplog):
    writer = ExifWriter("write", str(tmp_path / "backups"))
    with caplog.at_level("INFO"):
        writer.write_metadata(
            str(jpeg_file), base_metadata(description="written"), base_metadata()
        )
    assert any(
        f"file={jpeg_file}" in message
        and "field=EXIF:ImageDescription" in message
        and "current=None" in message
        and "intended='written'" in message
        for message in caplog.messages
    )


def test_dry_run_logs_exact_field_diff(jpeg_file, caplog):
    writer = ExifWriter("dry-run")
    with caplog.at_level("INFO"):
        writer.write_metadata(
            str(jpeg_file), base_metadata(description="intended"), base_metadata()
        )
    assert any(
        f"file={jpeg_file}" in message
        and "field=EXIF:ImageDescription" in message
        and "current=None" in message
        and "intended='intended'" in message
        for message in caplog.messages
    )


def test_image_payload_hash_ignores_metadata_but_detects_essence(jpeg_file):
    writer = ExifWriter("dry-run")
    before = writer._image_payload_digest(str(jpeg_file))
    run_exiftool("-overwrite_original", "-ImageDescription=metadata only", jpeg_file)
    assert writer._image_payload_digest(str(jpeg_file)) == before
    data = bytearray(jpeg_file.read_bytes())
    end_of_image = data.rindex(b"\xff\xd9")
    data[end_of_image - 2] ^= 1
    jpeg_file.write_bytes(data)
    assert writer._image_payload_digest(str(jpeg_file)) != before


def test_video_write_supported_payload_preserved_and_quicktime_utc(mp4_file, tmp_path):
    writer = ExifWriter("write", str(tmp_path / "backups"))
    before = writer._video_payload_digest(str(mp4_file))
    current = base_metadata(
        original_path=mp4_file.name,
        description="video description",
        date_action="set",
        date_time={
            "video_utc": "2024:04:05 13:07:08",
            "photo_local": "2024:04:05 06:07:08",
            "photo_offset": "-07:00",
            "photo_fraction": "123",
        },
    )
    result = writer.write_metadata(str(mp4_file), current, base_metadata())
    assert result.status == "written"
    assert writer._video_payload_digest(str(mp4_file)) == before
    tags = writer.read_metadata(str(mp4_file))
    assert writer._tag(tags, "ItemList:Description") == "video description"
    assert writer._tag(tags, "QuickTime:CreateDate") == "2024:04:05 13:07:08+00:00"
    assert list((tmp_path / "backups").iterdir()) == []


def test_preserve_date_generates_no_date_arguments(jpeg_file):
    writer = ExifWriter("dry-run")
    existing = writer.read_metadata(str(jpeg_file))
    args, changed, expected = writer._build_plan(
        base_metadata(description="changed", date_action="preserve"),
        base_metadata(description="", date_action="set", date_time=normalize_immich_datetime("2020-01-01T00:00:00Z")),
        False,
        existing,
        writer.keyword_namespaces_for_path(str(jpeg_file)),
    )
    assert not any("Date" in arg or "SubSec" in arg or "OffsetTime" in arg for arg in args)


def test_explicit_clear_date_generates_clear_arguments(jpeg_file):
    writer = ExifWriter("dry-run")
    existing = writer.read_metadata(str(jpeg_file))
    args, _, _ = writer._build_plan(
        base_metadata(date_action="clear"),
        base_metadata(date_action="set", date_time=normalize_immich_datetime("2020-01-01T00:00:00Z")),
        False,
        existing,
        writer.keyword_namespaces_for_path(str(jpeg_file)),
    )
    assert "-EXIF:DateTimeOriginal=" in args
    assert "-EXIF:OffsetTimeOriginal=" in args
    assert "-EXIF:SubSecTimeOriginal=" in args


def test_unsupported_format_fails_without_write(tmp_path):
    path = tmp_path / "fixture.mkv"
    path.write_bytes(b"not a video")
    with pytest.raises(UnsupportedFormatError, match="unsupported"):
        ExifWriter().write_metadata(str(path), base_metadata(), None)


def test_symlink_rejected(jpeg_file, tmp_path):
    link = tmp_path / "link.jpg"
    link.symlink_to(jpeg_file)
    with pytest.raises(UnsupportedFormatError, match="symbolic"):
        ExifWriter().read_metadata(str(link))


def test_nonzero_exiftool_result_restores_backup(jpeg_file, tmp_path, monkeypatch):
    writer = ExifWriter("write", str(tmp_path / "backups"))
    before = jpeg_file.read_bytes()
    original_run = subprocess.run

    def fake_run(command, *args, **kwargs):
        if "-overwrite_original_in_place" in command:
            jpeg_file.write_bytes(b"corrupted")
            return subprocess.CompletedProcess(command, 2, stdout="", stderr="Error: simulated")
        return original_run(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(ExifToolError, match="write failed"):
        writer.write_metadata(str(jpeg_file), base_metadata(description="x"), base_metadata())
    assert jpeg_file.read_bytes() == before
    assert len(list((tmp_path / "backups").glob("*.bak"))) == 1
    assert len(list((tmp_path / "backups").glob("*.bak.json"))) == 1


@pytest.mark.parametrize("destination_exists", [True, False])
def test_direct_rollback_restores_existing_or_missing_destination(
    tmp_path, destination_exists
):
    backup = tmp_path / "backup.bin"
    destination = tmp_path / "library" / "asset.bin"
    destination.parent.mkdir()
    expected = b"verified backup content" * 1024
    backup.write_bytes(expected)
    if destination_exists:
        destination.write_bytes(b"damaged")
    writer = ExifWriter("write", str(tmp_path / "backups"))
    writer._restore_backup(str(backup), str(destination))
    assert destination.read_bytes() == expected


def test_direct_rollback_retries_transient_destination_error(tmp_path, monkeypatch):
    backup = tmp_path / "backup.bin"
    destination = tmp_path / "asset.bin"
    backup.write_bytes(b"safe")
    destination.write_bytes(b"damaged")
    writer = ExifWriter("write", str(tmp_path / "backups"))
    writer.RESTORE_RETRY_DELAY = 0
    real_open = writer._open_restore_destination
    calls = 0

    def transient(path):
        nonlocal calls
        calls += 1
        if calls < 3:
            raise OSError(11, "Resource temporarily unavailable")
        return real_open(path)

    monkeypatch.setattr(writer, "_open_restore_destination", transient)
    writer._restore_backup(str(backup), str(destination))
    assert calls == 3
    assert destination.read_bytes() == b"safe"


def test_verified_rollback_failure_retains_backup_and_manifest(
    jpeg_file, tmp_path, monkeypatch
):
    writer = ExifWriter("write", str(tmp_path / "backups"))
    writer.RESTORE_ATTEMPTS = 2
    writer.RESTORE_RETRY_DELAY = 0
    original_run = subprocess.run

    def fake_run(command, *args, **kwargs):
        if "-overwrite_original_in_place" in command:
            jpeg_file.write_bytes(b"corrupted")
            return subprocess.CompletedProcess(command, 2, stdout="", stderr="fatal")
        return original_run(command, *args, **kwargs)

    def unavailable(_destination):
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(writer, "_open_restore_destination", unavailable)
    with pytest.raises(ExifToolError, match="automatic rollback failed"):
        writer.write_metadata(str(jpeg_file), base_metadata(description="x"), base_metadata())
    assert len(list((tmp_path / "backups").glob("*.bak"))) == 1
    assert len(list((tmp_path / "backups").glob("*.bak.json"))) == 1


def test_transient_exiftool_rename_failure_retries_only_after_verified_restore(
    jpeg_file, tmp_path, monkeypatch
):
    writer = ExifWriter("write", str(tmp_path / "backups"))
    writer.WRITE_RETRY_DELAY = 0
    original_run = subprocess.run
    write_calls = 0
    restored_before_retry = False
    original_bytes = jpeg_file.read_bytes()

    def fake_run(command, *args, **kwargs):
        nonlocal write_calls, restored_before_retry
        if "-overwrite_original_in_place" not in command:
            return original_run(command, *args, **kwargs)
        write_calls += 1
        if write_calls == 1:
            jpeg_file.write_bytes(b"ambiguous CIFS result")
            return subprocess.CompletedProcess(
                command, 1, stdout="", stderr="Error renaming temporary file"
            )
        restored_before_retry = jpeg_file.read_bytes() == original_bytes
        return original_run(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", fake_run)
    result = writer.write_metadata(
        str(jpeg_file), base_metadata(description="retried"), base_metadata()
    )
    assert result.status == "written"
    assert write_calls == 2
    assert restored_before_retry
    assert list((tmp_path / "backups").iterdir()) == []


def test_readback_mismatch_restores_backup(jpeg_file, tmp_path, monkeypatch):
    writer = ExifWriter("write", str(tmp_path / "backups"))
    before = jpeg_file.read_bytes()

    def mismatch(*args, **kwargs):
        raise ExifToolError("post-write verification failed: simulated")

    monkeypatch.setattr(writer, "_verify", mismatch)
    with pytest.raises(ExifToolError, match="verification"):
        writer.write_metadata(str(jpeg_file), base_metadata(description="x"), base_metadata())
    assert jpeg_file.read_bytes() == before
    assert len(list((tmp_path / "backups").glob("*.bak"))) == 1
    assert len(list((tmp_path / "backups").glob("*.bak.json"))) == 1


def test_payload_mismatch_rolls_back_and_retains_transaction(jpeg_file, tmp_path, monkeypatch):
    writer = ExifWriter("write", str(tmp_path / "backups"))
    before = jpeg_file.read_bytes()
    calls = 0
    real_digest = writer._media_payload_digest

    def mismatch(path, kind):
        nonlocal calls
        calls += 1
        digest = real_digest(path, kind)
        return digest if calls == 1 else PayloadDigest(digest.method, "0" * 32)

    monkeypatch.setattr(writer, "_media_payload_digest", mismatch)
    with pytest.raises(ExifToolError, match="payload verification failed"):
        writer.write_metadata(str(jpeg_file), base_metadata(description="x"), base_metadata())
    assert jpeg_file.read_bytes() == before
    assert len(list((tmp_path / "backups").glob("*.bak"))) == 1
    assert len(list((tmp_path / "backups").glob("*.bak.json"))) == 1


def test_unavailable_payload_verifier_fails_before_write_and_retains_transaction(
    jpeg_file, tmp_path, monkeypatch
):
    writer = ExifWriter("write", str(tmp_path / "backups"))
    before = jpeg_file.read_bytes()

    def unavailable(*_args):
        raise ExifToolError("payload verification unavailable")

    monkeypatch.setattr(writer, "_media_payload_digest", unavailable)
    with pytest.raises(ExifToolError, match="unavailable"):
        writer.write_metadata(str(jpeg_file), base_metadata(description="x"), base_metadata())
    assert jpeg_file.read_bytes() == before
    assert len(list((tmp_path / "backups").glob("*.bak"))) == 1
    assert len(list((tmp_path / "backups").glob("*.bak.json"))) == 1
