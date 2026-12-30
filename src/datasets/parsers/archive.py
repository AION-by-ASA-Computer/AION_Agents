"""Safe ZIP extraction for the ``extract_archive`` job (plan §8.3).

The child process streams entries into a staging folder under the derived
directory. Limits are enforced *during* decompression (never trusting the
declared sizes): max files, max unpacked bytes and a 100:1 compression ratio.
A limit violation, a password-protected/corrupt archive or an unsafe entry
aborts the whole archive: nothing is committed half-way.

System files (``__MACOSX/``, ``.DS_Store``, ``Thumbs.db``) and symlinks are
skipped; entry paths with ``..``/absolute paths are dropped. Nested ZIPs are
opened up to two nested levels; deeper archives stay as ``stored_only`` files.
"""

from __future__ import annotations

import os
import stat
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from src.datasets import errors as E
from src.datasets.parsers.base import (
    OFFICE_ZIP_EXTS,
    ParseError,
    extension,
    sniff_magic,
)

MAX_NESTED_LEVELS = 2
MAX_COMPRESSION_RATIO = 100.0
_SYSTEM_NAMES = {".ds_store", "thumbs.db", "desktop.ini"}
_SYSTEM_DIRS = {"__macosx"}


def _is_zip_magic(path: Path, name: str) -> bool:
    if extension(name) in OFFICE_ZIP_EXTS:
        return False
    return sniff_magic(path)[:4] in (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")


def _normalize_entry_path(raw: str) -> Optional[List[str]]:
    """Split an archive entry path into safe segments (None = unsafe/skip)."""
    name = (raw or "").replace("\\", "/")
    if not name or "\x00" in name:
        return None
    if name.startswith("/") or (len(name) > 1 and name[1] == ":"):
        return None
    segments = [s for s in name.split("/") if s not in ("", ".")]
    if not segments or any(s == ".." for s in segments):
        return None
    return segments


def _is_system(segments: List[str]) -> bool:
    if any(seg.lower() in _SYSTEM_DIRS for seg in segments):
        return True
    return segments[-1].lower() in _SYSTEM_NAMES


def _unique_rel(rel: str, taken: Set[str]) -> str:
    """Avoid overwriting a file when an archive repeats the same path."""
    if rel.lower() not in taken:
        taken.add(rel.lower())
        return rel
    p = Path(rel)
    n = 2
    while True:
        cand = str(p.with_name(f"{p.stem} ({n}){p.suffix}"))
        if cand.lower() not in taken:
            taken.add(cand.lower())
            return cand
        n += 1


class _Budget:
    """Shared limits across root and nested archives."""

    def __init__(self, max_files: int, max_unpacked_bytes: int, max_file_bytes: int):
        self.max_files = int(max_files)
        self.max_unpacked_bytes = int(max_unpacked_bytes)
        self.max_file_bytes = int(max_file_bytes)
        self.files = 0
        self.unpacked = 0

    def check_file_count(self) -> None:
        if self.files >= self.max_files:
            raise ParseError(
                E.ERR_ARCHIVE_LIMIT,
                f"archive contains more than {self.max_files} files",
            )

    def add_bytes(self, count: int) -> None:
        self.unpacked += count
        if self.unpacked > self.max_unpacked_bytes:
            raise ParseError(
                E.ERR_ARCHIVE_LIMIT,
                f"unpacked size exceeds {self.max_unpacked_bytes} bytes",
            )


def extract_zip(
    src: Path,
    out_dir: Path,
    *,
    max_files: int = 2000,
    max_unpacked_mb: int = 2048,
    max_file_mb: int = 200,
    max_nested_levels: int = MAX_NESTED_LEVELS,
) -> Dict[str, Any]:
    """Extract ``src`` into ``out_dir/extracted`` and return the manifest dict."""
    staging = out_dir / "extracted"
    if staging.exists():
        import shutil

        shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True, exist_ok=True)
    budget = _Budget(
        max_files=max_files,
        max_unpacked_bytes=max_unpacked_mb * 1024 * 1024,
        max_file_bytes=max_file_mb * 1024 * 1024,
    )
    entries: List[Dict[str, Any]] = []
    skipped: List[Dict[str, str]] = []
    taken: Set[str] = set()
    counter = {"n": 0}

    def clean_staging() -> None:
        import shutil

        shutil.rmtree(staging, ignore_errors=True)

    try:
        _extract_one(
            src,
            staging=staging,
            virtual_folder="",
            depth=0,
            budget=budget,
            entries=entries,
            skipped=skipped,
            taken=taken,
            counter=counter,
            max_nested_levels=max_nested_levels,
        )
    except ParseError:
        clean_staging()
        raise
    except zipfile.BadZipFile as exc:
        clean_staging()
        raise ParseError(E.ERR_ARCHIVE_CORRUPT, str(exc)[:300]) from exc
    except Exception as exc:  # noqa: BLE001
        clean_staging()
        raise ParseError(
            E.ERR_PARSE_FAILED, f"archive extraction failed: {exc}"
        ) from exc
    return {
        "ok": True,
        "entries": entries,
        "skipped": skipped,
        "extracted_count": len(entries),
        "skipped_count": len(skipped),
    }


def _extract_one(
    src: Path,
    *,
    staging: Path,
    virtual_folder: str,
    depth: int,
    budget: _Budget,
    entries: List[Dict[str, Any]],
    skipped: List[Dict[str, str]],
    taken: Set[str],
    counter: Dict[str, int],
    max_nested_levels: int,
) -> None:
    """Extract one ZIP file (recursively opening nested ZIPs within limits)."""
    try:
        zf = zipfile.ZipFile(src)
    except zipfile.BadZipFile as exc:
        raise ParseError(E.ERR_ARCHIVE_CORRUPT, str(exc)[:300]) from exc
    with zf:
        infos = zf.infolist()
        for info in infos:
            if info.is_dir():
                continue
            segments = _normalize_entry_path(info.filename)
            if segments is None:
                skipped.append({"path": info.filename[:300], "reason": "unsafe_path"})
                continue
            if _is_system(segments):
                skipped.append({"path": info.filename[:300], "reason": "system_file"})
                continue
            mode = (info.external_attr >> 16) & 0o170000
            if mode == stat.S_IFLNK:
                skipped.append({"path": info.filename[:300], "reason": "symlink"})
                continue
            if info.flag_bits & 0x1:
                raise ParseError(
                    E.ERR_ARCHIVE_PASSWORD, "archive is password protected"
                )
            # Python's zipfile decompresses bzip2/lzma entries without a
            # bounded max_length (a 600-byte bzip2 bomb can allocate GBs in
            # the API process); only stored and deflate are accepted.
            if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                raise ParseError(
                    E.ERR_ARCHIVE_LIMIT,
                    f"unsupported compression method {info.compress_type}",
                )
            budget.check_file_count()
            counter["n"] += 1
            target_rel = _unique_rel(
                f"entry_{counter['n']:05d}{Path(segments[-1]).suffix[:16]}", taken
            )
            target = staging / target_rel
            target.parent.mkdir(parents=True, exist_ok=True)
            actual = 0
            try:
                with zf.open(info) as read_fh, open(target, "wb") as write_fh:
                    while True:
                        chunk = read_fh.read(64 * 1024)
                        if not chunk:
                            break
                        actual += len(chunk)
                        if actual > budget.max_file_bytes:
                            raise ParseError(
                                E.ERR_ARCHIVE_LIMIT,
                                f"file {segments[-1]} exceeds {budget.max_file_bytes} bytes",
                            )
                        budget.add_bytes(len(chunk))
                        write_fh.write(chunk)
            except ParseError:
                raise
            except RuntimeError as exc:
                msg = str(exc).lower()
                if "password" in msg or "encrypted" in msg:
                    raise ParseError(
                        E.ERR_ARCHIVE_PASSWORD, "archive is password protected"
                    ) from exc
                raise ParseError(E.ERR_ARCHIVE_CORRUPT, str(exc)[:300]) from exc
            except zipfile.BadZipFile as exc:
                raise ParseError(E.ERR_ARCHIVE_CORRUPT, str(exc)[:300]) from exc
            finally:
                if target.exists() and target.stat().st_size == 0:
                    # Empty files are still valid uploads (will be stored_only);
                    # keep them unless the extraction failed later.
                    pass
            if actual and info.compress_size > 0 and actual > 1024:
                ratio = actual / float(info.compress_size)
                if ratio > MAX_COMPRESSION_RATIO:
                    raise ParseError(
                        E.ERR_ARCHIVE_LIMIT,
                        f"compression ratio {ratio:.0f}:1 exceeds {MAX_COMPRESSION_RATIO:.0f}:1",
                    )
            entry_name = segments[-1]
            entry_folder = "/".join(p for p in [virtual_folder, *segments[:-1]] if p)
            # Nested ZIP: open it if within the nesting limit, else keep as file.
            if _is_zip_magic(target, entry_name):
                if depth < max_nested_levels:
                    nested_folder = "/".join(
                        p
                        for p in [entry_folder, Path(entry_name).stem or "archive"]
                        if p
                    )
                    _extract_one(
                        target,
                        staging=staging,
                        virtual_folder=nested_folder,
                        depth=depth + 1,
                        budget=budget,
                        entries=entries,
                        skipped=skipped,
                        taken=taken,
                        counter=counter,
                        max_nested_levels=max_nested_levels,
                    )
                    target.unlink(missing_ok=True)
                    # The nested archive itself is not a document; its
                    # children are counted individually.
                    continue
                # Too deep: keep as a stored-only document (decided by caller).
                entries.append(
                    {
                        "name": entry_name,
                        "folder": entry_folder,
                        "path": f"extracted/{target_rel}",
                        "size": actual,
                        "stored_only": True,
                    }
                )
                budget.files += 1
                continue
            entries.append(
                {
                    "name": entry_name,
                    "folder": entry_folder,
                    "path": f"extracted/{target_rel}",
                    "size": actual,
                    "stored_only": False,
                }
            )
            budget.files += 1
