"""Validated YAML configuration with conservative operation defaults."""
from __future__ import annotations

import os
from typing import Any, Dict

import yaml


def _environment_bool(value: str) -> bool:
    normalized = value.strip().casefold()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"invalid boolean environment value: {value!r}")


def _configured_bool(value: Any, field: str) -> bool:
    if isinstance(value, bool):
        return value
    raise ValueError(f"{field} must be a boolean")


class Config:
    def __init__(self, config_path: str = "/app/config/config.yaml"):
        self.config_path = config_path
        self._config = self._load_config()
        self._validate_config()

    def _load_config(self) -> Dict[str, Any]:
        try:
            with open(self.config_path, "r", encoding="utf-8") as stream:
                config = yaml.safe_load(stream) or {}
        except FileNotFoundError as exc:
            raise FileNotFoundError(f"configuration file not found: {self.config_path}") from exc
        except yaml.YAMLError as exc:
            raise ValueError(f"invalid YAML in configuration file: {exc}") from exc
        if not isinstance(config, dict):
            raise ValueError("configuration root must be a mapping")
        self._apply_env_overrides(config)
        return config

    @staticmethod
    def _apply_env_overrides(config: Dict[str, Any]) -> None:
        mappings = {
            "IMMICH_API_KEY": ("immich", "api_key", str),
            "IMMICH_URL": ("immich", "url", str),
            "MEDIA_PATH": ("paths", "media_path", str),
            "STATE_FILE": ("paths", "state_file", str),
            "BACKUP_DIR": ("paths", "backup_dir", str),
            "SYNC_INTERVAL": ("sync", "interval", int),
            "WRITE_ALBUMS": ("sync", "write_albums", _environment_bool),
            "OPERATION_MODE": ("sync", "mode", str),
            "LOG_LEVEL": ("logging", "level", str),
        }
        for env, (section, key, convert) in mappings.items():
            if env in os.environ:
                config.setdefault(section, {})[key] = convert(os.environ[env])

    def _validate_config(self) -> None:
        for section, key in (("immich", "url"), ("immich", "api_key"), ("paths", "media_path")):
            if not self._config.get(section, {}).get(key):
                raise ValueError(f"missing required configuration field: {section}.{key}")
        key = str(self._config["immich"]["api_key"])
        if key == "***" or (key.startswith("YOUR_") and key.endswith("_HERE")):
            raise ValueError("Immich API key is still a placeholder")
        if self.operation_mode not in {"dry-run", "baseline", "write"}:
            raise ValueError("sync.mode must be dry-run, baseline, or write")
        if self.sync_interval <= 0:
            raise ValueError("sync.interval must be positive")
        # Access the property during validation so quoted YAML strings cannot
        # silently become truthy and enable album writeback.
        _ = self.write_albums
        if self.operation_mode == "write" and not self.backup_dir:
            raise ValueError("paths.backup_dir is mandatory in write mode")
        if self.log_level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError("invalid logging.level")

    @property
    def immich_url(self) -> str:
        return str(self._config["immich"]["url"]).rstrip("/")

    @property
    def immich_api_key(self) -> str:
        return str(self._config["immich"]["api_key"])

    @property
    def media_path(self) -> str:
        return str(self._config["paths"]["media_path"])

    @property
    def state_file(self) -> str:
        return str(self._config.get("paths", {}).get("state_file", "/app/state/sync_state.json"))

    @property
    def backup_dir(self) -> str | None:
        value = self._config.get("paths", {}).get("backup_dir")
        return str(value) if value else None

    @property
    def operation_mode(self) -> str:
        # Safe default for all migrated upstream configurations.
        return str(self._config.get("sync", {}).get("mode", "dry-run")).lower()

    @property
    def sync_interval(self) -> int:
        return int(self._config.get("sync", {}).get("interval", 900))

    @property
    def run_once(self) -> bool:
        return bool(self._config.get("sync", {}).get("run_once", False))

    @property
    def write_albums(self) -> bool:
        # Album membership is portable metadata by default. Operators can still
        # disable album writeback without disabling other owned fields.
        return _configured_bool(
            self._config.get("sync", {}).get("write_albums", True),
            "sync.write_albums",
        )

    @property
    def log_level(self) -> str:
        return str(self._config.get("logging", {}).get("level", "INFO")).upper()

    @property
    def log_file(self) -> str:
        return str(self._config.get("logging", {}).get("file", "/app/logs/exif-writer.log"))
