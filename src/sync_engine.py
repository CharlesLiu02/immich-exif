"""Fail-closed Immich-to-file synchronization engine."""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Tuple

from .exif_writer import ExifToolError, ExifWriter, UnsupportedFormatError
from .immich_client import AlbumMapResult, ImmichApiClient, ImmichApiError
from .metadata import MetadataValidationError, map_asset_metadata
from .state_manager import StateManager

logger = logging.getLogger(__name__)


class SyncSafetyError(RuntimeError):
    pass


class SyncEngine:
    def __init__(
        self,
        client: ImmichApiClient,
        exif_writer: ExifWriter,
        state_manager: StateManager,
        media_path: str,
        mode: str = "dry-run",
    ):
        if mode not in {"dry-run", "baseline", "write"}:
            raise ValueError(f"invalid mode: {mode}")
        self.client = client
        self.exif_writer = exif_writer
        self.state_manager = state_manager
        self.media_path = Path(media_path).resolve()
        self.mode = mode

    def _validate_album_result(self, result: AlbumMapResult) -> None:
        previous_count = self.state_manager.get_album_count()
        if previous_count is not None and previous_count > 0 and result.album_count == 0:
            raise SyncSafetyError(
                f"album API unexpectedly returned zero albums; previous successful count was {previous_count}"
            )

    def run_sync(self) -> Tuple[int, int]:
        logger.info("Starting %s sync", self.mode)
        last_sync_time = self.state_manager.get_last_sync_time() or "1800-01-01T00:00:00.000Z"
        processed = 0
        errors = 0

        try:
            album_result = self.client.build_asset_album_map()
            self._validate_album_result(album_result)

            assets_to_process = set()
            for batch in self.client.get_all_assets_paginated(last_sync_time):
                for asset in batch:
                    asset_id = asset.get("id") if isinstance(asset, dict) else None
                    if not asset_id:
                        raise ImmichApiError("asset search returned an item without id")
                    assets_to_process.add(str(asset_id))

            # Album removals matter too: compare every state-owned asset, not only
            # assets that remain present in the current album map.
            assets_to_check = set(self.state_manager.iter_asset_ids()) | set(album_result.asset_albums)
            for asset_id in assets_to_check:
                old = self.state_manager.get_asset_metadata(asset_id) or {}
                if sorted(old.get("albums") or []) != sorted(album_result.asset_albums.get(asset_id, [])):
                    assets_to_process.add(asset_id)

            for asset_id in sorted(assets_to_process):
                try:
                    asset = self.client.get_asset_by_id(asset_id)
                    outcome = self._process_asset(asset, album_result.asset_albums)
                    if outcome:
                        processed += 1
                except (ImmichApiError, MetadataValidationError, ExifToolError,
                        UnsupportedFormatError, OSError, ValueError) as exc:
                    errors += 1
                    logger.error("Asset %s failed safely: %s", asset_id, exc)

            if errors:
                logger.error("Sync had %d errors; cursor and album health state will not advance", errors)
            else:
                if self.mode in {"baseline", "write"}:
                    self.state_manager.set_album_count(album_result.album_count)
                    self.state_manager.set_last_sync_time(datetime.now(timezone.utc).isoformat())
                    if self.mode == "baseline":
                        self.state_manager.set_baseline_complete()
                self.state_manager.save()
        except Exception as exc:
            logger.error("Sync aborted safely: %s", exc)
            return processed, errors + 1
        return processed, errors

    def _process_asset(self, asset: Dict[str, Any], album_map: Dict[str, list]) -> bool:
        asset_id = asset.get("id")
        if not asset_id:
            raise MetadataValidationError("asset missing id")
        asset_id = str(asset_id)
        metadata = map_asset_metadata(asset, album_map.get(asset_id, []))
        previous = self.state_manager.get_asset_metadata(asset_id)

        if self.mode == "baseline":
            # True read-only initialization: classify/read no media metadata and
            # invoke no ExifTool write. State ownership starts strictly from the
            # current Immich values.
            self._get_file_path(metadata["original_path"])
            self.state_manager.merge_asset_metadata(asset_id, metadata)
            return True

        if not self.state_manager.has_metadata_changed(asset_id, metadata):
            return False

        file_path = self._get_file_path(metadata["original_path"])
        result = self.exif_writer.write_metadata(file_path, metadata, previous)
        if result.ok and self.mode == "write":
            self.state_manager.merge_asset_metadata(asset_id, metadata)
        # Dry-run never mutates ownership/cursors, so every later dry-run remains
        # an honest preview against the last committed write/baseline state.
        return result.ok

    def _get_file_path(self, original_path: str) -> str:
        if not original_path:
            raise MetadataValidationError("asset missing originalPath")
        raw = Path(original_path)
        candidate = raw if raw.is_absolute() and str(raw).startswith(str(self.media_path)) else self.media_path / str(raw).lstrip("/")
        if candidate.is_symlink():
            raise SyncSafetyError(f"asset path is a symbolic link: {original_path}")
        resolved = candidate.resolve(strict=False)
        try:
            resolved.relative_to(self.media_path)
        except ValueError as exc:
            raise SyncSafetyError(f"asset path escapes configured media root: {original_path}") from exc
        if not resolved.exists():
            raise FileNotFoundError(str(resolved))
        return str(resolved)
