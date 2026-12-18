# Test results

## QuickTime GPS and device capture dates — 2026-12-18 UTC

Change: video location is written to ISO 6709 `Keys:GPSCoordinates` (plus `UserData`/`ItemList:GPSCoordinates` when already present), preserving each atom's existing altitude, instead of `EXIF:GPS*`, which ExifTool cannot write into QuickTime containers (every video location edit previously failed verification and rolled back). Video date edits also update the device capture tags the file already carries (`Keys:CreationDate`, `UserData:DateTimeOriginal`) with Immich's wall clock and offset, because Immich and most readers prefer them over `QuickTime:CreateDate`. Verification additionally requires `Composite:GPSLatitude/GPSLongitude` to match, so any other location source that would win fails closed. Photo behavior is unchanged.

```text
$ pytest -q        # python:3.11-slim, ExifTool 13.25 + ffmpeg, IMMICH_EXIF_TEST_HEIC set
133 passed          # 119 before; new tests run against generated MP4 and MOV
$ ruff check src tests        # ruff 0.4.10
All checks passed!
```

Write-mode run on copies of four library videos (Apple MOV with and without GPS/altitude, Apple-keys MP4, Android-style UserData MP4) in the production writer image: location then a Tokyo-time date edit written, audio/video stream hashes unchanged, no retained transaction artifacts. Immich 3.4.3's own exiftool-vendored reader (production options) resolved the new coordinates and `2024-04-05T21:07:08+09:00` on all four. No production file was written.

## Immich v2/v3 API compatibility — 2026-12-18 UTC

Change: album membership is read with `POST /api/search/metadata` (`albumIds`, timeline+archive) and must equal each owned album's `assetCount`, because Immich v3 removed `assets` from album responses. Asset scans now send `visibility: timeline` (v3 changed the omitted default) and paginate with `nextPage` instead of treating per-page `total` as a page count.

```text
$ pytest -q        # python:3.11-slim + ExifTool + ffmpeg, IMMICH_EXIF_TEST_HEIC set
119 passed          # 95 before this change, same toolchain
$ ruff check src tests        # ruff 0.4.10
All checks passed!
```

Read-only live check against production Immich 2.7.5 (old code vs new code, same container image, config/state/media read-only): identical album map (12 albums, 1,093 assets, same hash), identical full asset scan (1,101 assets, same hash), identical cursor scan, and identical dry-run (0 planned writes, 0 errors, state copy unchanged).

## Hardened writer — 2026-07-30 UTC

Validated in the isolated worktree on 2026-07-30 UTC. No production photo library, Immich API, homelab repository, deployment, or running service was used.

## Automated tests

```text
$ IMMICH_EXIF_TEST_HEIC=tests/fixtures/photo.heic .venv/bin/pytest -q
........................................................................ [ 75%]
.......................                                                  [100%]
95 passed in 7.25s

$ .venv/bin/pytest -q
........................................................................ [ 75%]
.......................                                                  [100%]
95 passed in 6.96s
```

The test suite copies a real 1×1 JPEG fixture and a real 100×74 HEIC fixture into pytest temporary directories before every metadata write. It also generates a one-second MP4 with encoded video+audio. Coverage includes:

- deterministic trim/NFKC/casefold/whitespace-to-underscore album-root mapping and fail-closed reversible-name validation;
- canonical `XMP-digiKam:TagsList` read/write/readback for JPEG and HEIC;
- preservation of foreign flat tags, descendants, `IPTC:Keywords`, and `XMP-dc:Subject`;
- exact-root and descendant-only album additions producing no backup, ExifTool write, byte change, or media timestamp change;
- new-asset seed followed by matching album assignment committing state without a media transaction;
- missing-root addition, additions-only removal, rename-as-addition, and mixed album/non-album plans;
- `sync.write_albums` default and strict YAML/environment overrides;
- date, GPS, description, rating, image-payload, video stream-hash, and QuickTime UTC behavior;
- transaction backup+manifest creation, cleanup after success and hash-verified rollback, repeated cycles leaving the backup directory empty, and retained-pair blocking after unrecoverable rollback/cleanup failure;
- read-only baseline, cycle-level staged-state rollback, path/symlink checks, Immich album response validation, and uncapped 1,001-asset processing.

## Static/syntax gates

```text
$ .venv/bin/ruff check src tests
All checks passed!

$ .venv/bin/python -m compileall -q src tests
# success, no output

$ git diff --check
# success, no output
```

## Container build gate

```text
$ docker build -t immich-exif-hardened:tagslist-test .
# success
# image sha256:6b31b0f9a8a2927ce315f3359fdabbd4ea7aad23cc59dd210d0e54d00a9d33bd

$ docker run --rm --entrypoint sh immich-exif-hardened:tagslist-test \
    -c 'exiftool -ver && ffmpeg -version | head -1 && ffprobe -version | head -1 && python -m compileall -q /app/src'
13.25
ffmpeg version 7.1.5-0+deb13u1 ...
ffprobe version 7.1.5-0+deb13u1 ...
```

The image was built and inspected locally only; the service was not started, pushed, deployed, or pointed at production media.
