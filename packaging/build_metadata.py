"""Collect the build metadata shared by the two PyInstaller specs."""

import sys
from pathlib import Path


def metadata_data(root: Path, work_dir: Path) -> tuple[str, str]:
    sys.path.insert(0, str(root / "src"))
    try:
        from relay_common import capture_build_metadata
    finally:
        sys.path.pop(0)
    return str(capture_build_metadata(root, work_dir)), "."
