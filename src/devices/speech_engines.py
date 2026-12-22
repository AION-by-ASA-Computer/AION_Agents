"""Which speech engine a microphone or a speaker uses.

The one place that answers it, for ``device_listen``, talk, the port tests and
readiness. A device uses the AION default (Settings → Audio), an engine of the
catalogue, or its own recognition / voice. The catalogue rows are written by
administrators only (``src/api/admin_speech.py``); people only pick among the
ones made available to them, and never see addresses or keys.

A transcription that fails is an error: the recording goes only where the
choice says. See ``docs/devices/speech-engines.md``.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func, select, update

from src.data.engine import get_async_session_maker
from src.data.models import Device, SpeechEngine
from src.devices import registry
from src.devices import settings as device_settings
from src.devices.errors import DeviceError
from src.runtime.credential_store import decrypt_value, encrypt_value

STT = "stt"
TTS = "tts"
KINDS = (STT, TTS)
_KIND_OF_CLASS = {"microphone": STT, "speaker": TTS}
# What a device must be able to do to use its own engine.
_OWN = {STT: "mic.transcribe", TTS: "speaker.say"}

DEFAULT = "default"
DEVICE = "device"
CATALOGUE = "engine"
# The device's own recognition is chosen but it no longer has one: an error,
# never a recording sent to the server instead.
UNSUPPORTED = "unsupported"
UNSUPPORTED_CODE = "speech_engine_unsupported"
UNAVAILABLE = "speech_engine_not_available"


@dataclass(frozen=True)
class Choice:
    """What a device uses now (``source``: default, device or engine)."""

    source: str
    engine: Optional[SpeechEngine] = None


def kind_of(child: Device) -> Optional[str]:
    return _KIND_OF_CLASS.get(child.device_class)


def _named(source: str, name: str = "") -> Dict[str, str]:
    return {"source": source, "name": name}


def can_use_own(child: Device, current: device_settings.Settings) -> bool:
    """Whether the device's own engine may be chosen for ``child``."""
    kind = kind_of(child)
    if kind is None or _OWN[kind] not in registry.effective_capabilities(child):
        return False
    # A phone's recognition may send the voice to the browser's maker.
    return not (kind == STT and child.owner_user_id and not current.allow_device_stt)


async def get_engine(engine_id: str, tenant: str) -> Optional[SpeechEngine]:
    async with get_async_session_maker()() as session:
        row = await session.get(SpeechEngine, engine_id)
    return row if row is not None and row.tenant_id == tenant else None


def _usable(row: Optional[SpeechEngine], child: Device) -> bool:
    return bool(
        row
        and row.enabled
        and row.kind == kind_of(child)
        and (child.owner_user_id is None or row.available_to_users)
    )


async def resolve(child: Device) -> Choice:
    """The engine of ``child`` now. A choice that stopped being possible (engine
    removed, switched off or withdrawn) means the default."""
    value = child.speech_engine
    if value == DEVICE:
        if kind_of(child) == STT and _OWN[STT] not in registry.declared_capabilities(
            child
        ):
            return Choice(UNSUPPORTED)
        current = await device_settings.get_settings(child.tenant_id)
        if can_use_own(child, current):
            return Choice(DEVICE)
    elif value:
        row = await get_engine(value, child.tenant_id)
        if _usable(row, child):
            return Choice(CATALOGUE, row)
    return Choice(DEFAULT)


async def effective(child: Device) -> Optional[Dict[str, str]]:
    """What the device uses now, for its card: the saved choice may no longer
    apply (engine withdrawn, phone recognition forbidden). None when nothing
    would work, or the device has no engine."""
    kind = kind_of(child)
    if kind is None:
        return None
    choice = await resolve(child)
    if choice.source == DEFAULT:
        return default_info(kind)
    if choice.source == CATALOGUE:
        return _named("service", choice.engine.name)
    return _named("device") if choice.source == DEVICE else None


async def check_choice(child: Device, value: Optional[str]) -> Optional[str]:
    """The value to store for ``value``, or ``422`` if ``child`` cannot use it."""
    if kind_of(child) is None:
        raise DeviceError(UNAVAILABLE, 422, "Only microphones and speakers")
    if value in (None, "", DEFAULT):
        return None
    if value == DEVICE:
        current = await device_settings.get_settings(child.tenant_id)
        if can_use_own(child, current):
            return DEVICE
    elif _usable(await get_engine(value, child.tenant_id), child):
        return value
    raise DeviceError(UNAVAILABLE, 422, "This engine is not available here")


async def set_choice(node: Device, child_id: str, value: Optional[str]) -> Device:
    async with get_async_session_maker()() as session:
        child = await session.get(Device, child_id)
        if child is None or child.parent_id != node.id:
            raise DeviceError("device_not_found", 404)
        child.speech_engine = await check_choice(child, value)
        await session.commit()
        return child


# -- transcription -----------------------------------------------------------


def require_ready(choice: Choice) -> None:
    """Refuse to record when the recording could not be transcribed."""
    from src.devices import actions
    from src.tools.audio_transcribe import can_decode

    if choice.source == UNSUPPORTED:
        raise DeviceError(
            UNSUPPORTED_CODE, 409, "This device cannot recognise speech by itself"
        )
    if choice.source == DEFAULT:
        actions.require_transcription()
    elif choice.source == CATALOGUE and not can_decode():
        raise DeviceError(
            "transcription_unavailable", 503, "Transcription is not ready"
        )


def ready(choice: Choice) -> bool:
    try:
        require_ready(choice)
    except DeviceError:
        return False
    return True


def transcriber(choice: Choice) -> Tuple[Any, Optional[str]]:
    """``(engine, language)`` to transcribe a recording AION received."""
    from src.tools import audio_transcribe as stt

    if choice.source == CATALOGUE:
        row = choice.engine
        return (
            stt.remote_engine(
                base_url=row.base_url,
                model=row.model or "",
                api_key=key_of(row),
                timeout=float(row.timeout),
            ),
            stt.resolve_language(row.language or ""),
        )
    return stt.build_engine_from_env(), stt.resolve_language("")


def tts_settings(row: SpeechEngine):
    """A catalogue voice as the synthesis module takes it."""
    from src.tools import speech_synthesis as tts

    return tts.Settings(
        mode=tts.MODE_REMOTE,
        base_url=row.base_url,
        api_key=key_of(row),
        model=row.model or "",
        voice=row.voice or "",
        speed=row.speed,
        language=row.language or "",
        timeout=float(row.timeout),
    )


async def voice(child: Device):
    """``(settings, is_default)`` of the voice a speaker uses. Settings that are
    not remote mean the device's own voice."""
    from src.tools import speech_synthesis as tts

    choice = await resolve(child)
    if choice.source == CATALOGUE:
        return tts_settings(choice.engine), False
    if choice.source == DEVICE:
        return tts.Settings(), False
    return tts.load_settings(), True


def key_of(row: SpeechEngine) -> str:
    return decrypt_value(row.api_key_encrypted) if row.api_key_encrypted else ""


def default_info(kind: str) -> Dict[str, str]:
    """What the default is, for "Default: ..." next to the choice. ``source``
    says where the voice or text goes: the AION ``server``, a ``service`` chosen
    by the company, or the ``device``. No address."""
    import os

    from src.tools import audio_transcribe as stt
    from src.tools import speech_synthesis as tts

    if kind == STT:
        if stt.is_remote_stt_enabled():
            model = os.environ.get("AION_STT_MODEL", "").strip()
            return {"name": model or "remote service", "source": "service"}
        return {"name": f"whisper {stt.local_model_name()}", "source": "server"}
    settings = tts.load_settings()
    if not settings.remote:
        return {"name": "", "source": "device"}
    name = " ".join(p for p in (settings.model, settings.voice) if p)
    return {"name": name or "server", "source": "service"}


# -- catalogue ---------------------------------------------------------------


async def usage(tenant: str) -> Dict[str, int]:
    """How many devices chose each engine."""
    async with get_async_session_maker()() as session:
        rows = await session.execute(
            select(Device.speech_engine, func.count())
            .where(
                Device.tenant_id == tenant,
                Device.speech_engine.is_not(None),
                Device.revoked_at.is_(None),
            )
            .group_by(Device.speech_engine)
        )
        return {key: count for key, count in rows}


async def list_engines(tenant: str, kind: Optional[str] = None) -> List[SpeechEngine]:
    async with get_async_session_maker()() as session:
        query = select(SpeechEngine).where(SpeechEngine.tenant_id == tenant)
        if kind:
            query = query.where(SpeechEngine.kind == kind)
        rows = await session.execute(query.order_by(SpeechEngine.name))
        return list(rows.scalars())


async def save_engine(
    tenant: str,
    engine_id: Optional[str],
    values: Dict[str, Any],
    api_key: Optional[str],
) -> SpeechEngine:
    """Create (``engine_id`` None) or change a row. ``api_key``: None keeps the
    saved one, "" removes it; a new address never receives the old key."""
    async with get_async_session_maker()() as session:
        if engine_id is None:
            row = SpeechEngine(id=f"se_{secrets.token_hex(12)}", tenant_id=tenant)
            session.add(row)
        else:
            row = await session.get(SpeechEngine, engine_id)
            if row is None or row.tenant_id != tenant:
                raise DeviceError("speech_engine_not_found", 404)
            if row.kind != values["kind"]:
                raise DeviceError("speech_engine_kind_fixed", 422)
            if api_key is None and row.base_url != values["base_url"]:
                api_key = ""
        for name, value in values.items():
            setattr(row, name, value)
        if api_key is not None:
            row.api_key_encrypted = encrypt_value(api_key) if api_key else None
        await session.commit()
        await session.refresh(row)
        return row


async def delete_engine(tenant: str, engine_id: str) -> int:
    """Remove a row; the devices that used it go back to the default."""
    async with get_async_session_maker()() as session:
        row = await session.get(SpeechEngine, engine_id)
        if row is None or row.tenant_id != tenant:
            raise DeviceError("speech_engine_not_found", 404)
        result = await session.execute(
            update(Device)
            .where(Device.tenant_id == tenant, Device.speech_engine == engine_id)
            .values(speech_engine=None)
        )
        await session.delete(row)
        await session.commit()
        return result.rowcount
