from __future__ import annotations

import base64
import os
import shutil
import subprocess
from pathlib import Path

import pytest

# Small copied test media. All tests copy these into pytest temp dirs;
# no test accepts or discovers a live-library path.
JPEG_1X1 = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAP//////////////////////////////////////////////////////////////////////////////////////2wBDAf//////////////////////////////////////////////////////////////////////////////////////wAARCAABAAEDASIAAhEBAxEB/8QAFQABAQAAAAAAAAAAAAAAAAAAAAf/xAAUEAEAAAAAAAAAAAAAAAAAAAAA/9oADAMBAAIQAxAAAAF//8QAFBABAAAAAAAAAAAAAAAAAAAAAP/aAAgBAQABBQJ//8QAFBEBAAAAAAAAAAAAAAAAAAAAAP/aAAgBAwEBPwF//8QAFBEBAAAAAAAAAAAAAAAAAAAAAP/aAAgBAgEBPwF//8QAFBABAAAAAAAAAAAAAAAAAAAAAP/aAAgBAQAGPwJ//8QAFBABAAAAAAAAAAAAAAAAAAAAAP/aAAgBAQABPyF//9oADAMBAAIAAwAAABD/xAAUEQEAAAAAAAAAAAAAAAAAAAAA/9oACAEDAQE/EH//xAAUEQEAAAAAAAAAAAAAAAAAAAAA/9oACAECAQE/EH//xAAUEAEAAAAAAAAAAAAAAAAAAAAA/9oACAEBAAE/EH//2Q=="
)


@pytest.fixture
def jpeg_file(tmp_path: Path) -> Path:
    path = tmp_path / "fixture.jpg"
    fixture = Path(__file__).parent / "fixtures" / "photo.jpg"
    path.write_bytes(fixture.read_bytes() if fixture.is_file() else JPEG_1X1)
    return path


@pytest.fixture
def staged_heic_copy(tmp_path: Path) -> Path:
    """Copy a test-only HEIC fixture; never discover or edit production media."""
    source_value = os.environ.get("IMMICH_EXIF_TEST_HEIC")
    source = (
        Path(source_value)
        if source_value
        else Path(__file__).parent / "fixtures" / "photo.heic"
    )
    if not source.is_file() or source.suffix.lower() not in {".heic", ".heif"}:
        pytest.fail("IMMICH_EXIF_TEST_HEIC must name an existing HEIC/HEIF file")
    path = tmp_path / f"fixture{source.suffix.lower()}"
    shutil.copy2(source, path)
    return path


@pytest.fixture
def mp4_file(tmp_path: Path) -> Path:
    """Generated encoded media fixture; never sourced from a live library."""
    path = tmp_path / "fixture.mp4"
    subprocess.run(
        [
            "ffmpeg", "-v", "error",
            "-f", "lavfi", "-i", "color=c=black:s=16x16:d=1",
            "-f", "lavfi", "-i", "anullsrc=r=8000:cl=mono",
            "-shortest", "-c:v", "libx264", "-c:a", "aac",
            "-movflags", "+faststart", str(path), "-y",
        ],
        check=True,
    )
    return path


@pytest.fixture(params=["mp4", "mov"])
def quicktime_file(request, tmp_path: Path) -> Path:
    """Generated MP4 and MOV fixtures (both QuickTime-family containers)."""
    path = tmp_path / f"fixture.{request.param}"
    subprocess.run(
        [
            "ffmpeg", "-v", "error",
            "-f", "lavfi", "-i", "color=c=black:s=16x16:d=1",
            "-f", "lavfi", "-i", "anullsrc=r=8000:cl=mono",
            "-shortest", "-c:v", "libx264", "-c:a", "aac", str(path), "-y",
        ],
        check=True,
    )
    return path
