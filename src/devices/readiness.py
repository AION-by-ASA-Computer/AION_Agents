"""What a port needs before it can work, checked without using any device.

One list of checks feeds the agent's Devices tab, the Devices page and (as bare
"unavailable" kinds) the user API. Answers carry stable ids and codes only,
never keys, internal addresses or file paths. The vision model is exercised
only by :func:`test_vision`, never while merely reading the checks.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import struct
import time
import zlib
from typing import Any, Dict, Iterable, List, Optional, Set
from urllib.parse import urlsplit

import httpx
from sqlalchemy import or_, select

from src.data.engine import get_async_session_maker
from src.data.models import Device, DeviceSettings
from src.devices import ports as definitions
from src.devices import settings as device_settings
from src.devices import vision
from src.devices.errors import DeviceError

logger = logging.getLogger("aion.devices.readiness")

OK = "ok"
MISSING = "missing"
WARNING = "warning"
UNKNOWN = "unknown"

# Admin areas that own each fix; anything else belongs to ``devices``.
_ACTION_AREAS = {
    "download_stt_model": "settings",
    "configure_stt": "settings",
    "install_dependency": "settings",
    "configure_tts": "settings",
}
INSTALL_STT = "pip install -r requirements.txt"
_REACH_TTL_SEC = 60
# url -> (checked at, reachable); spares the server a request per page load.
_reachable: Dict[str, tuple] = {}
# Outcomes kept per model, so switching back does not ask for a new test.
_MAX_OUTCOMES = 16
# Outcome of the "can compare several pictures" test, next to the plain one.
_COMPARE = ":compare"


def _check(
    check_id: str,
    capability: str,
    status: str,
    *,
    detail: Optional[str] = None,
    action: Optional[str] = None,
    **extra: Any,
) -> Dict[str, Any]:
    out: Dict[str, Any] = {"id": check_id, "capability": capability, "status": status}
    if detail:
        out["detail"] = detail
    if action:
        out["action"] = {"kind": action, **extra}
    return out


async def _url_reachable(base: str) -> bool:
    cached = _reachable.get(base)
    if cached and time.monotonic() - cached[0] < _REACH_TTL_SEC:
        return cached[1]
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            ok = (await client.get(f"{base}/health")).status_code == 200
    except (httpx.HTTPError, ValueError):
        ok = False
    _reachable[base] = (time.monotonic(), ok)
    return ok


async def _general(tenant: str) -> List[Dict[str, Any]]:
    current = await device_settings.get_settings(tenant)
    out = []
    if device_settings.force_disabled():
        out.append(
            _check("feature_enabled", "all", MISSING, detail="disabled_by_server")
        )
    elif not current.enabled:
        out.append(_check("feature_enabled", "all", MISSING, action="enable_feature"))
    else:
        out.append(_check("feature_enabled", "all", OK))
    try:
        base = device_settings.public_api_base(current)
    except DeviceError:
        out.append(_check("public_url", "all", MISSING, action="set_public_url"))
        return out
    out.append(_check("public_url", "all", OK))
    if device_settings._is_local_host((urlsplit(base).hostname or "").lower()):
        # Works for a Node on this machine, not for a phone.
        out.append(
            _check(
                "public_url_reachable",
                "all",
                WARNING,
                detail="local_only",
                action="set_public_url",
            )
        )
    elif await _url_reachable(base):
        out.append(_check("public_url_reachable", "all", OK))
    else:
        out.append(
            _check(
                "public_url_reachable", "all", WARNING, detail="unreachable_from_server"
            )
        )
    return out


async def _phone_node(tenant: str) -> List[Dict[str, Any]]:
    """When phones go through a node: is it connected, and has any model been
    seen (on its own devices or on a phone it relays)."""
    from src.devices import relay
    from src.devices.gateway import gateway

    chosen = await relay.phone_node(tenant)
    if chosen is None:
        return []
    out = [
        _check("phone_node", "camera", OK)
        if gateway.is_online(chosen.id)
        else _check("phone_node", "camera", WARNING, detail="phone_node_offline")
    ]
    async with get_async_session_maker()() as session:
        nodes = select(Device.id).where(
            or_(Device.id == chosen.id, Device.via_node_id == chosen.id)
        )
        manifests = (
            await session.execute(
                select(Device.manifest_json).where(Device.parent_id.in_(nodes))
            )
        ).scalars()
        seen = any('"detects"' in (raw or "") for raw in manifests)
    out.append(
        _check("phone_node_model", "camera", OK)
        if seen
        else _check("phone_node_model", "camera", WARNING, detail="no_model_seen")
    )
    return out


# --- vision -------------------------------------------------------------------------


async def vision_provider(tenant: str, profile: Any = None) -> Optional[str]:
    """Provider ``device_look`` would use (the session's override aside)."""
    current = await device_settings.get_settings(tenant)
    if current.vision_provider_slug:
        return current.vision_provider_slug
    if profile is None:
        return None
    from src.runtime.profile_llm import defaults_of

    return defaults_of(profile).provider


async def _model_key(provider: Optional[str]) -> str:
    """Identity of the model behind ``provider``: changes with its settings."""
    api_base, model, _key, _timeout = await vision._endpoint(provider)
    return hashlib.sha256(f"{api_base}|{model}".encode()).hexdigest()[:32]


async def _outcomes(tenant: str) -> Dict[str, bool]:
    async with get_async_session_maker()() as session:
        row = await session.get(DeviceSettings, tenant)
        raw = row.vision_check if row else None
    try:
        data = json.loads(raw or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


async def _vision_check(tenant: str, profile: Any) -> Dict[str, Any]:
    try:
        key = await _model_key(await vision_provider(tenant, profile))
    except Exception:  # noqa: BLE001 - no model configured at all
        return _check("vision_model", "camera", MISSING, action="choose_vision_model")
    outcome = (await _outcomes(tenant)).get(key)
    if outcome is None:
        return _check(
            "vision_model", "camera", UNKNOWN, detail="not_tested", action="test_vision"
        )
    if outcome:
        return _check("vision_model", "camera", OK)
    return _check(
        "vision_model",
        "camera",
        MISSING,
        detail="cannot_read_pictures",
        action="choose_vision_model",
    )


async def _compare_check(tenant: str, profile: Any) -> Dict[str, Any]:
    """Watching needs a model that takes several pictures at once. Never
    ``missing``: photos work without it."""
    try:
        key = await _model_key(await vision_provider(tenant, profile))
    except Exception:  # noqa: BLE001 - reported by the check above
        return _check("vision_compare", "camera", UNKNOWN, detail="not_tested")
    outcome = (await _outcomes(tenant)).get(key + _COMPARE)
    if outcome:
        return _check("vision_compare", "camera", OK)
    return _check(
        "vision_compare",
        "camera",
        UNKNOWN if outcome is None else WARNING,
        detail="not_tested" if outcome is None else "cannot_compare_pictures",
        action="test_vision" if outcome is None else "choose_vision_model",
    )


async def _remember(tenant: str, results: Dict[str, bool]) -> None:
    async with get_async_session_maker()() as session:
        row = await session.get(DeviceSettings, tenant)
        if row is None:
            raise DeviceError("devices_not_configured", 409)
        outcomes = await _outcomes(tenant)
        for key, passed in results.items():
            outcomes.pop(key, None)
            outcomes[key] = passed
        row.vision_check = json.dumps(dict(list(outcomes.items())[-_MAX_OUTCOMES:]))
        await session.commit()


async def _compares(provider: Optional[str]) -> bool:
    """Show the model a red picture then a blue one and ask for both, in order."""
    answer, _ = await vision.describe_frames(
        [
            (0.0, _test_picture(), "image/png"),
            (1.0, _test_picture((16, 16, 216)), "image/png"),
        ],
        "Two test frames.",
        "Name the main colour of each frame, in order, with one word each.",
        provider,
        side=64,
    )
    text = answer.lower()
    first = [text.find(w) for w in ("red", "ross") if w in text]
    second = [text.find(w) for w in ("blue", "blu") if w in text]
    return bool(first and second) and min(first) < min(second)


async def can_compare(tenant: str, provider: Optional[str]) -> bool:
    """Whether ``provider`` can watch, testing it once if nobody did.

    Asked before anything is recorded. A model that cannot be reached raises and
    is not remembered as unable.
    """
    key = await _model_key(provider) + _COMPARE
    known = (await _outcomes(tenant)).get(key)
    if known is not None:
        return known
    passed = await _compares(provider)
    await _remember(tenant, {key: passed})
    return passed


def _test_picture(colour: tuple = (216, 16, 16)) -> bytes:
    """A 64x64 one-colour PNG, built by hand to need no imaging library."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    pixels = (b"\x00" + bytes(colour) * 64) * 64
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 64, 64, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(pixels))
        + chunk(b"IEND", b"")
    )


async def test_vision(tenant: str, profile: Any = None) -> bool:
    """Ask the model about a generated picture and remember the outcome.

    Needs the settings row, which exists once the feature was configured.
    """
    provider = await vision_provider(tenant, profile)
    try:
        key = await _model_key(provider)
        answer = await vision.describe(
            _test_picture(),
            "image/png",
            "What is the main colour of this picture? Answer with one word.",
            provider,
        )
        passed = "red" in answer.lower() or "ross" in answer.lower()
    except DeviceError:
        key, passed = await _model_key(provider), False
    results = {key: passed}
    if passed:
        try:
            results[key + _COMPARE] = await _compares(provider)
        except DeviceError:
            results[key + _COMPARE] = False
    await _remember(tenant, results)
    return passed


# --- speech to text -------------------------------------------------------------------


def _stt_checks() -> List[Dict[str, Any]]:
    from src.tools import audio_transcribe as stt

    state = stt.transcription_state()
    if state != "no_library" and stt.is_remote_stt_enabled():
        return [
            _check("stt_engine", "microphone", OK, detail="remote"),
            _check("stt_model", "microphone", OK, detail="remote"),
        ]
    if state == "no_library":
        return [
            _check(
                "stt_engine",
                "microphone",
                MISSING,
                action="install_dependency",
                command=INSTALL_STT,
            )
        ]
    out = [_check("stt_engine", "microphone", OK, detail="local")]
    name = stt.local_model_name()
    if state == "ready":
        out.append(_check("stt_model", "microphone", OK))
    elif name in stt.LOCAL_MODEL_CHOICES:
        out.append(
            _check(
                "stt_model",
                "microphone",
                MISSING,
                action="download_stt_model",
                model=name,
                size_bytes=stt.LOCAL_MODEL_SIZES.get(name),
            )
        )
    else:
        # A hand-set name or path: not downloadable here, and not to be echoed.
        out.append(_check("stt_model", "microphone", MISSING, action="configure_stt"))
    return out


# --- text to speech ---------------------------------------------------------------------


def _speech_check() -> Dict[str, Any]:
    """Which voice speakers use. Never MISSING: without a voice server, or when
    it fails, devices speak with their own voice."""
    from src.tools import speech_synthesis as tts

    settings = tts.load_settings()
    # ``remote``: the server makes the sound. A remote mode without an address
    # does not, and is a mistake to report.
    if not settings.remote and settings.mode != tts.MODE_REMOTE:
        return _check("speech", "speaker", OK, detail="device_voice")
    if not settings.remote or tts.last_error():
        return _check(
            "speech",
            "speaker",
            WARNING,
            detail="server_voice_failed" if settings.remote else "no_address",
            action="configure_tts",
        )
    return _check("speech", "speaker", OK, detail="server_voice")


async def _integrated_needed(tenant: str, profile: Any, kind: str) -> bool:
    """False when every port of this kind of the agent uses the device's own
    or a remote engine: then nothing is asked of Settings → Audio."""
    from src.devices import port_speech

    if profile is None:
        return True
    ports = [
        d
        for d in await definitions.list_definitions(tenant, profile_slug=profile.slug)
        if d.kind == kind
    ]
    return not ports or any(
        port_speech.of(d).mode == port_speech.INTEGRATED for d in ports
    )


# --- public -----------------------------------------------------------------------------


async def checks(
    tenant: str,
    *,
    kinds: Optional[Iterable[str]] = None,
    profile: Any = None,
    areas: Optional[Iterable[str]] = None,
) -> List[Dict[str, Any]]:
    """Every check the given port kinds need (all kinds when ``None``).

    ``areas``: the caller's admin areas, to tell whether they can apply a fix.
    """
    wanted = set(definitions.KINDS if kinds is None else kinds)
    out = await _general(tenant)
    if "camera" in wanted:
        out.append(await _vision_check(tenant, profile))
        out.append(await _compare_check(tenant, profile))
        out.extend(await _phone_node(tenant))
    if "microphone" in wanted:
        if await _integrated_needed(tenant, profile, "microphone"):
            out.extend(_stt_checks())
        else:
            out.append(_check("stt_engine", "microphone", OK, detail="chosen"))
    if "speaker" in wanted:
        if await _integrated_needed(tenant, profile, "speaker"):
            out.append(_speech_check())
        else:
            out.append(_check("speech", "speaker", OK, detail="chosen"))
    allowed = set(areas or ())
    for item in out:
        action = item.get("action")
        if action:
            area = _ACTION_AREAS.get(action["kind"], "devices")
            action["allowed"] = area in allowed
    return out


def missing_kinds(items: Iterable[Dict[str, Any]]) -> Set[str]:
    """Port kinds that cannot work because a requirement is missing."""
    out: Set[str] = set()
    for item in items:
        if item["status"] != MISSING:
            continue
        if item["capability"] == "all":
            return set(definitions.KINDS)
        out.add(item["capability"])
    return out


def reset_state() -> None:
    _reachable.clear()
