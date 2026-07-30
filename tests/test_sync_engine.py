import subprocess

from src.exif_writer import ExifWriter, WriteResult
from src.immich_client import AlbumMapResult
from src.metadata import map_asset_metadata
from src.state_manager import StateManager
from src.sync_engine import SyncEngine


class FakeClient:
    def __init__(self, assets, album_result):
        self.assets = {asset["id"]: asset for asset in assets}
        self.album_result = album_result

    def build_asset_album_map(self):
        return self.album_result

    def get_all_assets_paginated(self, _timestamp):
        yield [{"id": asset_id} for asset_id in self.assets]

    def get_asset_by_id(self, asset_id):
        return self.assets[asset_id]


def asset(asset_id, path):
    return {
        "id": asset_id,
        "originalPath": path,
        "localDateTime": "2024-01-01T01:02:03.000Z",
        "isFavorite": False,
        "exifInfo": {"description": "", "dateTimeOriginal": "2024-01-01T01:02:03Z"},
    }


def test_baseline_is_true_read_only(jpeg_file, tmp_path, monkeypatch):
    state = StateManager(str(tmp_path / "state.json"))
    client = FakeClient([asset("a", jpeg_file.name)], AlbumMapResult({"a": ["Album"]}, 1))
    writer = ExifWriter("baseline")

    def forbidden(*args, **kwargs):
        raise AssertionError("baseline touched ExifTool/media metadata")

    monkeypatch.setattr(writer, "read_metadata", forbidden)
    monkeypatch.setattr(writer, "write_metadata", forbidden)
    before = jpeg_file.read_bytes()
    engine = SyncEngine(client, writer, state, str(tmp_path), "baseline")
    assert engine.run_sync() == (1, 0)
    assert jpeg_file.read_bytes() == before
    assert state.is_baseline_complete()
    assert state.get_album_count() == 1
    assert state.get_asset_metadata("a")["albums"] == ["Album"]


def test_abort_on_unexpected_zero_album_response(jpeg_file, tmp_path):
    state = StateManager(str(tmp_path / "state.json"))
    state.set_album_count(3)
    state.set_baseline_complete()
    state.save()
    client = FakeClient([asset("a", jpeg_file.name)], AlbumMapResult({}, 0))
    writer = ExifWriter("dry-run")
    engine = SyncEngine(client, writer, state, str(tmp_path), "dry-run")
    assert engine.run_sync() == (0, 1)
    assert state.get_album_count() == 3


def test_dry_run_does_not_advance_state(jpeg_file, tmp_path):
    state = StateManager(str(tmp_path / "state.json"))
    old_time = "2000-01-01T00:00:00Z"
    state.set_last_sync_time(old_time)
    client = FakeClient([asset("a", jpeg_file.name)], AlbumMapResult({}, 0))
    engine = SyncEngine(client, ExifWriter("dry-run"), state, str(tmp_path), "dry-run")
    assert engine.run_sync() == (1, 0)
    assert state.get_last_sync_time() == old_time
    assert state.get_asset_metadata("a") is None


def test_write_new_asset_seeds_without_writer_or_file_touch(
    jpeg_file, tmp_path, monkeypatch, caplog
):
    state = StateManager(str(tmp_path / "state.json"))
    state.set_baseline_complete()
    state.save()
    client = FakeClient(
        [asset("new", jpeg_file.name)], AlbumMapResult({"new": ["Imported"]}, 1)
    )
    writer = ExifWriter("write", str(tmp_path / "backups"))

    def forbidden(*_args, **_kwargs):
        raise AssertionError("new asset seed invoked ExifTool")

    monkeypatch.setattr(writer, "read_metadata", forbidden)
    monkeypatch.setattr(writer, "write_metadata", forbidden)
    before = jpeg_file.read_bytes()
    before_stat = jpeg_file.stat()
    with caplog.at_level("INFO"):
        result = SyncEngine(client, writer, state, str(tmp_path), "write").run_sync()
    assert result == (1, 0)
    assert jpeg_file.read_bytes() == before
    after_stat = jpeg_file.stat()
    assert (after_stat.st_mtime_ns, after_stat.st_size) == (
        before_stat.st_mtime_ns,
        before_stat.st_size,
    )
    assert state.get_asset_metadata("new")["albums"] == ["Imported"]
    assert any("SEED ONLY" in message and "asset=new" in message for message in caplog.messages)


def test_seeded_asset_later_album_assignment_with_existing_root_commits_without_write(
    jpeg_file, tmp_path, monkeypatch
):
    state = StateManager(str(tmp_path / "state.json"))
    state.set_baseline_complete()
    state.save()
    writer = ExifWriter("write", str(tmp_path / "backups"))
    subprocess.run(
        [
            "exiftool",
            "-overwrite_original_in_place",
            "-XMP-digiKam:TagsList=summer_trip",
            str(jpeg_file),
        ],
        check=True,
        capture_output=True,
    )
    before = jpeg_file.read_bytes()
    before_stat = jpeg_file.stat()

    first_client = FakeClient([asset("new", jpeg_file.name)], AlbumMapResult({}, 1))
    assert SyncEngine(first_client, writer, state, str(tmp_path), "write").run_sync() == (1, 0)
    assert state.get_asset_metadata("new")["albums"] == []

    def forbidden(*_args, **_kwargs):
        raise AssertionError("existing root must not invoke a media transaction")

    monkeypatch.setattr(writer, "_create_backup", forbidden)
    second_client = FakeClient(
        [asset("new", jpeg_file.name)],
        AlbumMapResult({"new": ["Summer Trip"]}, 1),
    )
    assert SyncEngine(second_client, writer, state, str(tmp_path), "write").run_sync() == (1, 0)
    assert state.get_asset_metadata("new")["albums"] == ["Summer Trip"]
    assert jpeg_file.read_bytes() == before
    after_stat = jpeg_file.stat()
    assert (after_stat.st_mtime_ns, after_stat.st_size) == (
        before_stat.st_mtime_ns,
        before_stat.st_size,
    )
    assert not (tmp_path / "backups").exists()


def test_album_removal_commits_snapshot_without_deleting_tag_or_writing(
    jpeg_file, tmp_path, monkeypatch
):
    state = StateManager(str(tmp_path / "state.json"))
    state.set_baseline_complete()
    old_asset = asset("owned", jpeg_file.name)
    state.set_asset_metadata("owned", map_asset_metadata(old_asset, ["Summer Trip"]))
    state.save()
    subprocess.run(
        [
            "exiftool",
            "-overwrite_original_in_place",
            "-XMP-digiKam:TagsList=summer_trip/city",
            str(jpeg_file),
        ],
        check=True,
        capture_output=True,
    )
    before = jpeg_file.read_bytes()
    writer = ExifWriter("write", str(tmp_path / "backups"))

    def forbidden(*_args, **_kwargs):
        raise AssertionError("album removal must not invoke a media transaction")

    monkeypatch.setattr(writer, "_create_backup", forbidden)
    client = FakeClient([asset("owned", jpeg_file.name)], AlbumMapResult({}, 1))
    assert SyncEngine(client, writer, state, str(tmp_path), "write").run_sync() == (1, 0)
    assert state.get_asset_metadata("owned")["albums"] == []
    assert jpeg_file.read_bytes() == before
    assert not (tmp_path / "backups").exists()


def test_dry_run_new_asset_reports_seed_without_state_advance(
    jpeg_file, tmp_path, monkeypatch, caplog
):
    state = StateManager(str(tmp_path / "state.json"))
    writer = ExifWriter("dry-run")

    def forbidden(*_args, **_kwargs):
        raise AssertionError("new dry-run seed touched ExifTool")

    monkeypatch.setattr(writer, "write_metadata", forbidden)
    client = FakeClient([asset("new", jpeg_file.name)], AlbumMapResult({}, 0))
    with caplog.at_level("INFO"):
        result = SyncEngine(client, writer, state, str(tmp_path), "dry-run").run_sync()
    assert result == (1, 0)
    assert state.get_asset_metadata("new") is None
    assert any("would seed ownership state" in message for message in caplog.messages)


def test_error_cycle_discards_staged_new_asset_seeds(jpeg_file, tmp_path):
    state_path = tmp_path / "state.json"
    state = StateManager(str(state_path))
    state.set_baseline_complete()
    state.set_last_sync_time("2000-01-01T00:00:00Z")
    state.save()
    good = asset("a-good", jpeg_file.name)
    missing = asset("z-missing", "missing.jpg")
    client = FakeClient([good, missing], AlbumMapResult({}, 0))
    writer = ExifWriter("write", str(tmp_path / "backups"))

    # The new-asset seed path intentionally does not require a present media
    # file. Force a later, existing-state asset down normal path validation so
    # the cycle fails after the first seed has been staged.
    state.set_asset_metadata("z-missing", {
        "albums": [], "is_favorite": True, "description": "", "latitude": None,
        "longitude": None, "date_action": "preserve", "date_time": None,
        "original_path": "missing.jpg",
    })
    state.save()
    assert SyncEngine(client, writer, state, str(tmp_path), "write").run_sync() == (1, 1)
    assert state.get_asset_metadata("a-good") is None
    assert state.get_last_sync_time() == "2000-01-01T00:00:00Z"
    reloaded = StateManager(str(state_path))
    assert reloaded.get_asset_metadata("a-good") is None
    assert reloaded.get_last_sync_time() == "2000-01-01T00:00:00Z"


def test_write_existing_owned_asset_keeps_normal_writer_path(
    jpeg_file, tmp_path, monkeypatch
):
    state = StateManager(str(tmp_path / "state.json"))
    state.set_baseline_complete()
    old = asset("owned", jpeg_file.name)
    old["exifInfo"]["description"] = "old"
    current = asset("owned", jpeg_file.name)
    current["exifInfo"]["description"] = "new"
    state.set_asset_metadata("owned", map_asset_metadata(old, []))
    state.save()
    client = FakeClient([current], AlbumMapResult({}, 0))
    writer = ExifWriter("write", str(tmp_path / "backups"))
    calls = []

    def observed(file_path, metadata, previous):
        calls.append((file_path, metadata, previous))
        return WriteResult(True, "written", changed_fields=["description"])

    monkeypatch.setattr(writer, "write_metadata", observed)
    assert SyncEngine(client, writer, state, str(tmp_path), "write").run_sync() == (1, 0)
    assert len(calls) == 1
    assert calls[0][1]["description"] == "new"
    assert calls[0][2]["description"] == "old"
    assert state.get_asset_metadata("owned")["description"] == "new"


def test_path_escape_fails_closed(jpeg_file, tmp_path):
    library = tmp_path / "library"
    library.mkdir()
    state = StateManager(str(tmp_path / "state.json"))
    client = FakeClient([asset("a", str(jpeg_file))], AlbumMapResult({}, 0))
    engine = SyncEngine(client, ExifWriter("baseline"), state, str(library), "baseline")
    assert engine.run_sync() == (0, 1)
    assert not state.is_baseline_complete()


def test_symlink_inside_library_fails_closed(jpeg_file, tmp_path):
    library = tmp_path / "library"
    library.mkdir()
    (library / "linked.jpg").symlink_to(jpeg_file)
    state = StateManager(str(tmp_path / "state.json"))
    client = FakeClient([asset("a", "linked.jpg")], AlbumMapResult({}, 0))
    engine = SyncEngine(client, ExifWriter("baseline"), state, str(library), "baseline")
    assert engine.run_sync() == (0, 1)
    assert not state.is_baseline_complete()


def test_no_max_assets_cap(tmp_path):
    count = 1001
    assets = []
    for index in range(count):
        path = tmp_path / f"asset-{index}.jpg"
        path.touch()
        assets.append(asset(str(index), path.name))
    state = StateManager(str(tmp_path / "state.json"))
    client = FakeClient(assets, AlbumMapResult({}, 0))
    engine = SyncEngine(client, ExifWriter("baseline"), state, str(tmp_path), "baseline")
    assert engine.run_sync() == (count, 0)
    assert len(list(state.iter_asset_ids())) == count
