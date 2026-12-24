"""Release notes API used by the in-app modals: parsing, language fallback, available versions."""

import asyncio

import pytest

from src.api import release_notes as rn
from src.api.version_check import VersionCheckResponse

NOTES = """---
date: 2026-12-16
---

# AION Agents 2.0.0 · Shared projects

Work together.

## Highlights

- Projects

## Upgrading

- Assign permissions again.

## All changes

### Added

- everything
"""


def test_parse_keeps_modal_sections_and_drops_the_full_list():
    """Scenario: a release file is split into title, intro, highlights and upgrade notes."""
    n = rn.parse_notes(NOTES, "2.0.0", "en")
    assert (n.title, n.intro, n.highlights) == (
        "Shared projects",
        "Work together.",
        "- Projects",
    )
    assert n.upgrade == "- Assign permissions again."
    assert "everything" not in n.model_dump_json()
    assert n.url == "https://docs.aion-asa.com/changelog/en/agents/#v2.0.0"


def test_local_notes_falls_back_to_italian_and_refuses_paths(tmp_path, monkeypatch):
    """Scenario: no English file -> Italian; a non-semver version never touches the disk."""
    (tmp_path / "2.1.0.md").write_text("# AION Agents 2.1.0 · Novità\n\nCiao.\n")
    monkeypatch.setattr(rn, "_RELEASES_DIR", tmp_path)
    assert rn.local_notes("2.1.0", "en").intro == "Ciao."
    assert rn.local_notes("9.9.9", "it") is None
    assert rn.local_notes("../2.1.0", "it") is None


@pytest.mark.parametrize("update", [True, False])
def test_available_lists_the_hops_newest_first(monkeypatch, update):
    """Scenario: two pending releases are listed newest first; none when up to date."""

    async def check():
        return VersionCheckResponse(
            current="2.0.0", latest="2.2.0", update_available=update
        )

    async def plan():
        return {
            "hops": [{"version": "2.1.0"}, {"version": "2.2.0"}, {"version": "local"}]
        }

    async def fetch(ref, name):
        return None  # offline: the version is still listed, with its changelog link

    monkeypatch.setattr("src.api.version_check.version_check", check)
    monkeypatch.setattr("src.api.admin_update.fetch_update_plan", plan)
    monkeypatch.setattr(rn, "_fetch_remote", fetch)
    out = asyncio.run(rn.available_release_notes(lang="it", _auth=None))
    assert [r.version for r in out.releases] == (["2.2.0", "2.1.0"] if update else [])


def test_chat_modal_can_be_turned_off(monkeypatch):
    """AION_CHAT_WHATS_NEW=0 tells the chat not to show the modal; on by default."""
    monkeypatch.delenv("AION_CHAT_WHATS_NEW", raising=False)
    assert asyncio.run(rn.current_release_notes(lang="it", _auth=None)).show_in_chat
    monkeypatch.setenv("AION_CHAT_WHATS_NEW", "0")
    assert not asyncio.run(rn.current_release_notes(lang="it", _auth=None)).show_in_chat
