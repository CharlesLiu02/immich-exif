from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from src.exif_writer import (
    ExifToolError,
    ExifWriter,
    GpsCoordinates,
    PayloadDigest,
    UnsupportedFormatError,
)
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


def test_album_name_to_root_is_safe_deterministic_and_reversible():
    assert ExifWriter.album_name_to_root("  Summer Trip  ") == "summer_trip"
    assert ExifWriter.album_name_to_root("ＦＯＯ") == "foo"
    assert ExifWriter.album_name_to_root("STRASSE") == "strasse"
    assert ExifWriter.album_name_to_root("Family") == "family"


@pytest.mark.parametrize(
    "name",
    [
        "summer_trip",
        "Summer  Trip",
        "Summer-Trip",
        "Trips/Japan",
        "Café",
        "family!",
        "_family",
        "family_",
        "",
    ],
)
def test_album_name_to_root_rejects_ambiguous_or_unsafe_names(name):
    with pytest.raises(ValueError, match="unsafe|ambiguous"):
        ExifWriter.album_name_to_root(name)


def test_manual_album_addition_appends_root_only_and_preserves_tagslist_and_keywords(
    jpeg_file, tmp_path
):
    run_exiftool(
        "-overwrite_original_in_place",
        "-XMP-digiKam:TagsList=foreign",
        "-XMP-digiKam:TagsList=travel/japan",
        "-IPTC:Keywords=Legacy IPTC",
        "-XMP-dc:Subject=Legacy Subject",
        jpeg_file,
    )
    writer = ExifWriter("write", str(tmp_path / "backups"))
    result = writer.write_metadata(
        str(jpeg_file),
        base_metadata(albums=["Summer Trip"]),
        base_metadata(albums=[]),
    )
    assert result.status == "written"
    assert result.changed_fields == ["albums"]
    tags = writer.read_metadata(str(jpeg_file))
    assert writer._as_list(writer._tag(tags, writer.ALBUM_TAG)) == [
        "foreign",
        "travel/japan",
        "summer_trip",
    ]
    legacy = run_exiftool("-j", "-G1", "-IPTC:Keywords", "-XMP-dc:Subject", jpeg_file).stdout
    assert "Legacy IPTC" in legacy
    assert "Legacy Subject" in legacy
    assert list((tmp_path / "backups").iterdir()) == []


@pytest.mark.parametrize(
    ("existing_tag", "album"),
    [("summer_trip", "Summer Trip"), ("summer_trip/city", "Summer Trip")],
)
def test_album_addition_with_existing_exact_or_descendant_needs_no_media_write(
    jpeg_file, tmp_path, monkeypatch, existing_tag, album
):
    run_exiftool(
        "-overwrite_original_in_place",
        f"-XMP-digiKam:TagsList={existing_tag}",
        jpeg_file,
    )
    writer = ExifWriter("write", str(tmp_path / "backups"))
    before = jpeg_file.read_bytes()
    before_stat = jpeg_file.stat()

    def forbidden(*_args, **_kwargs):
        raise AssertionError("no backup or write is needed")

    monkeypatch.setattr(writer, "_create_backup", forbidden)
    result = writer.write_metadata(
        str(jpeg_file),
        base_metadata(albums=[album]),
        base_metadata(albums=[]),
    )
    assert result.status == "unchanged"
    assert result.changed_fields == []
    assert jpeg_file.read_bytes() == before
    after_stat = jpeg_file.stat()
    assert (after_stat.st_mtime_ns, after_stat.st_size) == (
        before_stat.st_mtime_ns,
        before_stat.st_size,
    )
    assert not (tmp_path / "backups").exists()


def test_album_removal_is_additions_only_and_needs_no_media_write(
    jpeg_file, tmp_path, monkeypatch, caplog
):
    run_exiftool(
        "-overwrite_original_in_place",
        "-XMP-digiKam:TagsList=summer_trip",
        "-XMP-digiKam:TagsList=summer_trip/city",
        "-XMP-digiKam:TagsList=foreign",
        jpeg_file,
    )
    writer = ExifWriter("write", str(tmp_path / "backups"))
    before = jpeg_file.read_bytes()

    def forbidden(*_args, **_kwargs):
        raise AssertionError("album removal must not create a transaction")

    monkeypatch.setattr(writer, "_create_backup", forbidden)
    with caplog.at_level("WARNING"):
        result = writer.write_metadata(
            str(jpeg_file),
            base_metadata(albums=[]),
            base_metadata(albums=["Summer Trip"]),
        )
    assert result.status == "unchanged"
    assert jpeg_file.read_bytes() == before
    tags = writer.read_metadata(str(jpeg_file))
    assert writer._as_list(writer._tag(tags, writer.ALBUM_TAG)) == [
        "summer_trip",
        "summer_trip/city",
        "foreign",
    ]
    assert any("tag-derived membership may re-add" in message for message in caplog.messages)
    assert not (tmp_path / "backups").exists()


def test_album_rename_adds_new_root_and_preserves_old_tags(jpeg_file, tmp_path):
    run_exiftool(
        "-overwrite_original_in_place",
        "-XMP-digiKam:TagsList=old_name",
        "-XMP-digiKam:TagsList=old_name/detail",
        jpeg_file,
    )
    writer = ExifWriter("write", str(tmp_path / "backups"))
    result = writer.write_metadata(
        str(jpeg_file),
        base_metadata(albums=["New Name"]),
        base_metadata(albums=["Old Name"]),
    )
    assert result.status == "written"
    tags = writer.read_metadata(str(jpeg_file))
    assert writer._as_list(writer._tag(tags, writer.ALBUM_TAG)) == [
        "old_name",
        "old_name/detail",
        "new_name",
    ]


def test_mixed_album_and_description_change_writes_only_missing_root_and_description():
    writer = ExifWriter("dry-run")
    existing = {writer.ALBUM_TAG: ["foreign", "existing/root"]}
    args, changed, expected = writer._build_plan(
        base_metadata(albums=["Existing", "New Album"], description="new"),
        base_metadata(albums=["Existing"], description="old"),
        False,
        existing,
    )
    assert args == [
        "-XMP-digiKam:TagsList+=new_album",
        "-EXIF:ImageDescription=new",
        "-XMP-dc:Description=new",
    ]
    assert changed == ["albums", "description"]
    assert expected[writer.ALBUM_TAG] == ["foreign", "existing/root", "new_album"]


def test_unsafe_album_addition_fails_before_backup(jpeg_file, tmp_path, monkeypatch):
    writer = ExifWriter("write", str(tmp_path / "backups"))

    def forbidden(*_args, **_kwargs):
        raise AssertionError("unsafe name reached backup creation")

    monkeypatch.setattr(writer, "_create_backup", forbidden)
    with pytest.raises(ValueError, match="unsafe|ambiguous"):
        writer.write_metadata(
            str(jpeg_file),
            base_metadata(albums=["Trips/Japan"]),
            base_metadata(albums=[]),
        )
    assert not (tmp_path / "backups").exists()


def test_album_additions_colliding_on_one_root_fail_before_backup(
    jpeg_file, tmp_path, monkeypatch
):
    writer = ExifWriter("write", str(tmp_path / "backups"))

    def forbidden(*_args, **_kwargs):
        raise AssertionError("ambiguous names reached backup creation")

    monkeypatch.setattr(writer, "_create_backup", forbidden)
    with pytest.raises(ValueError, match="same tag root"):
        writer.write_metadata(
            str(jpeg_file),
            base_metadata(albums=["Family", "FAMILY"]),
            base_metadata(albums=[]),
        )
    assert not (tmp_path / "backups").exists()


def test_write_albums_false_advances_without_tagslist_plan(jpeg_file):
    writer = ExifWriter("dry-run", write_albums=False)
    existing = writer.read_metadata(str(jpeg_file))
    args, changed, expected = writer._build_plan(
        base_metadata(albums=["Summer Trip"]),
        base_metadata(albums=[]),
        False,
        existing,
    )
    assert args == []
    assert changed == []
    assert expected == {}


def test_write_albums_false_does_not_validate_unwritten_album_names(jpeg_file):
    writer = ExifWriter("dry-run", write_albums=False)
    existing = writer.read_metadata(str(jpeg_file))
    args, changed, expected = writer._build_plan(
        base_metadata(albums=["Trips/Japan"]),
        base_metadata(albums=[]),
        False,
        existing,
    )
    assert args == []
    assert changed == []
    assert expected == {}


def test_heic_fixture_album_roundtrip_uses_only_digikam_tagslist(
    staged_heic_copy, tmp_path
):
    run_exiftool(
        "-overwrite_original_in_place",
        "-XMP-digiKam:TagsList=foreign",
        "-XMP-digiKam:TagsList=foreign/child",
        "-IPTC:Keywords=Legacy IPTC",
        "-XMP-dc:Subject=Legacy Subject",
        staged_heic_copy,
    )
    writer = ExifWriter("write", str(tmp_path / "backups"))
    payload_before = writer._image_payload_digest(str(staged_heic_copy))
    result = writer.write_metadata(
        str(staged_heic_copy),
        base_metadata(albums=["Summer Trip"]),
        base_metadata(albums=[]),
    )
    assert result.status == "written"
    tags = writer.read_metadata(str(staged_heic_copy))
    assert writer._as_list(writer._tag(tags, writer.ALBUM_TAG)) == [
        "foreign",
        "foreign/child",
        "summer_trip",
    ]
    legacy = run_exiftool(
        "-j", "-G1", "-IPTC:Keywords", "-XMP-dc:Subject", staged_heic_copy
    ).stdout
    assert "Legacy Subject" in legacy
    assert writer._image_payload_digest(str(staged_heic_copy)) == payload_before
    assert list((tmp_path / "backups").iterdir()) == []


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
    assert list((tmp_path / "backups").iterdir()) == []


def test_repeated_success_and_verified_failure_cycles_leave_backup_dir_empty(
    jpeg_file, tmp_path, monkeypatch
):
    writer = ExifWriter("write", str(tmp_path / "backups"))
    backup_dir = tmp_path / "backups"

    writer.write_metadata(
        str(jpeg_file),
        base_metadata(description="success one"),
        base_metadata(),
    )
    assert list(backup_dir.iterdir()) == []
    successful_bytes = jpeg_file.read_bytes()

    original_run = subprocess.run

    def fail_write(command, *args, **kwargs):
        if "-overwrite_original_in_place" in command:
            jpeg_file.write_bytes(b"simulated damaged transaction")
            return subprocess.CompletedProcess(command, 2, stdout="", stderr="fatal")
        return original_run(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", fail_write)
    with pytest.raises(ExifToolError, match="write failed"):
        writer.write_metadata(
            str(jpeg_file),
            base_metadata(description="failed change"),
            base_metadata(description="success one"),
        )
    assert jpeg_file.read_bytes() == successful_bytes
    assert list(backup_dir.iterdir()) == []

    monkeypatch.setattr(subprocess, "run", original_run)
    writer.write_metadata(
        str(jpeg_file),
        base_metadata(description="success two"),
        base_metadata(description="success one"),
    )
    assert list(backup_dir.iterdir()) == []


def test_cleanup_failure_retains_backup_and_manifest_pair(
    jpeg_file, tmp_path, monkeypatch
):
    writer = ExifWriter("write", str(tmp_path / "backups"))
    real_unlink = Path.unlink
    failed_once = False

    def fail_backup_unlink(path, *args, **kwargs):
        nonlocal failed_once
        if path.suffix == ".bak" and not failed_once:
            failed_once = True
            raise OSError(5, "simulated cleanup failure")
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_backup_unlink)
    with pytest.raises(ExifToolError, match="transaction backup cleanup failed"):
        writer.write_metadata(
            str(jpeg_file), base_metadata(description="written"), base_metadata()
        )
    assert len(list((tmp_path / "backups").glob("*.bak"))) == 1
    assert len(list((tmp_path / "backups").glob("*.bak.json"))) == 1


def test_cleanup_failure_after_verified_rollback_retains_pair(
    jpeg_file, tmp_path, monkeypatch
):
    writer = ExifWriter("write", str(tmp_path / "backups"))
    before = jpeg_file.read_bytes()
    original_run = subprocess.run

    def fail_write(command, *args, **kwargs):
        if "-overwrite_original_in_place" in command:
            jpeg_file.write_bytes(b"damaged")
            return subprocess.CompletedProcess(command, 2, stdout="", stderr="fatal")
        return original_run(command, *args, **kwargs)

    real_unlink = Path.unlink

    def fail_backup_unlink(path, *args, **kwargs):
        if path.suffix == ".bak":
            raise OSError(5, "simulated cleanup failure after rollback")
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", fail_write)
    monkeypatch.setattr(Path, "unlink", fail_backup_unlink)
    with pytest.raises(ExifToolError, match="cleanup failed after verified rollback"):
        writer.write_metadata(
            str(jpeg_file), base_metadata(description="failed"), base_metadata()
        )
    assert jpeg_file.read_bytes() == before
    assert len(list((tmp_path / "backups").glob("*.bak"))) == 1
    assert len(list((tmp_path / "backups").glob("*.bak.json"))) == 1


def test_write_mode_preflight_blocks_retained_transaction_artifacts(tmp_path):
    backup_dir = tmp_path / "backups"
    (backup_dir / "empty" / "nested").mkdir(parents=True)
    ExifWriter("write", str(backup_dir))  # Empty subdirectories are harmless.

    retained = backup_dir / "nested" / "asset.jpg.transaction.bak"
    retained.parent.mkdir()
    retained.write_bytes(b"recovery data")
    (Path(str(retained) + ".json")).write_text("{}")

    with pytest.raises(ExifToolError, match="retained transaction artifact blocks"):
        ExifWriter("write", str(backup_dir))


def test_existing_writer_preflight_blocks_next_write_after_retained_artifact(
    jpeg_file, tmp_path
):
    backup_dir = tmp_path / "backups"
    writer = ExifWriter("write", str(backup_dir))
    backup_dir.mkdir()
    (backup_dir / "unrecovered.bak.json").write_text("{}")

    before = jpeg_file.read_bytes()
    with pytest.raises(ExifToolError, match="retained transaction artifact blocks"):
        writer.write_metadata(
            str(jpeg_file), base_metadata(description="blocked"), base_metadata()
        )
    assert jpeg_file.read_bytes() == before
    assert sorted(path.name for path in backup_dir.iterdir()) == ["unrecovered.bak.json"]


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
    with pytest.raises(ExifToolError, match="retained transaction artifact blocks"):
        ExifWriter("write", str(tmp_path / "backups"))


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
    assert list((tmp_path / "backups").iterdir()) == []


def test_payload_mismatch_rolls_back_and_cleans_transaction(jpeg_file, tmp_path, monkeypatch):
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
    assert list((tmp_path / "backups").iterdir()) == []


def test_unavailable_payload_verifier_fails_before_write_and_cleans_transaction(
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
    assert list((tmp_path / "backups").iterdir()) == []


VIDEO_DATE = {
    "video_utc": "2024:04:05 13:07:08",
    "photo_local": "2024:04:05 06:07:08",
    "photo_offset": "-07:00",
    "photo_fraction": "",
}


def video_metadata(path, **overrides):
    return base_metadata(original_path=path.name, **overrides)


def test_video_location_writes_quicktime_gps_not_exif(quicktime_file, tmp_path):
    writer = ExifWriter("write", str(tmp_path / "backups"))
    before = writer._video_payload_digest(str(quicktime_file))
    result = writer.write_metadata(
        str(quicktime_file),
        video_metadata(quicktime_file, latitude=-33.8567841234, longitude=151.2152971234),
        video_metadata(quicktime_file),
    )
    assert result.status == "written"
    assert result.changed_fields == ["location"]
    tags = writer.read_metadata(str(quicktime_file))
    assert writer._equivalent(
        writer._tag(tags, "Keys:GPSCoordinates"),
        GpsCoordinates(-33.8567841234, 151.2152971234),
    )
    assert abs(writer._tag(tags, "Composite:GPSLatitude") + 33.8567841234) < 1e-6
    assert abs(writer._tag(tags, "Composite:GPSLongitude") - 151.2152971234) < 1e-6
    assert writer._tag(tags, "UserData:GPSCoordinates") is None
    assert writer._video_payload_digest(str(quicktime_file)) == before
    assert list((tmp_path / "backups").iterdir()) == []


def test_video_location_updates_camera_atoms_and_keeps_altitude(quicktime_file, tmp_path):
    run_exiftool(
        "-overwrite_original",
        "-Keys:GPSCoordinates=34.1006, -118.1606, 188.144",
        "-UserData:GPSCoordinates=48.85837, 2.294481",
        quicktime_file,
    )
    writer = ExifWriter("write", str(tmp_path / "backups"))
    previous = video_metadata(quicktime_file, latitude=34.1006, longitude=-118.1606)
    result = writer.write_metadata(
        str(quicktime_file),
        video_metadata(quicktime_file, latitude=37.7749, longitude=-122.4194),
        previous,
    )
    assert result.status == "written"
    tags = writer.read_metadata(str(quicktime_file))
    assert writer._equivalent(
        writer._tag(tags, "Keys:GPSCoordinates"), GpsCoordinates(37.7749, -122.4194, 188.144)
    )
    assert writer._equivalent(
        writer._tag(tags, "UserData:GPSCoordinates"), GpsCoordinates(37.7749, -122.4194)
    )
    assert abs(writer._tag(tags, "Composite:GPSLatitude") - 37.7749) < 1e-6


def test_video_location_clear_removes_every_gps_atom(quicktime_file, tmp_path):
    run_exiftool(
        "-overwrite_original",
        "-Keys:GPSCoordinates=34.1006, -118.1606",
        "-UserData:GPSCoordinates=34.1006, -118.1606",
        quicktime_file,
    )
    writer = ExifWriter("write", str(tmp_path / "backups"))
    result = writer.write_metadata(
        str(quicktime_file),
        video_metadata(quicktime_file),
        video_metadata(quicktime_file, latitude=34.1006, longitude=-118.1606),
    )
    assert result.status == "written"
    tags = writer.read_metadata(str(quicktime_file))
    for tag in ("Keys:GPSCoordinates", "UserData:GPSCoordinates", "Composite:GPSLatitude"):
        assert writer._tag(tags, tag) is None


def test_video_date_updates_existing_device_capture_tags(quicktime_file, tmp_path):
    run_exiftool(
        "-overwrite_original",
        "-Keys:CreationDate=2020:01:01 00:00:00-08:00",
        "-UserData:DateTimeOriginal=2020:01:01 00:00:00-08:00",
        quicktime_file,
    )
    writer = ExifWriter("write", str(tmp_path / "backups"))
    before = writer._video_payload_digest(str(quicktime_file))
    result = writer.write_metadata(
        str(quicktime_file),
        video_metadata(quicktime_file, date_action="set", date_time=VIDEO_DATE),
        video_metadata(quicktime_file),
    )
    assert result.status == "written"
    tags = writer.read_metadata(str(quicktime_file))
    assert writer._tag(tags, "Keys:CreationDate") == "2024:04:05 06:07:08-07:00"
    assert writer._tag(tags, "UserData:DateTimeOriginal") == "2024:04:05 06:07:08-07:00"
    assert writer._tag(tags, "QuickTime:CreateDate") == "2024:04:05 13:07:08+00:00"
    assert writer._video_payload_digest(str(quicktime_file)) == before


def test_video_date_without_device_capture_tags_adds_none(quicktime_file, tmp_path):
    writer = ExifWriter("write", str(tmp_path / "backups"))
    result = writer.write_metadata(
        str(quicktime_file),
        video_metadata(quicktime_file, date_action="set", date_time=VIDEO_DATE),
        video_metadata(quicktime_file),
    )
    assert result.status == "written"
    tags = writer.read_metadata(str(quicktime_file))
    assert writer._tag(tags, "Keys:CreationDate") is None
    assert writer._tag(tags, "UserData:DateTimeOriginal") is None


def test_video_capture_date_without_offset_writes_verifiable_utc_instant(mp4_file, tmp_path):
    run_exiftool("-overwrite_original", "-Keys:CreationDate=2020:01:01 00:00:00-08:00", mp4_file)
    writer = ExifWriter("write", str(tmp_path / "backups"))
    result = writer.write_metadata(
        str(mp4_file),
        video_metadata(
            mp4_file, date_action="set", date_time={**VIDEO_DATE, "photo_offset": ""}
        ),
        video_metadata(mp4_file),
    )
    assert result.status == "written"
    tags = writer.read_metadata(str(mp4_file))
    assert writer._tag(tags, "Keys:CreationDate") == "2024:04:05 13:07:08+00:00"


def test_video_plan_never_targets_exif_gps(mp4_file):
    writer = ExifWriter("dry-run")
    args, changed, expected = writer._build_plan(
        video_metadata(mp4_file, latitude=1e-05, longitude=-0.0),
        video_metadata(mp4_file),
        True,
        writer.read_metadata(str(mp4_file)),
    )
    assert changed == ["location"]
    assert args == ["-Keys:GPSCoordinates=0.00001, 0"]
    assert not any(tag.startswith("EXIF:") for tag in expected)


def test_unparseable_existing_video_gps_fails_closed_before_any_write(mp4_file):
    writer = ExifWriter("dry-run")
    with pytest.raises(ValueError, match="unparseable existing GPSCoordinates"):
        writer._build_plan(
            video_metadata(mp4_file, latitude=1.0, longitude=2.0),
            video_metadata(mp4_file),
            True,
            {"Keys:GPSCoordinates": "north-ish"},
        )


def test_gps_equivalence_requires_exact_component_count():
    expected = GpsCoordinates(1.0, 2.0)
    assert ExifWriter._equivalent("1.0 2.0", expected)
    assert not ExifWriter._equivalent("1.0 2.0 0", expected)
    assert not ExifWriter._equivalent("1.0", expected)
    assert not ExifWriter._equivalent(None, expected)
    assert ExifWriter._equivalent("1 2 3.5", GpsCoordinates(1.0, 2.0, 3.5))
