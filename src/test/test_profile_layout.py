"""Agent profile folder layout (``src/runtime/profile_layout.py``).

Covers the flat ``<slug>.yaml`` -> ``<slug>/<slug>.yaml`` migration kept after
the old agent documents module was removed (plan §22).
"""

from __future__ import annotations

from pathlib import Path


def _write_profile(folder: Path, slug: str, name: str = "SRE") -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{slug}.yaml").write_text(f"name: {name}\n", encoding="utf-8")


def test_flat_profiles_move_into_agent_folders(tmp_path):
    """A flat YAML moves to ``<slug>/<slug>.yaml``; an identical duplicate is
    dropped, a differing one is kept (the folder copy wins when reading)."""
    from src.runtime import profile_layout as pl

    (tmp_path / "a.yaml").write_text("name: A\n", encoding="utf-8")
    _write_profile(tmp_path / "b", "b")
    (tmp_path / "b.yaml").write_text("name: other\n", encoding="utf-8")
    pl.migrate_flat_profiles(tmp_path)

    assert (tmp_path / "a" / "a.yaml").read_text(encoding="utf-8") == "name: A\n"
    assert not (tmp_path / "a.yaml").exists()
    assert (tmp_path / "b.yaml").exists()  # differs: left for the admin
    found = dict(pl.iter_profile_files(tmp_path))
    assert found["a"] == tmp_path / "a" / "a.yaml"
    assert found["b"] == tmp_path / "b" / "b.yaml"
