# Test results

Validated in the isolated worktree on 2026-07-29 UTC. No live photo library, Immich API, homelab repository, deployment, or running service was used.

## Automated tests

```text
$ .venv/bin/pytest -q
...................................................                      [100%]
51 passed in 3.26s
```

Fixtures are generated/copied only into pytest temporary directories: a 1×1 JPEG and a one-second encoded MP4 with video+audio. Coverage includes transactional backup+manifest creation, success cleanup and directory fsync, write/readback failure retention, payload-mismatch rollback, fail-closed unavailable verification, ExifTool `ImageDataHash`, FFmpeg stream-hash preservation, exact dry-run/write field diffs, automatic MP4 metadata writes, QuickTime UTC readback, and an uncapped 1,001-asset cycle.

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
$ docker build -t immich-exif-hardened:test .
# success
# image sha256:3960788f253c54edddb1cddffab77a729a286759f69f7e82ac041438f70b16a8

$ docker run --rm --entrypoint sh immich-exif-hardened:test \
    -c 'exiftool -ver && ffmpeg -version | head -1 && ffprobe -version | head -1 && python -m compileall -q /app/src'
13.25
ffmpeg version 7.1.5-0+deb13u1 ...
ffprobe version 7.1.5-0+deb13u1 ...
```

The image was built and inspected locally only; the service was not started, pushed, or deployed.
