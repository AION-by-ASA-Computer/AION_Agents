"""Streaming AES-256-GCM encryption for portable pre-upgrade archives.

The legacy ``--output`` archive contains the database, ``.env`` and sessions,
so it is always encrypted at rest. The format is deliberately small and
versioned:

    magic(8) | salt(16) | nonce_prefix(8) | chunk_size(4) | plaintext_size(8)
    followed by fixed-size AES-GCM chunks (each nonce = nonce_prefix + index)

The key is derived from a password with PBKDF2-HMAC-SHA256.
"""

from __future__ import annotations

import os
import secrets
import struct
from pathlib import Path
from typing import Mapping, Optional

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

MAGIC = b"AIONBAK1"
HEADER = struct.Struct(">8s16s8sIQ")
CHUNK_SIZE = 4 * 1024 * 1024
KDF_ITERATIONS = 200_000
TAG_SIZE = 16

ARCHIVE_PASSWORD_KEYS = (
    "AION_BACKUP_ARCHIVE_PASSWORD",
    "AION_BACKUP_REPO_PASSWORD",
    "AION_CREDENTIAL_ENCRYPTION_KEY",
)


class ArchiveCryptoError(RuntimeError):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = code
        self.detail = detail


def fallback_key_file() -> Path:
    from .config import backups_dir

    return backups_dir() / ".archive.key"


def _read_or_create_fallback_key(*, create: bool) -> str:
    path = fallback_key_file()
    try:
        existing = path.read_text(encoding="utf-8").strip()
    except OSError:
        existing = ""
    if existing:
        return existing
    if not create:
        raise ArchiveCryptoError(
            "archive_encryption_key_missing",
            "set AION_BACKUP_ARCHIVE_PASSWORD or provide the archive key file",
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    key = secrets.token_hex(32)
    tmp = path.with_suffix(".key.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(key + "\n")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)
    return key


def resolve_archive_password(
    env: Optional[Mapping[str, str]] = None, *, create: bool = False
) -> str:
    source = env if env is not None else os.environ
    for key in ARCHIVE_PASSWORD_KEYS:
        value = source.get(key)
        if value:
            return str(value)
    if create:
        return _read_or_create_fallback_key(create=True)
    return _read_or_create_fallback_key(create=False)


def _derive_key(password: str, salt: bytes) -> bytes:
    if not password:
        raise ArchiveCryptoError("archive_encryption_key_missing")
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=KDF_ITERATIONS,
    )
    return kdf.derive(password.encode("utf-8"))


def is_encrypted_file(path: Path) -> bool:
    try:
        with path.open("rb") as fh:
            return fh.read(len(MAGIC)) == MAGIC
    except OSError:
        return False


def encrypt_file(src: Path, dest: Path, password: str) -> None:
    size = src.stat().st_size
    salt = os.urandom(16)
    nonce_prefix = os.urandom(8)
    chunk_size = CHUNK_SIZE
    header = HEADER.pack(MAGIC, salt, nonce_prefix, chunk_size, size)
    aes = AESGCM(_derive_key(password, salt))

    dest.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "wb") as out, src.open("rb") as fin:
            out.write(header)
            remaining = size
            index = 0
            while remaining > 0:
                chunk = fin.read(min(chunk_size, remaining))
                if not chunk:
                    raise ArchiveCryptoError("archive_read_failed", str(src))
                counter = index.to_bytes(4, "big")
                nonce = nonce_prefix + counter
                aad = header + counter
                out.write(aes.encrypt(nonce, chunk, aad))
                remaining -= len(chunk)
                index += 1
    except Exception:
        try:
            dest.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def decrypt_file(src: Path, dest: Path, password: str) -> None:
    try:
        with src.open("rb") as fin:
            header = fin.read(HEADER.size)
            if len(header) != HEADER.size:
                raise ArchiveCryptoError("archive_corrupt", "short header")
            magic, salt, nonce_prefix, chunk_size, plaintext_size = HEADER.unpack(
                header
            )
            if magic != MAGIC:
                raise ArchiveCryptoError("archive_corrupt", "bad magic")
            if chunk_size <= 0 or chunk_size > 64 * 1024 * 1024:
                raise ArchiveCryptoError("archive_corrupt", "bad chunk size")
            aes = AESGCM(_derive_key(password, salt))
            dest.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                with os.fdopen(fd, "wb") as out:
                    remaining = plaintext_size
                    index = 0
                    while remaining > 0:
                        expected = min(chunk_size, remaining)
                        blob = fin.read(expected + TAG_SIZE)
                        if len(blob) != expected + TAG_SIZE:
                            raise ArchiveCryptoError(
                                "archive_corrupt", "truncated ciphertext"
                            )
                        counter = index.to_bytes(4, "big")
                        nonce = nonce_prefix + counter
                        aad = header + counter
                        try:
                            chunk = aes.decrypt(nonce, blob, aad)
                        except InvalidTag as exc:
                            raise ArchiveCryptoError(
                                "archive_decrypt_failed",
                                "wrong password or corrupted archive",
                            ) from exc
                        if len(chunk) != expected:
                            raise ArchiveCryptoError(
                                "archive_corrupt", "unexpected chunk length"
                            )
                        out.write(chunk)
                        remaining -= len(chunk)
                        index += 1
                    if fin.read(1):
                        raise ArchiveCryptoError(
                            "archive_corrupt", "trailing data after payload"
                        )
            except Exception:
                try:
                    dest.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
    except OSError as exc:
        raise ArchiveCryptoError("archive_read_failed", str(exc)) from exc
