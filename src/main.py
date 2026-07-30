"""Service entry point."""
from __future__ import annotations

import logging
import os
import time
import traceback
from datetime import datetime, timedelta

from .config import Config
from .exif_writer import ExifWriter
from .immich_client import ImmichApiClient
from .state_manager import StateManager
from .sync_engine import SyncEngine


def setup_logging(config: Config):
    directory = os.path.dirname(config.log_file) or "."
    os.makedirs(directory, exist_ok=True)
    formatter = logging.Formatter("%(asctime)s - %(name)s - %(levelname)s - %(message)s")
    handlers = [logging.StreamHandler(), logging.FileHandler(config.log_file)]
    for handler in handlers:
        handler.setLevel(config.log_level)
        handler.setFormatter(formatter)
    root = logging.getLogger()
    root.setLevel(config.log_level)
    root.handlers.clear()
    root.handlers.extend(handlers)
    return logging.getLogger(__name__)


def main():
    config = Config()
    logger = setup_logging(config)
    logger.info("Immich EXIF Writer (hardened fork) starting in mode=%s", config.operation_mode)
    if config.operation_mode == "write":
        logger.warning(
            "REAL WRITES ENABLED; transactional backup, metadata readback, and "
            "media-payload verification are mandatory"
        )
    elif config.operation_mode == "baseline":
        logger.info("BASELINE ONLY: media files are not written")
    else:
        logger.info("DRY RUN: media and sync state are not advanced")

    client = ImmichApiClient(config.immich_url, config.immich_api_key)
    writer = ExifWriter(
        config.operation_mode,
        config.backup_dir,
        write_albums=config.write_albums,
    )
    state = StateManager(config.state_file)
    if config.operation_mode == "write" and not state.is_baseline_complete():
        raise RuntimeError(
            "write mode requires a completed read-only baseline; run once with sync.mode=baseline first"
        )
    engine = SyncEngine(client, writer, state, config.media_path, config.operation_mode)

    while True:
        started = time.monotonic()
        processed, errors = engine.run_sync()
        duration = time.monotonic() - started
        state.update_stats(processed, duration, errors)
        if config.operation_mode != "dry-run":
            state.save()
        logger.info("Sync result: processed=%d errors=%d duration=%.1fs", processed, errors, duration)
        if config.run_once:
            if errors:
                raise RuntimeError(f"sync completed with {errors} error(s)")
            return
        next_time = datetime.now() + timedelta(seconds=config.sync_interval)
        logger.info("Next sync at %s", next_time.isoformat(timespec="seconds"))
        time.sleep(config.sync_interval)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except Exception:
        traceback.print_exc()
        raise
