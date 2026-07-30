# Test results

Validated in the isolated worktree on 2026-07-30 UTC. No live photo library, Immich API, homelab repository, deployment, or running service was used.

## Automated tests

```text
$ .venv/bin/pytest -q
............................................................             [100%]
60 passed in 4.06s
```

Fixtures are generated/copied only into pytest temporary directories: a 1×1 JPEG and a one-second encoded MP4 with video+audio. Coverage includes transactional backup+manifest creation, successful cleanup and directory fsync, new write-mode asset seeding without ExifTool or media changes, retained normal writes for existing state-owned assets, cycle-level staged-state rollback, CIFS-safe direct restore for existing and missing destinations, transient restore retry, verified rollback failure retention, safe retry after an ExifTool rename-style transient error, write/readback failure retention, payload-mismatch rollback, fail-closed unavailable verification, ExifTool `ImageDataHash`, FFmpeg stream-hash preservation, exact dry-run/write field diffs, automatic MP4 metadata writes, QuickTime UTC readback, and an uncapped 1,001-asset cycle.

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
$ docker build -t immich-exif-hardened:cifs-fix-test .
# success
# image sha256:9d462d4d6e4d9105e5bcc05a92f6706b7dd5961e03d46d7be9cd936af7806e9a

$ docker run --rm --entrypoint sh immich-exif-hardened:cifs-fix-test \
    -c 'exiftool -ver && ffmpeg -version | head -1 && ffprobe -version | head -1 && python -m compileall -q /app/src'
13.25
ffmpeg version 7.1.5-0+deb13u1 ...
ffprobe version 7.1.5-0+deb13u1 ...
```

The image was built and inspected locally only; the service was not started, pushed, or deployed.
