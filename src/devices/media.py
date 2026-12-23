"""Pictures and clips uploaded by nodes.

Every upload is checked (declared type, size, hash, magic bytes) and pictures
are re-encoded from pixels so no EXIF, GPS or comment survives. Audio and video
are stored as they are and never decoded here. Files live under
``data/devices/media`` and are deleted when they expire.
"""

from __future__ import annotations

import hashlib
import io
import logging
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from sqlalchemy import delete, func, select

from src.data.engine import get_async_session_maker
from src.data.models import Device, DeviceMedia
from src.devices import settings as device_settings
from src.devices.errors import DeviceError
from src.devices.protocol import vocabulary as v
from src.session_workspace import data_root

logger = logging.getLogger("aion.devices.media")

# Decompression-bomb guard: far above any camera a node should send.
MAX_IMAGE_PIXELS = 40_000_000
# Unexpired bytes one node may keep on disk.
MAX_NODE_BYTES = 500 * 1024 * 1024

_PIL_FORMATS = {"image/jpeg": "JPEG", "image/png": "PNG", "image/webp": "WEBP"}


def size_limit(mime: str) -> int:
    return v.MAX_IMAGE_BYTES if mime.startswith("image/") else v.MAX_OTHER_BYTES


def magic_matches(mime: str, data: bytes) -> bool:
    """Does the content start like the declared type?"""
    head = data[:16]
    if mime == "image/jpeg":
        return head.startswith(b"\xff\xd8\xff")
    if mime == "image/png":
        return head.startswith(b"\x89PNG\r\n\x1a\n")
    if mime == "image/webp":
        return head.startswith(b"RIFF") and head[8:12] == b"WEBP"
    if mime == "audio/wav":
        return head.startswith(b"RIFF") and head[8:12] == b"WAVE"
    if mime == "audio/ogg":
        return head.startswith(b"OggS")
    if mime == "audio/webm":
        return head.startswith(b"\x1a\x45\xdf\xa3")
    if mime == "video/mp4":
        return head[4:8] == b"ftyp"
    return False


def reencode_image(mime: str, data: bytes) -> bytes:
    """Rebuild the picture from its pixels, dropping all metadata."""
    from PIL import Image, ImageOps

    bad = DeviceError("media_type_not_allowed", 415, "Not a valid picture")
    try:
        with Image.open(io.BytesIO(data)) as source:
            if source.format != _PIL_FORMATS[mime]:
                raise bad
            if source.width * source.height > MAX_IMAGE_PIXELS:
                raise DeviceError("media_too_large", 413)
            # Apply the EXIF orientation before the tag is thrown away.
            upright = ImageOps.exif_transpose(source)
            keep_alpha = mime != "image/jpeg" and "A" in upright.getbands()
            mode = "RGBA" if keep_alpha or upright.mode == "P" else "RGB"
            if mime == "image/jpeg":
                mode = "RGB"
            pixels = upright.convert(mode)
            clean = Image.new(mode, pixels.size)
            clean.paste(pixels)
            out = io.BytesIO()
            clean.save(out, _PIL_FORMATS[mime])
            return out.getvalue()
    except DeviceError:
        raise
    except Exception:
        raise bad


def media_dir(tenant: str) -> Path:
    return data_root() / "devices" / "media" / tenant


def file_of(media: DeviceMedia) -> Path:
    return data_root() / media.path


# A spoken request (upload header ``X-ADL-Purpose: talk``). The mark is part of
# the file name, so it is stored with the row and survives a restart.
_TALK_MARK = ".talk."


def is_talk(media: DeviceMedia) -> bool:
    """True for a recording that only talking to the agent may use."""
    return _TALK_MARK in Path(media.path).name


async def child_of_node(node: Device, target: str) -> Device:
    """Approved child ``target`` of the uploading node."""
    async with get_async_session_maker()() as session:
        child = (
            await session.execute(
                select(Device).where(
                    Device.parent_id == node.id, Device.child_key == str(target or "")
                )
            )
        ).scalar_one_or_none()
    if child is None:
        raise DeviceError("unknown_target", 404)
    if child.approval_state != "approved":
        raise DeviceError("target_not_approved", 403)
    return child


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    path.chmod(0o600)


async def store_upload(
    node: Device,
    child: Device,
    mime: str,
    sha256_hex: str,
    data: bytes,
    *,
    talk: bool = False,
) -> DeviceMedia:
    """Validate and save one upload (caller already capped the body size)."""
    import asyncio

    mime = (mime or "").split(";")[0].strip().lower()
    if mime not in v.MEDIA_TYPES:
        raise DeviceError("media_type_not_allowed", 415)
    if len(data) > size_limit(mime):
        raise DeviceError("media_too_large", 413)
    if hashlib.sha256(data).hexdigest() != (sha256_hex or "").strip().lower():
        raise DeviceError("hash_mismatch", 400)
    if not magic_matches(mime, data):
        raise DeviceError("media_type_not_allowed", 415)
    if mime.startswith("image/"):
        data = await asyncio.to_thread(reencode_image, mime, data)

    current = await device_settings.get_settings(node.tenant_id)
    media_id = f"med_{secrets.token_urlsafe(18)}"
    mark = _TALK_MARK if talk else "."
    path = media_dir(node.tenant_id) / f"{media_id}{mark}{v.MEDIA_TYPES[mime]}"
    async with get_async_session_maker()() as session:
        stored = await session.scalar(
            select(func.coalesce(func.sum(DeviceMedia.bytes), 0))
            .join(Device, Device.id == DeviceMedia.device_id)
            .where(Device.parent_id == node.id)
        )
        if (stored or 0) + len(data) > MAX_NODE_BYTES:
            raise DeviceError("rate_limited", 429, "Media storage quota reached")
        await asyncio.to_thread(_write, path, data)
        row = DeviceMedia(
            id=media_id,
            tenant_id=node.tenant_id,
            device_id=child.id,
            mime=mime,
            bytes=len(data),
            sha256=hashlib.sha256(data).hexdigest(),
            path=str(path.relative_to(data_root())),
            expires_at=datetime.now(timezone.utc)
            + timedelta(hours=current.media_retention_hours),
        )
        session.add(row)
        await session.commit()
    return row


async def get_media(
    media_id: str, tenant: str, *, for_talk: bool = False
) -> Optional[DeviceMedia]:
    """Unexpired media of the tenant, or ``None``.

    A spoken request is returned only with ``for_talk``: to tools, port tests
    and downloads it does not exist.
    """
    async with get_async_session_maker()() as session:
        row = await session.get(DeviceMedia, str(media_id or ""))
    if row is None or row.tenant_id != tenant or (is_talk(row) and not for_talk):
        return None
    expires = row.expires_at
    if not expires.tzinfo:
        expires = expires.replace(tzinfo=timezone.utc)
    return row if expires > datetime.now(timezone.utc) else None


async def discard(row: DeviceMedia) -> None:
    """Delete one upload before it expires (a recording already used)."""
    try:
        file_of(row).unlink(missing_ok=True)
    except OSError as exc:
        # The row stays, so ``delete_expired`` retries the file.
        logger.warning("could not delete device media %s: %s", row.id, exc)
        return
    async with get_async_session_maker()() as session:
        await session.execute(delete(DeviceMedia).where(DeviceMedia.id == row.id))
        await session.commit()


async def delete_expired(now: Optional[datetime] = None) -> int:
    """Remove expired files and rows."""
    now = now or datetime.now(timezone.utc)
    async with get_async_session_maker()() as session:
        rows = list(
            (
                await session.execute(
                    select(DeviceMedia).where(DeviceMedia.expires_at <= now)
                )
            ).scalars()
        )
        for row in rows:
            try:
                file_of(row).unlink(missing_ok=True)
            except OSError as exc:
                # Keep the row so the next pass retries the file.
                logger.warning("could not delete device media %s: %s", row.id, exc)
                continue
            await session.execute(delete(DeviceMedia).where(DeviceMedia.id == row.id))
        await session.commit()
    return len(rows)
