
from src.exif_writer import ExifWriter
from src.immich_client import AlbumMapResult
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
