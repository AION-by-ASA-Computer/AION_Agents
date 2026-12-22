"""Watching a scene for a few seconds with a camera.

A Node with ``camera.burst`` takes the pictures itself under one consent. One
without it is asked for single pictures, only where nobody has to be asked each
time (``station`` consent). Used by the ``device_watch`` tool; the answer comes
from ``vision.describe_frames``. See ``docs/devices/``.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List

from src.devices import actions, bindings, consent, registry
from src.devices import ports as definitions
from src.devices.errors import DeviceError
from src.devices.protocol import vocabulary as v


@dataclass(frozen=True)
class Frame:
    """One picture of a watch: seconds from the start and its saved copy."""

    offset: float
    path: str
    mime: str
    data: bytes


@dataclass(frozen=True)
class Watch:
    frames: List[Frame]
    seconds: float
    # Stopped early: the pictures cover less than what was asked.
    partial: bool
    black: bool


def clamp_seconds(port: bindings.Port, seconds: Any) -> int:
    company = port.definition.provided_by == definitions.BY_COMPANY
    top = v.WATCH_MAX_SECONDS_COMPANY if company else v.WATCH_MAX_SECONDS
    try:
        value = int(seconds)
    except (TypeError, ValueError):
        value = 8
    return max(v.WATCH_MIN_SECONDS, min(value, top))


def _policy(port: bindings.Port) -> str:
    policy = consent.effective_policy(
        port.child.consent_policy, port.binding.consent_policy
    )
    if port.consent_min:
        policy = consent.effective_policy(policy, port.consent_min)
    return policy


def check(port: bindings.Port) -> str:
    """``burst`` or ``snapshots``: how this camera may watch, else ``unsupported``.

    A Node that has ``camera.burst`` but was not granted it is refused: single
    pictures must not stand in for a capability nobody allowed.
    """
    granted = registry.effective_capabilities(port.child)
    if "camera.burst" in granted:
        return "burst"
    if "camera.burst" in registry.declared_capabilities(port.child):
        raise DeviceError(
            "unsupported",
            409,
            f"'{port.name}' is not allowed to watch yet: it can be allowed in the "
            "device's page, next to taking photos",
        )
    if "camera.snapshot" in granted and _policy(port) == v.CONSENT_STATION:
        return "snapshots"
    raise DeviceError("unsupported", 409, f"'{port.name}' cannot watch, only photos")


def _within(port: bindings.Port, limit: str, value: int, floor: int) -> int:
    """``value`` lowered to the burst limit the camera declared, if it did.

    A phone may accept less than a company camera is asked for; the declared
    number is the Node's own, so it never goes below ``floor``.
    """
    declared = registry.manifest_of(port.child).get("capabilities") or {}
    top = (declared.get("camera.burst") or {}).get(limit)
    if type(top) is not int:
        return value
    return max(floor, min(value, top))


async def capture(turn: actions.Turn, port: bindings.Port, seconds: int) -> Watch:
    """Record ``seconds`` of the scene as pictures saved in one folder."""
    mode = check(port)
    count = max(v.WATCH_MIN_FRAMES, min(seconds, v.WATCH_MAX_FRAMES))
    folder = f"{port.child.child_key}-{datetime.now():%Y%m%d-%H%M%S}-watch"
    if mode == "burst":
        seconds = _within(port, "maxSeconds", seconds, v.WATCH_MIN_SECONDS)
        count = _within(port, "maxCount", count, 2)
    take = _burst if mode == "burst" else _snapshots
    return await take(turn, port, seconds, count, folder)


async def _save(
    turn: actions.Turn,
    port: bindings.Port,
    media_id: Any,
    offset: float,
    folder: str,
    index: int,
) -> Frame:
    path, mime, data = await actions.fetch_media(
        turn, port, media_id, "image", stem=f"{folder}/frame-{index + 1:02d}"
    )
    return Frame(offset, path, mime, data)


def _parse_burst(result: Dict[str, Any], count: int) -> List[tuple]:
    """``[(offset seconds, media id)]`` in time order; the Node is not trusted."""
    bad = DeviceError("device_error", 502, "The device sent an invalid answer")
    raw = result.get("frames")
    if not isinstance(raw, list) or not 2 <= len(raw) <= count:
        raise bad
    out, seen = [], set()
    for item in raw:
        media_id = item.get("mediaId") if isinstance(item, dict) else None
        offset = item.get("offsetMs") if isinstance(item, dict) else None
        if not isinstance(media_id, str) or media_id in seen:
            raise bad
        if not isinstance(offset, (int, float)) or not 0 <= offset <= 60_000:
            raise bad
        seen.add(media_id)
        out.append((offset / 1000, media_id))
    return sorted(out)


async def _burst(
    turn: actions.Turn,
    port: bindings.Port,
    seconds: int,
    count: int,
    folder: str,
) -> Watch:
    result = await actions.invoke(
        turn,
        port,
        "camera.burst",
        {"seconds": seconds, "count": count, "maxWidth": v.WATCH_MAX_SIDE},
        timeout=seconds + 30,
        frames=count,
    )
    parsed = _parse_burst(result, count)
    frames = [
        await _save(turn, port, media_id, offset, folder, i)
        for i, (offset, media_id) in enumerate(parsed)
    ]
    real = result.get("seconds")
    if not isinstance(real, (int, float)) or not 0 < real <= seconds:
        real = min(frames[-1].offset, seconds)
    return Watch(
        frames,
        round(float(real), 1),
        result.get("partial") is True,
        bool(actions.picture_warning(result)),
    )


async def _snapshots(
    turn: actions.Turn,
    port: bindings.Port,
    seconds: int,
    count: int,
    folder: str,
) -> Watch:
    """Single pictures spread over the time, as fast as the device allows."""
    frames: List[Frame] = []
    black, failed = True, False
    start = time.monotonic()
    for i in range(count):
        await asyncio.sleep(
            max(0.0, start + i * seconds / (count - 1) - time.monotonic())
        )
        offset = time.monotonic() - start
        if offset > seconds + 1 and len(frames) >= 2:
            break
        try:
            shot = await actions.invoke(
                turn, port, "camera.snapshot", {"maxWidth": v.WATCH_MAX_SIDE}
            )
            frames.append(
                await _save(turn, port, shot.get("mediaId"), offset, folder, i)
            )
        except DeviceError:
            if len(frames) < 2:
                raise
            failed = True
            break
        black = black and bool(actions.picture_warning(shot))
    return Watch(frames, round(frames[-1].offset, 1), failed, black)
