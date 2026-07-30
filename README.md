# Immich EXIF Writer — hardened fork

This is a safety-focused fork of **[jmathai/immich-exif](https://github.com/jmathai/immich-exif)**, cloned from upstream commit `2c82bd2`. It preserves the original project's one-way Immich → file metadata purpose and attribution while changing the operating model to fail closed.

> **Not an official Immich project. Metadata writes are inherently risky. Test against copies and keep independent library backups.**

## Safety model

- **Dry-run is the default.** Missing `sync.mode` cannot silently enable writes.
- **An explicit, read-only baseline is mandatory before writes.** Baseline records Immich's current values as this program's ownership ledger. It does not invoke an ExifTool write and works with the library mounted `:ro`.
- **Canonical portable album tags.** Album additions write only missing top-level roots to `XMP-digiKam:TagsList`, the same field consumed by digiKam, Immich, and `photo-helper`'s `sync_tags_to_albums.py`. Existing flat and hierarchical values are preserved; `IPTC:Keywords` and `XMP-dc:Subject` are never used for album ownership.
- **Dates preserve intent and Immich 2.7 semantics.** A missing `dateTimeOriginal` key means “preserve”; explicit null/empty means “clear.” Immich 2.7 normalizes `exifInfo.dateTimeOriginal` to the capture instant in UTC, while `asset.localDateTime` carries the photographer's desired wall clock (its trailing `Z` is database/API transport, not UTC EXIF intent). Photo `DateTimeOriginal`/`CreateDate` therefore use `localDateTime`; QuickTime dates use the normalized source instant in UTC. Fractional seconds come from the corresponding representation and may have any length.
- **Offsets are written only when trustworthy.** `exifInfo.timeZone` wins and supports Immich fixed zones such as `UTC-7`/`UTC+5:30` and IANA zones such as `America/Los_Angeles`. Otherwise, a non-zero fixed offset may be derived from the source instant versus local wall clock. Equal values without timezone evidence do not cause the writer to assert `+00:00`.
- **Immich 2.7 album shape is handled explicitly.** `GET /api/albums` is a summary list: it can report eight albums while every embedded `assets` array is intentionally empty. The client counts that list, then calls `GET /api/albums/{id}?withoutAssets=false` for membership and verifies each detail ID, name, `assets`, and `assetCount` before using it.
- **Album API fail-closed checks remain active.** If a prior successful state saw one or more albums and the current list contains zero, the entire cycle aborts before metadata processing. Missing detail assets, count mismatches, or identity/name changes also abort the cycle rather than being interpreted as removals.
- **ExifTool is checked.** Reads require valid one-record JSON. Writes require exit code zero and confirmation that exactly one file was updated.
- **Transactional recoverability.** Every real write first copies the entire file to `backup_dir`, verifies the copy against the stable source, fsyncs it, and creates an fsynced JSON manifest with source path, full-file SHA-256, timestamp, and restore command. ExifTool is not invoked until both artifacts exist. Successful writes and failed writes that are fully restored and hash-verified delete both transaction artifacts immediately. Only rollback or cleanup failure retains recovery artifacts.
- **Retained transactions block all writes.** Write mode checks `backup_dir` at startup and before every transaction. Any `*.bak` or `*.bak.json`, including in a nested directory, fails closed until operator recovery; empty subdirectories are harmless. This prevents an unrecoverable rollback from restart-looping and accumulating more backups.
- **CIFS-safe writes and rollback.** ExifTool uses its documented `-overwrite_original_in_place` copy-over mode instead of replacing the original by rename. Automatic rollback likewise never renames into the media directory: it retries transient SMB failures with bounded backoff, directly truncates/copies the verified backup into an existing or recreated destination, fsyncs it, copies file stat where the mount permits, and requires a full SHA-256 match. A rollback or cleanup failure keeps the backup and manifest. A recognized transient ExifTool filesystem failure is retried once only after that same verified restore succeeds.
- **Metadata and media-payload verification.** All intended tags are re-read and compared before state advances. Photo essence is compared with ExifTool's format-aware `ImageDataHash`; MP4/MOV/M4V/3GP encoded video and audio streams are compared with FFmpeg `streamhash` SHA-256 plus ffprobe stream structure. Whole-file hashes are deliberately not used for post-write payload comparison because legitimate metadata changes alter the container file. If a supported extension cannot produce its required payload digest, the transaction fails closed before writing.
- **Exact diff logs.** Dry-run and write modes log one `metadata_diff` record per concrete intended tag with `file`, `field`, `current`, and `intended` values.
- **Unsupported formats fail explicitly.** The write allow-list is intentionally conservative. MKV, WebM, AVI, GIF, and unknown extensions are skipped as errors rather than optimistically attempted. Symlinks and non-regular files are rejected.
- **Path containment.** Resolved asset paths must remain under `media_path`.
- **State/cursors fail closed.** Corrupt state is fatal. Dry-runs never advance committed state. Ownership changes are staged for the whole cycle, so a cycle with any asset error discards new seeds/updates and does not advance its timestamp or album-health count.
- **New assets are adopted without a rewrite.** An asset absent from the ownership ledger is treated as a canonical pre-import metadata seed: write mode records its current mapped Immich metadata only after the complete cycle succeeds, without invoking ExifTool or touching the media file. Dry-run logs the pending seed but neither writes media nor advances state. If a later album assignment already has the exact root or any `root/...` descendant in `TagsList`, only the state snapshot advances—there is no backup, ExifTool write, or media timestamp change.

## Modes and staged migration

Copy `config/config.yaml.example` to `config/config.yaml`, then use this sequence:

### 1. Read-only baseline

```yaml
sync:
  mode: baseline
  run_once: true
```

Mount the media library read-only:

```yaml
- /path/to/external/library:/photos:ro
```

Run once. This initializes state and ownership **without changing files**. Review logs and the generated state file. Do not reuse an old upstream state blindly: it lacks hardened baseline/ownership semantics. Preserve it separately, then start the hardened baseline with a fresh state path.

### 2. Preview

```yaml
sync:
  mode: dry-run
  run_once: true
```

Keep `/photos:ro`. Review every proposed field and any unsupported/path/API errors. Dry-run intentionally does not advance state, so it is repeatable.

### 3. Explicit writes

Only after a clean baseline and reviewed preview:

```yaml
paths:
  backup_dir: /app/backups
sync:
  mode: write
  write_albums: false  # albums are managed manually; optional override
  run_once: true   # recommended for the first real batch
```

Change only the media mount to `:rw`. Keep the backup volume persistent and preferably on storage outside the media library. The service refuses `write` when the state does not record a completed baseline or when no `backup_dir` is configured.

After validating a small first run, `run_once` may be set to `false` for interval operation. Successful writes leave no transaction backup behind; these backups are a failure-recovery mechanism, not a retention policy or replacement for independent library backups.

## Configuration changes from upstream

- New `sync.mode`: `dry-run` (default), `baseline`, or `write`.
- New `sync.run_once` boolean.
- New `sync.write_albums` boolean, default `false`, with `WRITE_ALBUMS=true|false` environment override.
- New `paths.state_file` (default `/app/state/sync_state.json`).
- New mandatory `paths.backup_dir` for writes.
- There is deliberately **no maximum-assets cap**: every asset returned by complete Immich pagination, plus state-owned assets needing album-removal checks, is processed. Safety comes from dry-run/baseline staging and per-file transactions rather than silently truncating a cycle.
- Environment overrides: `OPERATION_MODE`, `WRITE_ALBUMS`, `BACKUP_DIR`, and `STATE_FILE`, in addition to the upstream URL/key/media/interval/log overrides.
- The sample Compose file mounts media read-only and sets `OPERATION_MODE=dry-run`. Enabling writes requires both an explicit config/environment change and an explicit mount change.

## Metadata ownership details

State records the prior Immich snapshot used to detect field changes. Album metadata follows an additions-only policy:

- Each newly assigned Immich album is normalized with trim, Unicode NFKC, casefold, and whitespace-to-underscore conversion.
- Only ASCII `snake_case` roots that round-trip case-insensitively through `photo-helper`'s `root_to_album_name` behavior are accepted. Punctuation, hierarchy separators, repeated whitespace, non-ASCII names, and ambiguous display names fail closed before backup creation.
- A missing root is appended to `XMP-digiKam:TagsList`; no other `TagsList` value is replaced or removed.
- If the exact root or any descendant `root/...` already exists, the file already implies that album and no media write occurs.
- Removing an asset from an Immich album only advances the state snapshot and logs that tag-derived membership may re-add it. Exact roots and descendants remain. A rename is therefore removal plus addition: add the new root and preserve the old tag hierarchy.
- `IPTC:Keywords` and `XMP-dc:Subject` are outside album ownership and remain untouched.

`sync.write_albums` defaults to `false`: album changes advance internal state but never modify files. Setting it to `true` opts into additions-only album-tag writeback. Non-album writeback is unaffected.

Description, favorite/rating, GPS, and capture-date fields remain field-owned after baseline or a new-asset seed. A mixed transaction writes only changed non-album fields plus any genuinely missing added album roots. Each complete original-file backup is the recovery boundary during a transaction and is retained only when rollback or cleanup fails.

## Restoring a failed transaction

Each backup is named roughly:

```text
IMG_0001.jpg.20260729T182900.000000Z.<uuid>.bak
IMG_0001.jpg.20260729T182900.000000Z.<uuid>.bak.json
```

Inspect the manifest, verify `source_sha256`/`backup_sha256` and `backup_verified`, stop the writer, and use its quoted `restore` command (or copy with metadata preservation). Automatic rollback already occurs when ExifTool, metadata readback, or payload verification fails. Nothing is expected after a successful write or hash-verified rollback. Only unrecoverable rollback or cleanup failure retains a pair, and that pair blocks startup and future writes until the operator completes recovery and removes both artifacts.

## Development and tests

Tests only use bundled/generated tiny fixtures copied into pytest temporary directories. They never discover, mount, or accept a live Immich library.

```bash
python -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
pytest -q
```

Integration tests require `exiftool`, `ffmpeg`, and `ffprobe` (all are installed in the image). Coverage includes the exact Immich 2.7.5 UTC/local seven-hour regression payload, variable fractional seconds, fixed/IANA timezone resolution, separate photo/QuickTime UTC semantics, absent-vs-clear dates, the 2.7 album summary/detail shape, album detail consistency and zero-album aborts, safe reversible album-root mapping, additions-only `XMP-digiKam:TagsList` updates, exact/descendant no-write paths, mixed-field writes, foreign/hierarchical tag preservation, copied JPEG and HEIC fixtures, exact dry-run diffs, read-only baseline, transactional new-asset seeding, unsupported/symlink handling, cleanup after success and verified rollback, retained artifacts and write blocking after rollback/cleanup failure, CIFS-safe direct rollback for existing/missing destinations, transient retries, payload-mismatch rollback, real generated MP4 stream preservation, and an uncapped 1,001-asset cycle. `IMMICH_EXIF_TEST_HEIC` may override the bundled test fixture; pytest always copies the source into a temporary directory before writing.

## Scope and non-goals

This fork writes neither the Immich database nor sidecar configuration. It has not been deployed by this worktree. No live library, Immich instance, container, homelab repository, or production configuration is modified by the included tests or development workflow.

## Upstream attribution

Original project and design: © `jmathai/immich-exif` contributors. This repository retains the upstream Git history and remote. Hardened changes are derivative work built on that source. Refer to the upstream repository for its project history and contribution context.
