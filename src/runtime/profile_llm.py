"""Per-profile LLM defaults: base model (LLM provider) and reasoning level.

A profile may name the LLM provider (``llm_providers.slug``) and the reasoning
level (``off|min|medium|max``) its chats start with:

* global profiles: ``llm: {provider: <slug>, reasoning: <level>}`` in the YAML
  (admin-ui → Profili → "Modelli LLM");
* private profiles: columns ``user_profiles.llm_provider`` /
  ``user_profiles.reasoning_level`` (chat-ui → I miei profili).

chat-ui applies them when the profile is selected and the user may still
change them in the composer. Every other entry point (REST API without the
fields, automations, A2A, Telegram, WhatsApp) uses them as a **fallback**: the
value of the request wins when present; only when nothing is specified the
profile default applies, and without a profile default the system default
(default DB provider / ``.env`` model, thinking on at ``medium``).

WhatsApp and Telegram keep their own channel ``default_thinking_level`` first
(``src/channels/session_turn.resolve_channel_thinking``).

Used by ``src/main.get_agent`` (provider), ``src/api/v1/chat.py`` and
``AgentPipeline.run_stream`` (reasoning), the channels and the profile APIs
(validation / serialisation).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Optional

from src.runtime.reasoning_effort import TURN_REASONING_LEVELS

# Sent by chat-ui as ``llm_provider_name`` when the user explicitly picks the
# "Predefinito" model: it means "system default", so the profile's provider
# must NOT be applied as fallback. A plain missing value could not tell
# "nothing chosen" (→ profile default) from "default chosen" apart.
# Double underscores keep it out of the admin slug space.
DEFAULT_PROVIDER_SENTINEL = "__default__"

# Allowed per-profile reasoning levels (same scale as the channel configs).
PROFILE_REASONING_LEVELS = TURN_REASONING_LEVELS

# Upper bound mirrors ``llm_providers.slug`` (VARCHAR 128).
_MAX_PROVIDER_LEN = 128


@dataclass(frozen=True)
class ProfileLlmDefaults:
    """LLM defaults of one profile; ``None`` = not set (system default)."""

    provider: Optional[str] = None
    reasoning: Optional[str] = None


def normalize_provider_slug(raw: Any) -> Optional[str]:
    """Clean a provider slug from YAML/API input; empty or invalid → ``None``.

    The sentinel is never stored on a profile (a profile without provider
    already means "system default").
    """
    if raw is None:
        return None
    text = str(raw).strip()
    if not text or text == DEFAULT_PROVIDER_SENTINEL or len(text) > _MAX_PROVIDER_LEN:
        return None
    return text


def normalize_reasoning_level(raw: Any) -> Optional[str]:
    """Clean a reasoning level; unknown or empty → ``None`` (system default)."""
    if raw is None:
        return None
    text = str(raw).strip().lower()
    return text if text in PROFILE_REASONING_LEVELS else None


def parse_yaml_llm_block(raw: Any) -> ProfileLlmDefaults:
    """Read the ``llm`` block of a profile YAML (tolerant: bad values are dropped)."""
    if not isinstance(raw, Mapping):
        return ProfileLlmDefaults()
    return ProfileLlmDefaults(
        provider=normalize_provider_slug(raw.get("provider")),
        reasoning=normalize_reasoning_level(raw.get("reasoning")),
    )


def yaml_llm_block(provider: Optional[str], reasoning: Optional[str]) -> Optional[dict]:
    """Build the YAML ``llm`` block, or ``None`` when both values are unset
    (the caller then removes the key so untouched profiles stay clean)."""
    out: dict = {}
    if provider:
        out["provider"] = provider
    if reasoning:
        out["reasoning"] = reasoning
    return out or None


def defaults_of(profile: Any) -> ProfileLlmDefaults:
    """LLM defaults carried by an ``AgentProfile`` (global or private)."""
    if profile is None:
        return ProfileLlmDefaults()
    return ProfileLlmDefaults(
        provider=normalize_provider_slug(getattr(profile, "llm_provider", None)),
        reasoning=normalize_reasoning_level(getattr(profile, "reasoning_level", None)),
    )


def profile_llm_defaults(profile_name: Optional[str]) -> ProfileLlmDefaults:
    """LLM defaults of a profile looked up by slug (unknown profile → unset).

    Lookup only: access checks stay in ``get_agent``; callers pass the profile
    of the turn, already resolved or about to be.
    """
    if not profile_name:
        return ProfileLlmDefaults()
    try:
        from src.agent_profile import profile_manager

        return defaults_of(profile_manager.get_profile(profile_name))
    except Exception:  # pragma: no cover - defensive: never break a turn
        return ProfileLlmDefaults()


def resolve_provider_for_profile(
    requested: Optional[str], profile: Any
) -> Optional[str]:
    """Provider slug of the turn: request > profile default > system default.

    * sentinel ``__default__`` → ``None`` (system default, profile ignored);
    * explicit slug → that slug;
    * nothing → the profile's provider, else ``None``.
    """
    req = (requested or "").strip()
    if req == DEFAULT_PROVIDER_SENTINEL:
        return None
    if req:
        return req
    return defaults_of(profile).provider


def resolve_reasoning_for_profile(
    request_effort: Optional[str],
    thinking_enabled: Optional[bool],
    profile_name: Optional[str],
) -> str:
    """Turn reasoning level: request > profile default > system default.

    When the client sends neither ``reasoning_effort`` nor ``thinking_enabled``
    the profile's level applies; otherwise the request is resolved exactly as
    before (``resolve_turn_reasoning``).
    """
    from src.runtime.reasoning_effort import resolve_turn_reasoning

    if request_effort is None and thinking_enabled is None:
        level = profile_llm_defaults(profile_name).reasoning
        if level is not None:
            return level
    return resolve_turn_reasoning(request_effort, thinking_enabled)
