"""The admin's "Test" button of a company port.

One real use of the connected device with the same checks and consent rules as
an agent turn (and the same ``device.capture`` audit record). Nothing is kept
beyond the normal media retention.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

from src.devices import (
    actions,
    bindings,
    media,
    ports,
    registry,
    speech,
    speech_engines,
)
from src.devices.errors import DeviceError
from src.devices.protocol import vocabulary as v

LISTEN_SECONDS = 3
SENTENCE = "Test AION: 1, 2, 3."
# media id -> tenant: the only captures the admin media endpoint may serve.
_test_media: Dict[str, str] = {}
_MAX_MEDIA = 200


def is_test_media(media_id: str, tenant: str) -> bool:
    return _test_media.get(media_id) == tenant


async def _capture(turn, port, tool: str, args: Dict[str, Any], timeout: float):
    """Run a capture tool; returns ``(media id, stored row, node result)``."""
    result = await actions.invoke(turn, port, tool, args, timeout=timeout)
    media_id = str(result.get("mediaId") or "")
    row = await media.get_media(media_id, port.child.tenant_id)
    if row is None or row.device_id != port.child.id:
        raise DeviceError("media_upload_failed", 502, "The capture did not arrive")
    while len(_test_media) >= _MAX_MEDIA:
        _test_media.pop(next(iter(_test_media)))
    _test_media[media_id] = port.child.tenant_id
    return media_id, row, result


async def _run(turn, port: bindings.Port, kind: str) -> Dict[str, Any]:
    granted = registry.effective_capabilities(port.child)
    if kind == "camera":
        media_id, _, shot = await _capture(
            turn, port, "camera.snapshot", {"maxWidth": 1280}, 15
        )
        return {
            "media_url": f"/admin/devices/test-media/{media_id}",
            **actions.picture_warning(shot),
        }
    if kind == "microphone":
        from src.tools.audio_transcribe import transcribe_audio_to_text

        choice = await speech_engines.resolve(port.child)
        if choice.source == speech_engines.DEVICE:
            heard = await actions.hear_on_device(turn, port, LISTEN_SECONDS)
            return {"transcript": heard["transcript"]}
        speech_engines.require_ready(choice)
        media_id, row, _ = await _capture(
            turn, port, "mic.record", {"seconds": LISTEN_SECONDS}, LISTEN_SECONDS + 20
        )
        engine, language = speech_engines.transcriber(choice)
        result = await transcribe_audio_to_text(
            Path(media.file_of(row)),
            engine=engine,
            language=language,
            quiet=True,
            max_duration_sec=v.RECORD_MAX_SECONDS,
        )
        out: Dict[str, Any] = {"media_url": f"/admin/devices/test-media/{media_id}"}
        # "empty" means nothing was said: a working test with an empty transcript.
        if result.get("ok") or result.get("error") == "empty":
            out["transcript"] = result.get("text", "")
        else:
            out.update(
                ok=False,
                error={
                    "code": "transcription_failed",
                    "message": "Transcription failed",
                },
            )
        return out
    if kind == "speaker":
        out = await speech.speak(turn, port, SENTENCE)
        # Which voice was heard, and why not the server's one.
        return {k: out[k] for k in ("voice", "warning") if k in out}
    if kind == "display":
        await actions.invoke(turn, port, "display.show", {"text": SENTENCE})
        return {}
    if "sensor.read" in granted:
        tool = "sensor.read"
    else:
        tool = "location.get" if "location.get" in granted else "device.status"
    return {"reading": await actions.invoke(turn, port, tool, {})}


async def test_port(
    tenant: str, profile_slug: str, name: str, *, user_id: str
) -> Dict[str, Any]:
    """``{ok, kind, ..., error?}`` for one company port."""
    definition = await ports.get_definition(tenant, profile_slug, name)
    if definition is None:
        raise DeviceError("port_not_found", 404)
    if definition.provided_by != ports.BY_COMPANY:
        raise DeviceError("port_not_for_company", 422)
    name = definition.name
    out: Dict[str, Any] = {"ok": True, "kind": definition.kind}
    try:
        from src.devices import settings as device_settings

        await device_settings.require_enabled(tenant)
        port = next(
            (
                p
                for p in await bindings.list_ports(
                    tenant, profile_slug=profile_slug, scopes=[ports.COMPANY_SCOPE]
                )
                if p.name == name and ports.fits(definition, p.child, p.binding.scope)
            ),
            None,
        )
        if (
            port is None
            or port.child.approval_state != registry.APPROVED
            or port.node.approval_state != registry.APPROVED
        ):
            raise DeviceError("device_not_connected", 404, "Nothing is connected")
        port = bindings.Port(port.name, port.binding, port.child, port.node, definition)
        turn = actions.Turn(
            session_id=f"port-test-{user_id}",
            user_id=user_id,
            profile_slug=profile_slug,
            attended=True,
        )
        out.update(await _run(turn, port, definition.kind))
    except DeviceError as exc:
        out.update(ok=False, error={"code": exc.code, "message": exc.message})
    return out
