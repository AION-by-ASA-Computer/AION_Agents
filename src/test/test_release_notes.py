"""Release notes tooling (scripts/release_notes.py): fragments, assembly and the PR gate."""

import importlib.util
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "release_notes",
    Path(__file__).resolve().parents[2] / "scripts" / "release_notes.py",
)
notes = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(notes)

FRAGMENT = """type: added
highlight: true
it: Nuovi dispositivi.
en: New devices.
---
type: fixed
it: Scarico file corretto.
en: File download fixed.
"""


def _releases(tmp_path: Path, **fragments: str) -> Path:
    (tmp_path / "next").mkdir()
    for name, text in fragments.items():
        (tmp_path / "next" / f"{name}.md").write_text(text, encoding="utf-8")
    return tmp_path


def test_assemble_writes_both_languages_and_consumes_fragments(tmp_path):
    """Scenario: a release with one highlighted addition and one fix."""
    releases = _releases(tmp_path, devices=FRAGMENT)
    assert notes.assemble("2.1.0", "2026-12-23", releases)
    italian = (releases / "2.1.0.md").read_text(encoding="utf-8")
    english = (releases / "2.1.0.en.md").read_text(encoding="utf-8")
    assert italian.startswith("---\ndate: 2026-12-23\n---\n\n# AION Agents 2.1.0\n")
    highlights = italian.split("## Tutte le modifiche")[0]
    assert "Nuovi dispositivi." in highlights and "Scarico" not in highlights
    assert "## All changes" in english and "### Fixed" in english
    assert not list((releases / "next").glob("*.md"))


def test_nothing_to_assemble(tmp_path):
    """Scenario: a release with only internal changes produces no file."""
    assert not notes.assemble("2.1.1", "2026-12-23", _releases(tmp_path))


def test_fragment_requires_both_languages():
    """Scenario: a fragment without the English line is rejected."""
    with pytest.raises(ValueError, match="both"):
        notes.parse_fragment("type: fixed\nit: Solo italiano.\n", "x.md")


@pytest.mark.parametrize(
    ("title", "changed", "labels", "passes"),
    [
        ("feat: devices", ["src/x.py"], [], False),
        ("feat: devices", ["releases/next/devices.md"], [], True),
        ("fix(api): download", ["src/x.py"], ["skip-changelog"], True),
        ("chore: deps", ["src/x.py"], [], True),
        ("refactor!: drop endpoint", ["src/x.py"], [], False),
    ],
)
def test_pull_request_gate(tmp_path, title, changed, labels, passes):
    """Scenario: which pull requests must bring a release note."""
    assert (notes.check(title, changed, labels, _releases(tmp_path)) == "") is passes
