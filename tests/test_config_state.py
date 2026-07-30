
import pytest
import yaml

from src.config import Config
from src.state_manager import StateManager


def config_file(tmp_path, mode=None, backup=True):
    content = {
        "immich": {"url": "http://example.test", "api_key": "real-key"},
        "paths": {"media_path": str(tmp_path / "media")},
        "sync": {},
    }
    if mode is not None:
        content["sync"]["mode"] = mode
    if backup:
        content["paths"]["backup_dir"] = str(tmp_path / "backup")
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(content))
    return path


def test_config_defaults_to_dry_run(tmp_path):
    config = Config(str(config_file(tmp_path)))
    assert config.operation_mode == "dry-run"
    assert config.write_albums is False


@pytest.mark.parametrize(
    ("value", "expected"),
    [("true", True), ("YES", True), ("1", True), ("false", False), ("off", False), ("0", False)],
)
def test_write_albums_environment_override(tmp_path, monkeypatch, value, expected):
    monkeypatch.setenv("WRITE_ALBUMS", value)
    assert Config(str(config_file(tmp_path))).write_albums is expected


def test_invalid_write_albums_environment_override_fails(tmp_path, monkeypatch):
    monkeypatch.setenv("WRITE_ALBUMS", "sometimes")
    with pytest.raises(ValueError, match="invalid boolean"):
        Config(str(config_file(tmp_path)))


def test_write_albums_yaml_must_be_boolean(tmp_path):
    path = config_file(tmp_path)
    content = yaml.safe_load(path.read_text())
    content["sync"]["write_albums"] = "false"
    path.write_text(yaml.safe_dump(content))
    with pytest.raises(ValueError, match="sync.write_albums must be a boolean"):
        Config(str(path))


def test_write_requires_backup_dir(tmp_path):
    with pytest.raises(ValueError, match="backup_dir"):
        Config(str(config_file(tmp_path, "write", backup=False)))


def test_corrupt_state_fails_closed(tmp_path):
    path = tmp_path / "state.json"
    path.write_text("{broken")
    with pytest.raises(ValueError, match="refusing"):
        StateManager(str(path))


def test_date_preserve_merge_retains_owned_date(tmp_path):
    state = StateManager(str(tmp_path / "state.json"))
    old = {"date_action": "set", "date_time": {"source": "old"}, "albums": []}
    state.set_asset_metadata("a", old)
    merged = state.merge_asset_metadata("a", {"date_action": "preserve", "date_time": None, "albums": []})
    assert merged["date_action"] == "set"
    assert merged["date_time"] == {"source": "old"}
