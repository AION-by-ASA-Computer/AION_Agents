#!/usr/bin/env python3
"""Copy project files from the data volume to the host folder mounted over it.

The GHCR stack used to keep ``data/projects`` inside the ``aion_data`` volume,
which the host Podman running the session sandbox cannot see. The compose file
now bind-mounts ``./data/projects`` there and exposes the volume read-only at
``/mnt/aion_volume``; the backend entrypoint runs this script before anything
else. Nothing is deleted from the volume.
"""

from __future__ import annotations

import filecmp
import os
import shutil
import sys
from pathlib import Path


def move_projects(volume: Path, data: Path) -> int:
    """Copy ``volume/projects`` into ``data/projects`` once; return files copied.

    The volume copy is the one the application was using, so it wins over a
    different host file of the same name (left by an older installation); the
    host file is saved under ``data/_backups/projects_before_move`` first.
    Writes a marker in ``data`` only after a complete copy, so an interrupted
    run is repeated at the next start.
    """
    source, target = volume / "projects", data / "projects"
    marker = data / ".projects_moved_to_host"
    if marker.exists() or not source.is_dir() or not target.is_dir():
        return 0
    # Same directory: nothing is mounted over the volume, nothing to move.
    if os.path.samefile(source, target):
        return 0
    saved = data / "_backups" / "projects_before_move"
    copied = 0
    for root, dirs, files in os.walk(source):
        here = Path(root)
        dest = target / here.relative_to(source)
        dest.mkdir(parents=True, exist_ok=True)
        # Symlinks (sandbox virtualenvs) are recreated, never followed.
        links = [d for d in dirs if (here / d).is_symlink()]
        for name in files + links:
            src, dst = here / name, dest / name
            if dst.is_symlink() or dst.exists():
                if src.is_symlink() or not dst.is_file():
                    continue
                if filecmp.cmp(src, dst, shallow=False):
                    continue
                keep = saved / dst.relative_to(target)
                keep.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(dst, keep)
            shutil.copy2(src, dst, follow_symlinks=False)
            copied += 1
    marker.write_text(f"{copied}\n", encoding="utf-8")
    return copied


def main() -> int:
    """Run with the container paths; a failure makes the entrypoint stop."""
    data = Path(os.environ.get("AION_DATA_DIR") or "/app/data")
    copied = move_projects(Path("/mnt/aion_volume"), data)
    if copied:
        print(f"[aion-entrypoint] Copied {copied} project files to the host folder")
    return 0


if __name__ == "__main__":
    sys.exit(main())
