"""Filesystem layout and safe IO of datasets (plan §7).

Everything is stored by IDs, never by user-chosen names::

    data/datasets/<dataset_id>/
      files/<document_id>/<stored_name>      original
      derived/<document_id>/v<version>/
        normalized.pdf                       only converted formats
        pages/p0001.md                       extracted page text
        manifest.json
      tmp/                                   in-progress uploads

Uploads are streamed into ``tmp/`` with SHA-256 and size checks, then moved
atomically into ``files/``. No path here is ever mounted in the session
sandbox. Renaming / moving a document only changes the DB (folder_path).
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import unicodedata
from pathlib import Path
from typing import AsyncIterable, Awaitable, Callable, Iterable, Optional, Tuple

_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_FORBIDDEN_FOLDER_SEGMENTS = ("", ".", "..")
MAX_FOLDER_PATH = 1024


class StorageError(ValueError):
    """Invalid path / upload limit exceeded. ``code`` is stable."""

    def __init__(self, code: str, status: int = 400, **details: object):
        super().__init__(code)
        self.code = code
        self.status = status
        self.details = dict(details)


def datasets_root() -> Path:
    """``<data>/datasets`` (resolved through the single data-dir helper)."""
    from src.session_workspace import data_root

    return data_root() / "datasets"


def _check_id(value: str, label: str) -> str:
    if not value or not _SAFE_ID_RE.match(value):
        raise ValueError(f"invalid {label}")
    return value


def dataset_dir(dataset_id: str) -> Path:
    """Root folder of a dataset (created on demand by callers)."""
    return datasets_root() / _check_id(dataset_id, "dataset_id")


def files_dir(dataset_id: str, document_id: str) -> Path:
    return dataset_dir(dataset_id) / "files" / _check_id(document_id, "document_id")


def original_path(dataset_id: str, document_id: str, stored_name: str) -> Path:
    safe = sanitize_stored_name(stored_name)
    return files_dir(dataset_id, document_id) / safe


def derived_dir(dataset_id: str, document_id: str, version: int = 1) -> Path:
    v = int(version)
    if v < 1:
        raise ValueError("invalid version")
    return (
        dataset_dir(dataset_id)
        / "derived"
        / _check_id(document_id, "document_id")
        / f"v{v}"
    )


def pages_dir(dataset_id: str, document_id: str, version: int = 1) -> Path:
    return derived_dir(dataset_id, document_id, version) / "pages"


def page_path(
    dataset_id: str, document_id: str, page_no: int, version: int = 1
) -> Path:
    n = int(page_no)
    if n < 1:
        raise ValueError("invalid page number")
    return pages_dir(dataset_id, document_id, version) / f"p{n:04d}.md"


def manifest_path(dataset_id: str, document_id: str, version: int = 1) -> Path:
    return derived_dir(dataset_id, document_id, version) / "manifest.json"


def normalized_pdf_path(dataset_id: str, document_id: str, version: int = 1) -> Path:
    return derived_dir(dataset_id, document_id, version) / "normalized.pdf"


def preview_pdf_path(
    dataset_id: str,
    document_id: str,
    original_name: str,
    stored_name: str,
    mime: Optional[str] = None,
    version: int = 1,
) -> Optional[Path]:
    """PDF to show in the read-only chat viewer, if one exists.

    PDFs use the original file; Office/RTF documents use the ``normalized.pdf``
    produced by the parser. Other formats return ``None`` so the UI falls back
    to the extracted page text.
    """
    ext = Path(original_name or "").suffix.lower()
    kind = (mime or "").lower()
    if ext == ".pdf" or kind == "application/pdf":
        original = original_path(dataset_id, document_id, stored_name)
        return original if original.is_file() else None
    normalized = normalized_pdf_path(dataset_id, document_id, version)
    return normalized if normalized.is_file() else None


def tmp_dir(dataset_id: str) -> Path:
    d = dataset_dir(dataset_id) / "tmp"
    d.mkdir(parents=True, exist_ok=True)
    return d


def sanitize_stored_name(name: str) -> str:
    """Filesystem-safe name (ASCII ``[A-Za-z0-9._-]``, no traversal)."""
    path = Path((name or "document").replace("\\", "/")).name
    stem = _SAFE_NAME_RE.sub("_", Path(path).stem).strip("._-")[:120] or "document"
    ext = _SAFE_NAME_RE.sub("", Path(path).suffix.lower())[:16]
    if ext in (".", ".."):
        ext = ""
    return f"{stem}{ext}"


def sanitize_folder_path(folder_path: Optional[str]) -> str:
    """Normalize a virtual folder path (``""`` = root).

    Keeps user-readable Unicode names because the folder is only a DB value,
    never a disk path, but rejects traversal/absolute paths and collapses
    empty segments. Raises ``StorageError`` (``invalid_folder_path``).
    """
    raw = unicodedata.normalize("NFC", (folder_path or "").replace("\\", "/"))
    raw = raw.replace("\x00", "").strip()
    if not raw or raw in (".", "/"):
        return ""
    if raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        raise StorageError("invalid_folder_path")
    parts = [p.strip() for p in raw.split("/") if p.strip()]
    clean: list[str] = []
    for part in parts:
        if part in _FORBIDDEN_FOLDER_SEGMENTS or ".." == part:
            raise StorageError("invalid_folder_path")
        if any(ord(c) < 32 for c in part):
            raise StorageError("invalid_folder_path")
        clean.append(part[:200])
    if not clean:
        return ""
    out = "/".join(clean)
    if len(out) > MAX_FOLDER_PATH:
        raise StorageError("invalid_folder_path")
    return out


def join_folder(folder_path: str, name: str) -> str:
    """Virtual path of ``name`` inside ``folder_path``."""
    clean = sanitize_folder_path(folder_path)
    return f"{clean}/{name}" if clean else name


def display_name(original: str) -> str:
    """Readable original name stored in the DB (path components removed)."""
    base = Path((original or "document").replace("\\", "/")).name
    base = base.replace("\r", " ").replace("\n", " ").strip()[:400]
    return base or "document"


def unique_display_name(
    original: str, folder: str, taken: set[str], *, on_conflict: str = "rename"
) -> str:
    """Name for a new document in ``folder``.

    ``on_conflict='replace'`` keeps the existing name (caller replaces the
    row); ``rename`` appends ``(2)``, ``(3)``… like the old uploader, comparing
    names case-insensitively within the same folder.
    """
    base = display_name(original)
    key = lambda n: f"{folder}/{n}".lower()  # noqa: E731
    if key(base) not in taken:
        return base
    if on_conflict == "replace":
        return base
    p = Path(base)
    n = 2
    while key(f"{p.stem} ({n}){p.suffix}") in taken:
        n += 1
    return f"{p.stem} ({n}){p.suffix}"


async def stream_to_tmp(
    dataset_id: str,
    chunks: Iterable[bytes] | "AsyncIterable[bytes]",
    *,
    max_bytes: int,
) -> Tuple[Path, str, int]:
    """Write upload bytes into ``tmp/`` computing SHA-256 and enforcing size.

    Returns ``(tmp_path, sha256, size)``. Raises ``StorageError`` with
    ``file_too_large`` (status 413) as soon as the limit is crossed; the
    partial temp file is removed. The caller moves it with ``commit_file``.
    """
    d = tmp_dir(dataset_id)
    name = f"{os.urandom(12).hex()}.part"
    tmp = d / name
    digest = hashlib.sha256()
    size = 0
    try:
        with tmp.open("wb") as fh:
            if hasattr(chunks, "__aiter__"):
                async for chunk in chunks:  # type: ignore[union-attr]
                    if not chunk:
                        continue
                    size += len(chunk)
                    if size > max_bytes:
                        raise StorageError("file_too_large", 413, limit=max_bytes)
                    digest.update(chunk)
                    fh.write(chunk)
            else:
                for chunk in chunks:  # type: ignore[union-attr]
                    if not chunk:
                        continue
                    size += len(chunk)
                    if size > max_bytes:
                        raise StorageError("file_too_large", 413, limit=max_bytes)
                    digest.update(chunk)
                    fh.write(chunk)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    return tmp, digest.hexdigest(), size


async def upload_chunks(upload, chunk_size: int = 1024 * 1024):
    """Yield chunks from a FastAPI ``UploadFile`` without loading it in memory."""
    while True:
        chunk = await upload.read(chunk_size)
        if not chunk:
            break
        yield chunk


def commit_file(dataset_id: str, document_id: str, stored_name: str, tmp: Path) -> Path:
    """Atomically move a completed upload from ``tmp/`` to ``files/``."""
    target = original_path(dataset_id, document_id, stored_name)
    target.parent.mkdir(parents=True, exist_ok=True)
    os.replace(tmp, target)
    return target


def write_derived_json(
    dataset_id: str, document_id: str, version: int, payload: str
) -> Path:
    """Write ``manifest.json`` of a derived folder (created if missing)."""
    path = manifest_path(dataset_id, document_id, version)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(payload, encoding="utf-8")
    os.replace(tmp, path)
    return path


def delete_document_files(dataset_id: str, document_id: str) -> None:
    """Remove original and every derived version of a deleted document."""
    cleanup_quietly(files_dir(dataset_id, document_id))
    cleanup_quietly(
        dataset_dir(dataset_id) / "derived" / _check_id(document_id, "document_id")
    )


def delete_document_version_derived(
    dataset_id: str, document_id: str, version: int
) -> None:
    """Remove the extracted pages of one version (replace / re-parse)."""
    cleanup_quietly(derived_dir(dataset_id, document_id, version))


def delete_dataset_dir(dataset_id: str) -> None:
    """Remove every file of a dataset (used after DB rows are deleted)."""
    cleanup_quietly(dataset_dir(dataset_id))


def cleanup_quietly(path: Path) -> None:
    try:
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
        elif path.exists():
            path.unlink(missing_ok=True)
    except OSError:
        pass


def dir_size_bytes(path: Path) -> int:
    """Total size of files under ``path`` (0 when missing)."""
    if not path.exists():
        return 0
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return total


def dataset_data_bytes(dataset_id: str) -> int:
    """Actual disk usage of a dataset (files + derived), for limits/UI."""
    root = dataset_dir(dataset_id)
    return dir_size_bytes(root / "files") + dir_size_bytes(root / "derived")


def is_safe_folder(folder_path: str) -> bool:
    try:
        sanitize_folder_path(folder_path)
        return True
    except StorageError:
        return False
