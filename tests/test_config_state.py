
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
    assert Config(str(config_file(tmp_path))).operation_mode == "dry-run"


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
