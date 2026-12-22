"""Talk to the agent: a turn started from a paired personal node.

The person holds a button on their phone; the node uploads the recording and
asks for a turn. This module checks what the node may do, transcribes the
recording once, deletes it, runs the turn as the node's owner through
``src/runtime/headless_turn.py`` and keeps the outcome for the node to poll.
Used by ``src/api/v1/device_talk.py``; see ``docs/devices/talk.md``.

State is in process memory (the backend runs one worker). Transcripts and
answers are never logged or audited.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set

from sqlalchemy import select

from src.access.policy import (
    FEATURE_DEVICES,
    ProfileAccessDenied,
    can_use_feature,
    resolve_profile_for,
)
from src.access.principal import Principal, load_principal
from src.data.audit import record_admin_action
from src.data.engine import get_async_session_maker
from src.data.models import Conversation, Device, DeviceMedia, User
from src.devices import bindings, media, registry, speech, speech_engines
from src.devices import ports as definitions
from src.devices import settings as device_settings
from src.devices import turn as device_turn
from src.devices.errors import DeviceError
from src.devices.gateway import gateway
from src.devices.protocol import vocabulary as v
from src.identity import sanitize_user_id
from src.runtime.redis_client import (
    get_redis,
    redis_clear_stream_active,
    redis_namespace_key,
    redis_set_stream_cancel,
)
from src.tools import speech_synthesis as tts

logger = logging.getLogger("aion.devices.talk")

# Recordings longer than this are refused. The slack covers the padding some
# encoders add to a recording stopped at exactly the limit.
MAX_RECORDING_SEC = v.RECORD_MAX_SECONDS + 2
# How long a finished turn can still be polled.
KEEP_SEC = 600
# Transcription and answer together; a node never waits longer than this.
TURN_TIMEOUT_SEC = 600
# How often a running turn re-checks that the node may still run it.
WATCH_INTERVAL_SEC = 1.0
# Time a stopped turn gets to end by itself before its task is cancelled.
STOP_GRACE_SEC = 5.0
# All the sounds of one answer; beyond it the phone's own voice says the rest,
# so that ``speechState`` always ends and the phone stops polling.
SPEECH_TIMEOUT_SEC = 180

_TERMINAL = ("done", "error")
_TRANSCRIPTION_CODES = {"too_long": "recording_too_long", "empty": "no_speech"}


@dataclass
class Access:
    """What one node may do right now."""

    node: Device
    user_id: str
    principal: Principal
    # agent slug -> (display name, ids of this node's microphones on its ports)
    agents: Dict[str, tuple[str, Set[str]]]


@dataclass
class TalkTurn:
    """One turn, from the recording to the answer."""

    id: str
    node_id: str
    tenant: str
    user_id: str
    agent: str
    conversation_id: str
    state: str = "transcribing"
    transcript: Optional[str] = None
    text: Optional[str] = None
    error: Optional[str] = None
    # Why the turn is being stopped; wins over whatever the run reports.
    halt_code: Optional[str] = None
    finished_at: Optional[float] = None
    task: Optional[asyncio.Task] = None
    # The server voice. ``speech_state`` is None when the phone speaks ``text``
    # itself; otherwise "pending" until the last sound is made, "done" or "failed".
    speech_state: Optional[str] = None
    speech: List[Dict[str, Any]] = field(default_factory=list)
    speech_rest: Optional[str] = None
    speech_task: Optional[asyncio.Task] = None

    def view(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"state": self.state}
        if self.transcript is not None:
            out["transcript"] = self.transcript
        if self.state == "done":
            out["text"] = self.text or ""
        if self.speech_state:
            out["speech"] = list(self.speech)
            out["speechState"] = self.speech_state
            if self.speech_state == "failed":
                out["speechRest"] = self.speech_rest or ""
        if self.error:
            out["error"] = {"code": self.error}
        return out

    def finish(self, *, error: Optional[str] = None, text: str = "") -> None:
        """Move to a terminal state once; later calls change nothing."""
        if self.state in _TERMINAL:
            return
        self.error = error
        self.text = None if error else text
        self.state = "error" if error else "done"
        self.finished_at = time.monotonic()


_turns: Dict[str, TalkTurn] = {}
# node id -> turn id (or "" while the request is still being checked).
_busy: Dict[str, str] = {}
# Keeps a reference to fire-and-forget tasks so they are not collected.
_background: Set[asyncio.Task] = set()


def _spawn(coro) -> asyncio.Task:
    task = asyncio.create_task(coro)
    _background.add(task)
    task.add_done_callback(_background.discard)
    return task


# -- access ------------------------------------------------------------------


async def _microphone_ports(node: Device, principal: Principal) -> Dict[str, Set[str]]:
    """Agents with a ``user`` microphone port connected to this node.

    ``bindings.usable_ports`` decides what counts, as it does for a tool call:
    a connection is honoured only while its definition still fits and the
    tenant allows that kind of personal device.
    """
    declared = {
        d.profile_slug
        for d in await definitions.list_definitions(node.tenant_id)
        if d.provided_by == definitions.BY_USER and d.kind == "microphone"
    }
    found: Dict[str, Set[str]] = {}
    for slug in sorted(declared):
        for port in await bindings.usable_ports(node.tenant_id, slug, principal):
            if (
                port.node.id == node.id
                # The owner's own connection, never a company one.
                and port.binding.scope == principal.user_row_id
                and port.child.device_class == "microphone"
                and "mic.record" in registry.effective_capabilities(port.child)
            ):
                found.setdefault(slug, set()).add(port.child.id)
    return found


def _usable_agent_name(principal: Principal, slug: str) -> Optional[str]:
    """Display name if the owner may use exactly this agent now."""
    from src.agent_profile import profile_manager

    profile_manager.load_all_if_stale()
    # ``get_profile``, not ``resolve_profile``: no fallback to a default agent.
    profile = profile_manager.get_profile(slug)
    if profile is None or profile.slug != slug:
        return None
    try:
        if resolve_profile_for(principal, slug) != slug:
            return None
    except ProfileAccessDenied:
        return None
    return profile.name or slug


async def access_of(node_id: str) -> Access:
    """Re-read everything that lets a node talk; raises ``DeviceError``."""
    async with get_async_session_maker()() as session:
        node = await session.get(Device, node_id)
        if (
            node is None
            or node.revoked_at is not None
            or node.approval_state != registry.APPROVED
        ):
            raise DeviceError("device_not_approved", 403, "The device is not approved")
        owner = (
            await session.get(User, node.owner_user_id) if node.owner_user_id else None
        )
    if not node.owner_user_id:
        raise DeviceError(
            "personal_device_required", 403, "Only personal devices can talk"
        )
    current = await device_settings.require_enabled(node.tenant_id)
    if "microphone" not in current.personal_kinds:
        raise DeviceError(
            "personal_devices_disabled", 403, "Personal microphones are not allowed"
        )
    principal = await load_principal(node.owner_user_id, node.tenant_id)
    if (
        owner is None
        or owner.disabled_at is not None
        or not principal.exists
        or not can_use_feature(principal, FEATURE_DEVICES)
    ):
        raise DeviceError("feature_not_allowed", 403, "Devices are not allowed")
    agents = {}
    for slug, children in (await _microphone_ports(node, principal)).items():
        name = _usable_agent_name(principal, slug)
        if name is not None:
            agents[slug] = (name, children)
    return Access(node, sanitize_user_id(owner.identifier), principal, agents)


def _require_agent(access: Access, agent: str) -> Set[str]:
    """This node's microphones on ``agent``; one code for "no such agent",
    "not yours" and "not connected", so nothing is revealed."""
    if agent not in access.agents:
        raise DeviceError(
            "agent_not_available", 403, "This agent is not available on this device"
        )
    return access.agents[agent][1]


async def overview(node: Device) -> Dict[str, Any]:
    """Body of ``GET /v1/devices/talk``."""
    try:
        access = await access_of(node.id)
    except DeviceError as exc:
        if exc.code in ("personal_devices_disabled", "feature_not_allowed"):
            return {"available": False, "reason": "disabled", "agents": []}
        raise
    mine = await _node_choices(node.id)
    agents = [
        {"slug": slug, "name": name}
        for slug, (name, _) in sorted(access.agents.items())
    ]
    usable = list(mine.values()) or [speech_engines.Choice(speech_engines.DEFAULT)]
    reason = None
    if _unsupported(mine):
        reason = speech_engines.UNSUPPORTED_CODE
    elif not any(
        c.source == speech_engines.DEVICE or speech_engines.ready(c) for c in usable
    ):
        reason = "transcription_unavailable"
    out = {"available": reason is None, "agents": agents, "transcription": _mode(mine)}
    if reason:
        out["reason"] = reason
    return out


async def _choices(children: Set[str]) -> Dict[str, speech_engines.Choice]:
    """The speech engine of each of these microphones."""
    async with get_async_session_maker()() as session:
        rows = [await session.get(Device, child) for child in children]
    return {row.id: await speech_engines.resolve(row) for row in rows if row}


def _recognises(choices) -> bool:
    """Whether the phone turns speech into text by itself."""
    own = (speech_engines.DEVICE, speech_engines.UNSUPPORTED)
    return any(c.source in own for c in choices.values())


async def _node_choices(node_id: str) -> Dict[str, speech_engines.Choice]:
    """The engines of this node's approved microphones."""
    async with get_async_session_maker()() as session:
        rows = await session.execute(
            select(Device.id).where(
                Device.parent_id == node_id,
                Device.device_class == "microphone",
                Device.approval_state == registry.APPROVED,
                Device.revoked_at.is_(None),
            )
        )
        children = set(rows.scalars())
    return await _choices(children)


def _mode(choices) -> str:
    """What the phone has to send: ``device`` its text, ``server`` a recording."""
    return "device" if _recognises(choices) else "server"


def _unsupported(choices) -> bool:
    return any(c.source == speech_engines.UNSUPPORTED for c in choices.values())


# -- starting, reading, stopping ---------------------------------------------


async def _reusable_conversation(
    conversation_id: str, access: Access, agent: str
) -> bool:
    """A conversation is continued only if this node started it, for the same
    owner and agent."""
    import json

    async with get_async_session_maker()() as session:
        row = await session.get(Conversation, conversation_id)
    if (
        row is None
        or row.tenant_id != access.node.tenant_id
        or sanitize_user_id(row.user_id) != access.user_id
        or row.profile_slug != agent
        or row.project_id is not None
        or row.archived_at is not None
    ):
        return False
    try:
        meta = json.loads(row.metadata_json or "{}")
        return (
            meta.get("source") == device_turn.DEVICE_VOICE
            and meta.get("device_node_id") == access.node.id
        )
    except (ValueError, AttributeError):
        return False


async def _recording(access: Access, media_id: str, microphones: Set[str]):
    """The uploaded audio of one of this node's connected microphones."""
    row = await media.get_media(media_id, access.node.tenant_id, for_talk=True)
    child = None
    if row is not None:
        async with get_async_session_maker()() as session:
            child = (
                await session.execute(
                    select(Device).where(
                        Device.id == row.device_id, Device.parent_id == access.node.id
                    )
                )
            ).scalar_one_or_none()
    if child is None or child.id not in microphones or not media.file_of(row).is_file():
        raise DeviceError("media_not_found", 404, "Recording not found")
    if not row.mime.startswith("audio/"):
        raise DeviceError("media_type_not_allowed", 415, "Not an audio recording")
    # Unmarked, it may be the late capture of a call that was stopped.
    if not media.is_talk(row) and gateway.has_cancelled_call(
        access.node.id, child.child_key
    ):
        raise DeviceError("request_cancelled", 409, "Send the recording again")
    return row


async def start(
    node: Device,
    *,
    agent: str,
    media_id: Optional[str],
    conversation_id: Optional[str],
    text: Optional[str] = None,
) -> TalkTurn:
    """Check the request and start the turn in the background."""
    _prune()
    if node.id in _busy:
        raise DeviceError("capability_busy", 409, "A turn is already running")
    # Taken before the first await, so two requests cannot both pass.
    _busy[node.id] = ""
    # A new question: what is left of the previous answer is not wanted.
    for previous in _turns.values():
        if previous.node_id == node.id:
            _hush(previous)
    try:
        access = await access_of(node.id)
        microphones = _require_agent(access, agent)
        mine = await _node_choices(node.id)
        mode = _mode(mine)
        row, choice = None, None
        if media_id is not None:
            row = await _recording(access, media_id, microphones)
        if _unsupported(mine):
            if row is not None:
                await media.discard(row)
            speech_engines.require_ready(
                speech_engines.Choice(speech_engines.UNSUPPORTED)
            )
        if mode != ("device" if text is not None else "server"):
            # The choice changed under the page. A recording made for the
            # server is not transcribed once the phone is to do it.
            if row is not None:
                await media.discard(row)
            raise DeviceError(
                "speech_engine_changed",
                409,
                "The transcription engine changed",
                detail={"transcription": mode},
            )
        if row is not None:
            choice = (await _choices({row.device_id}))[row.device_id]
            speech_engines.require_ready(choice)
        if not (
            conversation_id
            and await _reusable_conversation(conversation_id, access, agent)
        ):
            conversation_id = str(uuid.uuid4())
        turn = TalkTurn(
            id=f"talk_{uuid.uuid4().hex}",
            node_id=node.id,
            tenant=node.tenant_id,
            user_id=access.user_id,
            agent=agent,
            conversation_id=conversation_id,
        )
        await record_admin_action(
            tenant_id=turn.tenant,
            actor=turn.user_id,
            operation="device.talk",
            resource_type="device",
            resource_id=node.id,
            payload={
                "profile": agent,
                "session_id": conversation_id,
                "turn_id": turn.id,
            },
        )
    except BaseException:
        _busy.pop(node.id, None)
        raise
    _turns[turn.id] = turn
    _busy[node.id] = turn.id
    turn.task = _spawn(_run(turn, row, choice, text))
    watcher = _spawn(_watch(turn))

    def _done(_task: asyncio.Task) -> None:
        # Also reached if the task is cancelled before it ever ran.
        turn.finish(error=turn.halt_code or "interrupted")
        if _busy.get(turn.node_id) == turn.id:
            del _busy[turn.node_id]
        watcher.cancel()

    turn.task.add_done_callback(_done)
    return turn


def get(node: Device, turn_id: str) -> TalkTurn:
    """A turn of this node; another node's turn does not exist for it."""
    _prune()
    turn = _turns.get(turn_id)
    if turn is None or turn.node_id != node.id:
        raise DeviceError("turn_not_found", 404, "Turn not found")
    return turn


async def stop(node: Device, turn_id: str) -> TalkTurn:
    turn = get(node, turn_id)
    _hush(turn)
    await _halt(turn, "stopped")
    return turn


def _prune() -> None:
    limit = time.monotonic() - KEEP_SEC
    for turn_id, turn in list(_turns.items()):
        if turn.finished_at is not None and turn.finished_at < limit:
            del _turns[turn_id]


async def _halt(turn: TalkTurn, code: str) -> None:
    """Stop a turn: ask the pipeline to end, cancel the task if it does not."""
    if turn.state in _TERMINAL or turn.halt_code or turn.task is None:
        return
    turn.halt_code = code
    if turn.state == "running":
        await redis_set_stream_cancel(turn.conversation_id)
        await asyncio.wait({turn.task}, timeout=STOP_GRACE_SEC)
    if not turn.task.done():
        turn.task.cancel()
        await asyncio.wait({turn.task}, timeout=STOP_GRACE_SEC)
        await _drop_stale_flag(turn)
    turn.finish(error=code)


async def _drop_stale_flag(turn: TalkTurn) -> None:
    """A task cancelled while the run was being registered may leave the
    conversation flagged as running."""
    from src.api.v1.chat import _background_runs

    if turn.transcript is not None and turn.conversation_id not in _background_runs:
        await redis_clear_stream_active(turn.conversation_id)


async def _watch(turn: TalkTurn) -> None:
    """Stop the turn when the node loses the right to run it, or takes too
    long. Covers revocation, permissions, settings and ports alike."""
    deadline = time.monotonic() + TURN_TIMEOUT_SEC
    code = "timeout"
    while time.monotonic() < deadline:
        await asyncio.sleep(WATCH_INTERVAL_SEC)
        try:
            _require_agent(await access_of(turn.node_id), turn.agent)
        except DeviceError as exc:
            code = exc.code
            break
        except Exception:  # noqa: BLE001 - a failed check is retried
            logger.warning("talk %s: access check failed", turn.id, exc_info=True)
    # Separate task: finishing the turn cancels this watcher.
    _spawn(_halt(turn, code))


# -- the turn itself ---------------------------------------------------------


async def _transcribe(
    row: DeviceMedia, choice: speech_engines.Choice
) -> Dict[str, Any]:
    """Transcribe the recording once and delete it, whatever happens."""
    from src.tools.audio_transcribe import STT_JOB_LOCK, transcribe_audio_to_text

    async def use_and_delete() -> Dict[str, Any]:
        try:
            # The chosen engine, and only that one. A language is always given:
            # detection is unreliable on the few seconds said into a phone.
            engine, language = speech_engines.transcriber(choice)
            return await transcribe_audio_to_text(
                media.file_of(row),
                engine=engine,
                language=language,
                quiet=True,
                max_duration_sec=MAX_RECORDING_SEC,
            )
        finally:
            STT_JOB_LOCK.release()
            await media.discard(row)

    started = False
    try:
        await STT_JOB_LOCK.acquire()
        job = _spawn(use_and_delete())
        started = True
        # Shielded: the engine runs in a thread that cannot be interrupted, so
        # a stopped turn leaves it holding the job lock until it really ends.
        return await asyncio.shield(job)
    finally:
        if not started:
            await media.discard(row)


async def _run(
    turn: TalkTurn,
    row: Optional[DeviceMedia],
    choice: Optional[speech_engines.Choice],
    text: Optional[str],
) -> None:
    try:
        if text is None:
            result = await _transcribe(row, choice)
            if not result.get("ok"):
                code = str(result.get("error") or "")
                turn.finish(
                    error=_TRANSCRIPTION_CODES.get(code, "transcription_failed")
                )
                return
            text = str(result["text"])
        # A leading slash would be read as a chat command.
        transcript = text.strip().lstrip("/ ")
        if not transcript:
            turn.finish(error="no_speech")
            return
        turn.transcript = transcript
        await _answer(turn, transcript)
    except asyncio.CancelledError:
        turn.finish(error=turn.halt_code or "interrupted")
        raise
    except DeviceError as exc:
        turn.finish(error=exc.code)
    except Exception as exc:  # noqa: BLE001 - reported to the node as a code
        # Type only: the message of an exception may quote the conversation.
        logger.warning("talk %s failed: %s", turn.id, type(exc).__name__)
        turn.finish(error="turn_failed")


async def _answer(turn: TalkTurn, transcript: str) -> None:
    """Run the agent on the transcript, as the owner."""
    from src.channels.session_turn import conversation_title
    from src.runtime.headless_turn import (
        NO_TEXT_OUTPUT,
        ensure_conversation,
        run_headless_turn,
    )

    # Again: transcription takes a while.
    _require_agent(await access_of(turn.node_id), turn.agent)
    await ensure_conversation(
        conversation_id=turn.conversation_id,
        user_id=turn.user_id,
        tenant_id=turn.tenant,
        profile_slug=turn.agent,
        title=conversation_title(transcript),
        metadata={
            "source": device_turn.DEVICE_VOICE,
            "device_node_id": turn.node_id,
        },
    )
    await _remember_running(turn.conversation_id)
    turn.state = "running"
    with device_turn.voice_turn(turn.node_id):
        result = await run_headless_turn(
            conversation_id=turn.conversation_id,
            user_id=turn.user_id,
            tenant_id=turn.tenant,
            profile=turn.agent,
            prompt=transcript,
            message_source=device_turn.DEVICE_VOICE,
            log_label=f"talk {turn.id}",
        )
    if turn.halt_code:
        turn.finish(error=turn.halt_code)
    elif result.status != "success":
        turn.finish(error="turn_failed")
    else:
        answer = "" if result.text == NO_TEXT_OUTPUT else result.text
        try:
            await _start_speech(turn, answer)
        except Exception as exc:  # noqa: BLE001 - the answer matters more
            logger.warning("talk %s: voice failed: %s", turn.id, type(exc).__name__)
        # Stopped while the speaker was being looked up.
        if turn.halt_code:
            _hush(turn)
        turn.finish(error=turn.halt_code, text=answer)


# -- the server voice --------------------------------------------------------


async def _player(node_id: str) -> Optional[Device]:
    """This node's speaker that can play a sound, if it has one."""
    async with get_async_session_maker()() as session:
        children = (
            await session.execute(
                select(Device).where(
                    Device.parent_id == node_id,
                    Device.device_class == "speaker",
                    Device.approval_state == registry.APPROVED,
                    Device.revoked_at.is_(None),
                )
            )
        ).scalars()
        for child in children:
            if "speaker.play" in registry.effective_capabilities(child):
                return child
    return None


async def _start_speech(turn: TalkTurn, answer: str) -> None:
    """Begin making the sound of the answer, when the server voice applies.

    Sets ``speech_state`` before returning, so that the first poll that sees the
    answer also knows that sounds are coming.
    """
    child = await _player(turn.node_id)
    if child is None:
        return
    settings, is_default = await speech_engines.voice(child)
    if not settings.remote:
        return
    text = tts.limit_text(tts.clean_for_speech(answer), v.SAY_MAX_CHARS)
    pieces = tts.split_sentences(text)
    turn.speech_state = "pending" if pieces else "done"
    if pieces:
        turn.speech_task = _spawn(
            _speak(
                turn,
                pieces,
                speech.formats_of(child),
                None if is_default else settings,
            )
        )


async def _speak(turn: TalkTurn, pieces: List[str], formats, settings=None) -> None:
    """Add one sound per piece; on a failure hand the rest to the phone."""
    held = 0.0
    try:
        async with asyncio.timeout(SPEECH_TIMEOUT_SEC):
            for seq, piece in enumerate(pieces):
                sound = await tts.synthesize(
                    turn.user_id, piece, formats, settings=settings
                )
                path = speech.put(turn.node_id, sound, held)
                held += sound.seconds
                turn.speech.append({"seq": seq, "mediaPath": path, "text": piece})
        turn.speech_state = "done"
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - the phone's voice takes over
        if not isinstance(exc, tts.SpeechError):
            logger.warning("talk %s: voice failed: %s", turn.id, type(exc).__name__)
        turn.speech_rest = " ".join(pieces[len(turn.speech) :])
        turn.speech_state = "failed"


def _hush(turn: TalkTurn) -> None:
    """Make no more sounds: the person stopped or asked something else.

    Also after a failure, so that the phone does not start saying the rest of an
    answer that was just stopped.
    """
    if turn.speech_state is None:
        return
    turn.speech_state = "done"
    turn.speech_rest = None
    if turn.speech_task is not None:
        turn.speech_task.cancel()


# -- restart -----------------------------------------------------------------


def _running_key() -> str:
    return redis_namespace_key("device_talk", "running")


async def _remember_running(conversation_id: str) -> None:
    """Note the conversation so that a restart can clear its "running" flag,
    which lives in redis and would outlive a killed process."""
    try:
        client = get_redis()
        await client.rpush(_running_key(), conversation_id)
        await client.expire(_running_key(), 7200)
    except Exception:  # noqa: BLE001 - only affects cleanup after a crash
        logger.warning("could not record a running talk turn", exc_info=True)


async def recover() -> None:
    """At startup no turn is running: clear the flags a crash left behind."""
    client = get_redis()
    while conversation_id := await client.lpop(_running_key()):
        await redis_clear_stream_active(conversation_id)


async def shutdown() -> None:
    """Cancel the running turns so that their cleanup runs before exit."""
    tasks: List[asyncio.Task] = [
        t.task for t in _turns.values() if t.task and not t.task.done()
    ] + [t.speech_task for t in _turns.values() if t.speech_task]
    tasks = [task for task in tasks if not task.done()]
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.wait(tasks, timeout=STOP_GRACE_SEC)


def reset_state() -> None:
    """Empty the in-memory stores (tests)."""
    for turn in _turns.values():
        _hush(turn)
    _turns.clear()
    _busy.clear()
