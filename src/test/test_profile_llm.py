"""Per-profile LLM defaults ("Modelli LLM": base model + reasoning level).

Covers:
- the YAML ``llm`` block parsed by ``ProfileSchema`` / ``AgentProfile`` and
  listed by ``profile_manager.list_profiles`` (what chat-ui reads);
- precedence of the provider (request > profile > system default, with the
  chat-ui ``__default__`` sentinel forcing the system default);
- precedence of the reasoning level for API turns and for the WhatsApp /
  Telegram channels (channel level > profile > system default);
- private profiles: the two DB columns are stored, partially updated, copied
  on duplicate, validated (unknown provider / level) and exposed in
  ``GET /profiles``.

See src/runtime/profile_llm.py.
"""

from __future__ import annotations

import pytest

from src.agent_profile import AgentProfile, profile_manager
from src.runtime.profile_llm import (
    DEFAULT_PROVIDER_SENTINEL,
    parse_yaml_llm_block,
    resolve_provider_for_profile,
    resolve_reasoning_for_profile,
    yaml_llm_block,
)
from src.runtime.profile_schema import ProfileSchema


def _profile(provider=None, reasoning=None, slug="llm_test_profile"):
    return AgentProfile(
        name="LLM test",
        description="",
        instructions="",
        skills=[],
        slug=slug,
        llm_provider=provider,
        reasoning_level=reasoning,
    )


# --- YAML parsing ------------------------------------------------------------------


def test_yaml_llm_block_is_parsed_and_bad_values_dropped():
    """``llm: {provider, reasoning}`` reaches the schema; invalid values become None."""
    schema = ProfileSchema.from_yaml_dict(
        {"name": "X", "llm": {"provider": " gpt5 ", "reasoning": "MAX"}}, "x"
    )
    assert (schema.llm_provider, schema.reasoning_level) == ("gpt5", "max")

    bad = parse_yaml_llm_block({"provider": "", "reasoning": "turbo"})
    assert (bad.provider, bad.reasoning) == (None, None)
    assert parse_yaml_llm_block("not a dict").provider is None
    # The sentinel is never stored as a profile provider.
    assert (
        parse_yaml_llm_block({"provider": DEFAULT_PROVIDER_SENTINEL}).provider is None
    )


def test_yaml_llm_block_builder_omits_empty():
    """An empty block is ``None`` so the save removes the key from the YAML."""
    assert yaml_llm_block(None, None) is None
    assert yaml_llm_block("p", None) == {"provider": "p"}
    assert yaml_llm_block(None, "off") == {"reasoning": "off"}


# --- provider precedence --------------------------------------------------------------


def test_provider_precedence():
    """Request > profile default > system default; sentinel = system default."""
    prof = _profile(provider="profile_model")
    assert resolve_provider_for_profile("chosen", prof) == "chosen"
    assert resolve_provider_for_profile(None, prof) == "profile_model"
    assert resolve_provider_for_profile("", prof) == "profile_model"
    assert resolve_provider_for_profile(DEFAULT_PROVIDER_SENTINEL, prof) is None
    assert resolve_provider_for_profile(None, _profile()) is None
    assert resolve_provider_for_profile(None, None) is None


# --- reasoning precedence -------------------------------------------------------------


@pytest.fixture
def _registered_profile():
    """Register a private-overlay profile so lookups by slug find it."""
    slugs = []

    def _add(provider=None, reasoning=None, slug="llm_test_profile"):
        profile_manager.put_private_profile(
            _profile(provider, reasoning, slug), "owner"
        )
        slugs.append(slug)
        return slug

    yield _add
    for s in slugs:
        profile_manager.drop_private_profile(s)


def test_reasoning_request_wins_else_profile_else_default(
    _registered_profile, monkeypatch
):
    """API turn: an explicit request level wins; with nothing sent the
    profile's level applies; without one the system default (medium)."""
    monkeypatch.delenv("AION_DEFAULT_REASONING_EFFORT", raising=False)
    monkeypatch.delenv("AION_THINKING_ENABLED", raising=False)
    slug = _registered_profile(reasoning="off")
    assert resolve_reasoning_for_profile(None, None, slug) == "off"
    assert resolve_reasoning_for_profile("max", True, slug) == "max"
    assert resolve_reasoning_for_profile(None, True, slug) == "medium"
    plain = _registered_profile(slug="llm_plain_profile")
    assert resolve_reasoning_for_profile(None, None, plain) == "medium"
    assert resolve_reasoning_for_profile(None, None, "missing_profile") == "medium"


def test_channel_level_wins_over_profile(_registered_profile, monkeypatch):
    """WhatsApp/Telegram: the channel's own level wins (product decision);
    the profile's level is used only when the channel has none."""
    from src.channels.session_turn import resolve_channel_thinking

    monkeypatch.delenv("AION_DEFAULT_REASONING_EFFORT", raising=False)
    monkeypatch.delenv("AION_THINKING_ENABLED", raising=False)
    slug = _registered_profile(reasoning="max")
    assert resolve_channel_thinking("min", slug) == "min"
    assert resolve_channel_thinking("off", slug) == "off"
    assert resolve_channel_thinking(None, slug) == "max"
    assert resolve_channel_thinking(None, None) == "medium"


def test_list_profiles_exposes_llm_defaults(_registered_profile):
    """Global profiles carry the fields chat-ui applies on selection."""
    profile_manager.load_all_if_stale(force=True)
    rows = profile_manager.list_profiles()
    assert rows and all("llm_provider" in r and "reasoning_level" in r for r in rows)


# --- private profiles (DB) ------------------------------------------------------------


@pytest.mark.anyio
async def test_private_profile_llm_defaults_roundtrip(monkeypatch, tmp_path):
    """Create stores the defaults; an update without the fields keeps them;
    null clears them; duplicate copies them; bad values are refused (422)."""
    from fastapi import HTTPException

    from src.api.main import get_allowed_profiles_for_user
    from src.api.v1 import me_profiles as api
    from src.data.models import LlmProvider
    from test_access_groups import ANNA
    from test_access_private_profiles import _chat
    from test_access_private_profiles import _setup as _pp_setup

    sm = await _pp_setup(monkeypatch, tmp_path)
    async with sm() as session:
        session.add(
            LlmProvider(
                id="prov-1",
                slug="fast_model",
                display_name="Fast",
                provider="openai",
                model_name="fast-1",
            )
        )
        await session.commit()
    anna = _chat(ANNA, "anna")

    created = await api.create_my_profile(
        api.ProfileBody(
            name="Veloce", llm_provider="fast_model", reasoning_level="min"
        ),
        auth=anna,
    )
    slug = created["slug"]
    assert (created["llm_provider"], created["reasoning_level"]) == (
        "fast_model",
        "min",
    )
    runtime = profile_manager.get_profile(slug)
    assert (runtime.llm_provider, runtime.reasoning_level) == ("fast_model", "min")
    listed = {p["slug"]: p for p in await get_allowed_profiles_for_user(ANNA)}
    assert listed[slug]["llm_provider"] == "fast_model"

    # A client that does not send the LLM fields keeps them.
    kept = await api.update_my_profile(
        slug, api.ProfileBody(name="Veloce 2"), auth=anna
    )
    assert (kept["llm_provider"], kept["reasoning_level"]) == ("fast_model", "min")
    # Explicit null clears (= system default).
    cleared = await api.update_my_profile(
        slug, api.ProfileBody(name="Veloce 2", llm_provider=None), auth=anna
    )
    assert cleared["llm_provider"] is None and cleared["reasoning_level"] == "min"

    copy = await api.duplicate_profile(slug, api.DuplicateBody(name="Copia"), auth=anna)
    assert copy["reasoning_level"] == "min"

    for bad in (
        api.ProfileBody(name="X", llm_provider="nope"),
        api.ProfileBody(name="X", reasoning_level="turbo"),
    ):
        with pytest.raises(HTTPException) as exc:
            await api.create_my_profile(bad, auth=anna)
        assert exc.value.status_code == 422
