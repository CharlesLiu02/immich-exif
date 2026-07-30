"""Atomic sync state with explicit ownership and album health state."""
from __future__ import annotations

import json
import logging
import os
import tempfile
from copy import deepcopy
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)


class StateManager:
    """Track values this service owns; never infer ownership from file tags."""

    STATE_VERSION = 2

    def __init__(self, state_file_path: str = "/app/state/sync_state.json"):
        self.state_file_path = state_file_path
        self._state: Dict[str, Any] = {
            "version": self.STATE_VERSION,
            "baseline_complete": False,
            "last_sync_time": None,
            "album_count": None,
            "asset_metadata": {},
            "stats": {"total_synced": 0, "last_sync_duration": 0.0, "errors": 0},
        }
        self.load()

    def load(self) -> None:
        if not os.path.exists(self.state_file_path):
            logger.info("State file does not exist; state is uninitialized: %s", self.state_file_path)
            return
        try:
            with open(self.state_file_path, "r", encoding="utf-8") as stream:
                loaded = json.load(stream)
        except (json.JSONDecodeError, OSError) as exc:
            raise ValueError(f"refusing to use unreadable state file {self.state_file_path}: {exc}") from exc
        if not isinstance(loaded, dict) or not isinstance(loaded.get("asset_metadata", {}), dict):
            raise ValueError(f"invalid state file structure: {self.state_file_path}")
        self._state.update(loaded)
        self._state.setdefault("version", 1)
        self._state.setdefault("baseline_complete", False)
        self._state.setdefault("album_count", None)
        self._state.setdefault("asset_metadata", {})
        self._state.setdefault("stats", {"total_synced": 0, "last_sync_duration": 0.0, "errors": 0})
        logger.info("Loaded state with %d assets", len(self._state["asset_metadata"]))

    def _save_payload(self, payload: Dict[str, Any]) -> None:
        directory = os.path.dirname(self.state_file_path) or "."
        os.makedirs(directory, exist_ok=True)
        fd, temp_path = tempfile.mkstemp(dir=directory, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(payload, stream, indent=2, sort_keys=True)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp_path, self.state_file_path)
        except Exception:
            try:
                os.unlink(temp_path)
            except OSError:
                pass
            raise

    def save(self) -> None:
        self._save_payload(self._state)

    def commit_sync(
        self,
        asset_updates: Dict[str, Dict[str, Any]],
        album_count: int,
        last_sync_time: str,
        baseline_complete: bool = False,
    ) -> None:
        """Atomically persist a successful cycle without mutating live state first.

        Asset processing can take a long time and one late failure must not leak
        earlier ownership seeds/updates into a later ``save()`` call. Build the
        entire next state separately, publish it atomically, and only then make
        it visible in memory.
        """
        if album_count < 0:
            raise ValueError("album count cannot be negative")
        proposed = deepcopy(self._state)
        proposed["version"] = self.STATE_VERSION
        proposed["album_count"] = album_count
        proposed["last_sync_time"] = last_sync_time
        if baseline_complete:
            proposed["baseline_complete"] = True
        proposed_assets = proposed.setdefault("asset_metadata", {})
        for asset_id, metadata in asset_updates.items():
            proposed_assets[asset_id] = metadata.copy()
        self._save_payload(proposed)
        self._state = proposed

    def is_baseline_complete(self) -> bool:
        return bool(self._state.get("baseline_complete", False))

    def set_baseline_complete(self, value: bool = True) -> None:
        self._state["baseline_complete"] = value
        self._state["version"] = self.STATE_VERSION

    def get_last_sync_time(self) -> Optional[str]:
        return self._state.get("last_sync_time")

    def set_last_sync_time(self, timestamp: str) -> None:
        self._state["last_sync_time"] = timestamp

    def get_album_count(self) -> Optional[int]:
        return self._state.get("album_count")

    def set_album_count(self, count: int) -> None:
        if count < 0:
            raise ValueError("album count cannot be negative")
        self._state["album_count"] = count

    def get_asset_metadata(self, asset_id: str) -> Optional[Dict[str, Any]]:
        value = self._state["asset_metadata"].get(asset_id)
        return value.copy() if value is not None else None

    def set_asset_metadata(self, asset_id: str, metadata: Dict[str, Any]) -> None:
        # This snapshot is the prior Immich state used for field deltas. Album
        # removals advance the snapshot but deliberately never delete file tags.
        self._state["asset_metadata"][asset_id] = metadata.copy()

    def remove_asset_metadata(self, asset_id: str) -> None:
        self._state["asset_metadata"].pop(asset_id, None)

    def iter_asset_ids(self):
        return iter(self._state["asset_metadata"].keys())

    def has_metadata_changed(self, asset_id: str, new_metadata: Dict[str, Any]) -> bool:
        previous = self.get_asset_metadata(asset_id)
        if previous is None:
            return True
        for field in (
            "albums", "is_favorite", "description", "latitude", "longitude",
            "date_action", "date_time", "original_path",
        ):
            old = previous.get(field)
            new = new_metadata.get(field)
            if field == "albums":
                old, new = sorted(old or []), sorted(new or [])
            # A partial API response means preserve date and does not overwrite
            # the date ownership snapshot with an apparent deletion.
            if field in {"date_action", "date_time"} and new_metadata.get("date_action") == "preserve":
                continue
            if old != new:
                return True
        return False

    def merge_asset_metadata(self, asset_id: str, metadata: Dict[str, Any]) -> Dict[str, Any]:
        previous = self.get_asset_metadata(asset_id) or {}
        merged = self.merge_metadata(previous, metadata)
        self.set_asset_metadata(asset_id, merged)
        return merged

    @staticmethod
    def merge_metadata(previous: Dict[str, Any], metadata: Dict[str, Any]) -> Dict[str, Any]:
        """Return the ownership merge used by both staged and immediate updates."""
        merged = {**previous, **metadata}
        if metadata.get("date_action") == "preserve":
            if "date_action" in previous:
                merged["date_action"] = previous["date_action"]
            if "date_time" in previous:
                merged["date_time"] = previous["date_time"]
        return merged

    def update_stats(self, total_synced_delta: int = 0, duration: float = 0.0, errors_delta: int = 0) -> None:
        stats = self._state["stats"]
        stats["total_synced"] = stats.get("total_synced", 0) + total_synced_delta
        stats["last_sync_duration"] = duration
        stats["errors"] = stats.get("errors", 0) + errors_delta

    def get_stats(self) -> Dict[str, Any]:
        return self._state["stats"].copy()
