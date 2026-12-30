"""First start after projects moved from the data volume to a host folder."""

import importlib.util
from pathlib import Path

_SPEC = importlib.util.spec_from_file_location(
    "move_projects_to_host",
    Path(__file__).resolve().parents[2] / "scripts" / "move_projects_to_host.py",
)
mod = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(mod)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_copies_volume_files_and_keeps_older_host_ones(tmp_path):
    """Volume wins on conflicts, the host file is saved, host-only files stay."""
    volume, data = tmp_path / "volume", tmp_path / "data"
    _write(volume / "projects/p/sessions/a.txt", "new")
    _write(volume / "projects/p/same.txt", "same")
    _write(data / "projects/p/sessions/a.txt", "old")
    _write(data / "projects/p/context/only_host.txt", "legacy")
    _write(data / "projects/p/same.txt", "same")

    assert mod.move_projects(volume, data) == 1
    assert (data / "projects/p/sessions/a.txt").read_text() == "new"
    assert (data / "projects/p/context/only_host.txt").read_text() == "legacy"
    saved = data / "_backups/projects_before_move/p/sessions/a.txt"
    assert saved.read_text() == "old"
    assert (volume / "projects/p/sessions/a.txt").exists()

    # Second start: the marker stops the volume from overwriting newer work.
    _write(data / "projects/p/sessions/a.txt", "newer")
    assert mod.move_projects(volume, data) == 0
    assert (data / "projects/p/sessions/a.txt").read_text() == "newer"


def test_nothing_to_do_without_a_mount_over_the_volume(tmp_path):
    """Source installs and the old compose file see one and the same folder."""
    _write(tmp_path / "data/projects/p/a.txt", "x")
    assert mod.move_projects(tmp_path / "data", tmp_path / "data") == 0
    assert not (tmp_path / "data/.projects_moved_to_host").exists()
