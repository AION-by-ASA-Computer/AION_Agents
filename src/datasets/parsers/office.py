"""Office documents converted to PDF with LibreOffice (plan D9/§9).

DOC, DOCX, PPT, PPTX, ODT, ODP and RTF become a ``normalized.pdf`` in the
document's derived folder and are parsed page by page like a PDF, so page
numbers in citations match the real layout. Each conversion runs with its own
temporary LibreOffice user profile (no concurrent-profile clashes, no macros,
no network). PPTX speaker notes are appended to the matching slide page.
"""

from __future__ import annotations

import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import zipfile
from pathlib import Path
from typing import Callable, Dict, Optional
from xml.etree import ElementTree

from src.datasets import errors as E
from src.datasets.parsers.base import ParseOutcome, ParseError
from src.tools.office_convert import find_soffice

PARSER_NAME = "office_pdf"
PARSER_VERSION = "1"
_A_T = "{http://schemas.openxmlformats.org/drawingml/2006/main}t"
_XML_NS_LOCK = threading.Lock()
_UNSHARE_OK: Optional[bool] = None


def _env_int(name: str, default: int) -> int:
    try:
        return max(1, int((os.getenv(name) or "").strip() or default))
    except ValueError:
        return default


def _office_zip_limits() -> tuple[int, int]:
    max_mb = _env_int("AION_DATASET_OFFICE_MAX_UNPACKED_MB", 256)
    max_entries = _env_int("AION_DATASET_OFFICE_MAX_ENTRIES", 4096)
    return max_mb * 1024 * 1024, max_entries


def _can_unshare_network() -> bool:
    global _UNSHARE_OK
    if _UNSHARE_OK is not None:
        return _UNSHARE_OK
    unshare = shutil.which("unshare")
    if not unshare:
        _UNSHARE_OK = False
        return False
    try:
        probe = subprocess.run(
            [unshare, "-n", "--", "true"],
            capture_output=True,
            timeout=5,
            check=False,
        )
        _UNSHARE_OK = probe.returncode == 0
    except Exception:  # noqa: BLE001
        _UNSHARE_OK = False
    return _UNSHARE_OK


def _network_isolated_command(cmd: list[str], work_dir: Path) -> list[str]:
    """Wrap LibreOffice so untrusted documents cannot reach the network."""
    if sys.platform == "darwin" and Path("/usr/bin/sandbox-exec").is_file():
        profile = work_dir / "no-network.sb"
        profile.write_text(
            "(version 1)\n(allow default)\n(deny network-outbound)\n",
            encoding="utf-8",
        )
        return ["/usr/bin/sandbox-exec", "-f", str(profile), *cmd]
    if _can_unshare_network():
        return ["unshare", "-n", "--", *cmd]
    return cmd


def _isolated_office_env(profile: str) -> Dict[str, str]:
    env = dict(os.environ)
    env["HOME"] = profile
    env.setdefault("SAL_USE_VCLPLUGIN", "svp")
    # Never bypass the dead proxy for localhost/private hosts: LibreOffice
    # follows the proxy env vars for external images/links in all formats.
    for key in (
        "http_proxy",
        "https_proxy",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "all_proxy",
        "ftp_proxy",
    ):
        env[key] = "http://127.0.0.1:9"
    env["no_proxy"] = ""
    env["NO_PROXY"] = ""
    return env


def _timeout_sec() -> float:
    try:
        return max(10.0, float(os.getenv("AION_DATASET_OFFICE_TIMEOUT_SEC", "180")))
    except ValueError:
        return 180.0


def libreoffice_convert(
    src: Path, target: str, out_dir: Path, *, timeout: Optional[float] = None
) -> Path:
    """Convert ``src`` to ``target`` (``pdf``/``xlsx``) in ``out_dir``.

    Uses a private profile directory per conversion so parallel parsers never
    share the single-instance LibreOffice lock. Returns the produced file.
    """
    soffice = find_soffice()
    if not soffice:
        raise ParseError(
            "office_unavailable",
            "LibreOffice (soffice) is not installed on the backend host",
        )
    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="aion-ds-lo-") as profile:
        profile_uri = Path(profile).as_uri()
        cmd = [
            soffice,
            f"-env:UserInstallation={profile_uri}",
            "--headless",
            "--norestore",
            "--nolockcheck",
            "--nodefault",
            "--nofirststartwizard",
            "--invisible",
            "--convert-to",
            target,
            "--outdir",
            str(out_dir),
            str(src),
        ]
        env = _isolated_office_env(profile)
        cmd = _network_isolated_command(cmd, Path(profile))
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout or _timeout_sec(),
                check=False,
                env=env,
            )
        except subprocess.TimeoutExpired as exc:
            raise ParseError(
                "office_timeout", "LibreOffice conversion timed out"
            ) from exc
        except OSError as exc:
            raise ParseError("office_conversion_failed", str(exc)[:200]) from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[:300]
        raise ParseError(
            "office_conversion_failed",
            detail or f"soffice exit {proc.returncode}",
        )
    produced = sorted(out_dir.glob(f"*.{target}"))
    if not produced:
        raise ParseError("office_conversion_failed", "LibreOffice produced no output")
    return produced[0]


def _pptx_notes(path: Path) -> Dict[int, str]:
    """``{slide_page_no: speaker notes text}`` from a PPTX archive."""
    notes: Dict[int, str] = {}
    try:
        with zipfile.ZipFile(path) as zf:
            names = set(zf.namelist())
            slides = sorted(
                (n for n in names if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
                key=lambda n: int(re.findall(r"\d+", n)[-1]),
            )
            for idx, slide_name in enumerate(slides, start=1):
                num = re.findall(r"\d+", slide_name)[-1]
                rel_name = f"ppt/slides/_rels/slide{num}.xml.rels"
                if rel_name not in names:
                    continue
                rel_root = ElementTree.fromstring(zf.read(rel_name))
                for rel in rel_root:
                    target = rel.attrib.get("Target") or ""
                    if "notesSlide" not in target:
                        continue
                    notes_path = "ppt/notesSlides/" + Path(target).name
                    if notes_path not in names:
                        continue
                    root = ElementTree.fromstring(zf.read(notes_path))
                    texts = [
                        (el.text or "").strip()
                        for el in root.iter(_A_T)
                        if (el.text or "").strip()
                    ]
                    if texts:
                        notes[idx] = "\n".join(texts)
                    break
    except Exception:  # noqa: BLE001 - notes are best effort
        return {}
    return notes


_OFFICE_XML_SUFFIXES = {
    ".docx",
    ".docm",
    ".xlsx",
    ".xlsm",
    ".pptx",
    ".pptm",
    ".odt",
    ".ods",
    ".odp",
    ".odg",
}


def _rewrite_xml(data: bytes, mutate: Callable[[ElementTree.Element], bool]) -> bytes:
    """Rewrite XML preserving its namespace prefixes (ElementTree would emit ns0)."""
    try:
        namespaces = [
            ns
            for _event, ns in ElementTree.iterparse(
                io.BytesIO(data), events=("start-ns",)
            )
        ]
        with _XML_NS_LOCK:
            for prefix, uri in namespaces:
                try:
                    ElementTree.register_namespace(prefix, uri)
                except ValueError:
                    pass
            root = ElementTree.fromstring(data)
            if not mutate(root):
                return data
            return ElementTree.tostring(root, encoding="utf-8", xml_declaration=True)
    except ElementTree.ParseError:
        return data


def _strip_external_rels(data: bytes) -> bytes:
    """Remove external Relationship targets from an OOXML/ODF .rels part."""

    def mutate(root: ElementTree.Element) -> bool:
        changed = False
        for parent in root.iter():
            for child in list(parent):
                if child.tag.rsplit("}", 1)[-1] != "Relationship":
                    continue
                target = (child.attrib.get("Target") or "").strip().lower()
                if child.attrib.get(
                    "TargetMode", ""
                ).lower() == "external" or target.startswith(
                    ("http://", "https://", "ftp://", "file://", "//")
                ):
                    parent.remove(child)
                    changed = True
        return changed

    return _rewrite_xml(data, mutate)


def _strip_external_xml_attrs(data: bytes) -> bytes:
    """Drop external xlink:href/src/HTTP references from ODF XML parts."""

    def mutate(root: ElementTree.Element) -> bool:
        changed = False
        for elem in root.iter():
            for attr, value in list(elem.attrib.items()):
                local = attr.rsplit("}", 1)[-1].lower()
                v = (value or "").strip().lower()
                if local in ("href", "src", "target") and v.startswith(
                    ("http://", "https://", "ftp://", "file://", "//")
                ):
                    del elem.attrib[attr]
                    changed = True
        return changed

    return _rewrite_xml(data, mutate)


def _read_zip_entry_bounded(
    zf: zipfile.ZipFile, item: zipfile.ZipInfo, max_bytes: int
) -> bytes:
    if item.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        raise ParseError(
            "office_conversion_failed",
            "unsupported compression in Office document",
        )
    if item.file_size > max_bytes:
        raise ParseError(
            "office_conversion_failed",
            f"Office document entry exceeds {max_bytes} bytes",
        )
    chunks: list[bytes] = []
    read = 0
    with zf.open(item) as fh:
        while True:
            chunk = fh.read(min(64 * 1024, max_bytes - read + 1))
            if not chunk:
                break
            read += len(chunk)
            if read > max_bytes:
                raise ParseError(
                    "office_conversion_failed",
                    f"Office document entry exceeds {max_bytes} bytes",
                )
            chunks.append(chunk)
    return b"".join(chunks)


def _sanitize_office_source(src: Path, work_dir: Path) -> Path:
    """Copy an OOXML/ODF file without external links before LibreOffice.

    Detects containers by ZIP magic, not extension, so a renamed .dotx/.docm
    is sanitized too. Any archive that cannot be safely rewritten (bad CRC,
    unsupported compression) fails closed instead of falling back to the
    original file, because LibreOffice would otherwise fetch remote resources.
    Reads every entry with an explicit uncompressed-byte limit (zip bombs).
    """
    if not zipfile.is_zipfile(src):
        return src
    work_dir.mkdir(parents=True, exist_ok=True)
    safe = work_dir / f"sanitized{src.suffix.lower() or '.bin'}"
    max_total, max_entries = _office_zip_limits()
    try:
        with (
            zipfile.ZipFile(src) as zin,
            zipfile.ZipFile(safe, "w", compression=zipfile.ZIP_DEFLATED) as zout,
        ):
            infos = zin.infolist()
            if len(infos) > max_entries:
                raise ParseError(
                    "office_conversion_failed",
                    f"too many entries in Office document (max {max_entries})",
                )
            total = 0
            for item in infos:
                if item.compress_type not in (
                    zipfile.ZIP_STORED,
                    zipfile.ZIP_DEFLATED,
                ):
                    raise ParseError(
                        "office_conversion_failed",
                        "unsupported compression in Office document",
                    )
                if item.is_dir():
                    continue
                remaining = max_total - total
                if remaining <= 0:
                    raise ParseError(
                        "office_conversion_failed",
                        f"Office document expands beyond {max_total} bytes",
                    )
                # Reject declared zip bombs before decompressing anything.
                if (
                    item.file_size > 64 * 1024 * 1024
                    and item.compress_size > 0
                    and item.file_size / float(item.compress_size) > 200
                ):
                    raise ParseError(
                        "office_conversion_failed",
                        "suspicious compression ratio in Office document",
                    )
                try:
                    data = _read_zip_entry_bounded(zin, item, remaining)
                except ParseError:
                    raise
                except Exception:  # noqa: BLE001 - CRC error / corrupt entry
                    # Drop corrupt parts (including .rels/content.xml): the
                    # sanitized copy keeps no path to external resources.
                    continue
                total += len(data)
                if total > max_total:
                    raise ParseError(
                        "office_conversion_failed",
                        f"Office document expands beyond {max_total} bytes",
                    )
                low = item.filename.lower()
                if low.endswith(".rels"):
                    data = _strip_external_rels(data)
                elif low in ("content.xml", "styles.xml", "settings.xml", "meta.xml"):
                    data = _strip_external_xml_attrs(data)
                zout.writestr(item, data)
        if not safe.is_file() or safe.stat().st_size == 0:
            raise ParseError("office_conversion_failed", "empty sanitized document")
        return safe
    except ParseError:
        raise
    except Exception as exc:  # noqa: BLE001 - fail closed
        raise ParseError(
            "office_conversion_failed",
            f"unsafe Office archive: {type(exc).__name__}",
        ) from exc


def _maybe_misnamed_docx(path: Path, filename: str) -> Path:
    """A .doc that is actually an OpenXML zip: parse the DOCX directly."""
    if Path(filename).suffix.lower() != ".doc":
        return path
    try:
        with open(path, "rb") as fh:
            if fh.read(4) != b"PK\x03\x04":
                return path
    except OSError:
        return path
    tmp = Path(tempfile.mkdtemp(prefix="aion-ds-docx-")) / "document.docx"
    shutil.copy2(path, tmp)
    return tmp


def parse(
    path: Path,
    *,
    filename: str,
    out_dir: Optional[Path] = None,
    language: str = "it",
    max_pages: int = 3000,
    progress: Optional[Callable[[int, int], None]] = None,
    resume: bool = False,
) -> ParseOutcome:
    from src.datasets.parsers import pdf as pdf_parser

    work = Path(tempfile.mkdtemp(prefix="aion-ds-office-"))
    docx_copy: Optional[Path] = None
    try:
        src = path
        if Path(filename or path.name).suffix.lower() == ".doc":
            src = _maybe_misnamed_docx(path, filename or path.name)
            if src != path:
                docx_copy = src
        conversion_src = _sanitize_office_source(src, work)
        converted = libreoffice_convert(conversion_src, "pdf", work)
        normalized: Optional[Path] = None
        if out_dir is not None:
            out_dir.mkdir(parents=True, exist_ok=True)
            normalized = out_dir / "normalized.pdf"
            shutil.copy2(converted, normalized)
        outcome = pdf_parser.parse(
            converted,
            filename=Path(filename).with_suffix(".pdf").name,
            out_dir=out_dir,
            language=language,
            max_pages=max_pages,
            progress=progress,
            resume=resume,
        )
        if zipfile.is_zipfile(conversion_src):
            notes = _pptx_notes(conversion_src)
            if notes:
                for page in outcome.pages:
                    note = notes.get(page.page_no)
                    if note:
                        page.text = (page.text or "") + f"\n\n[Note relatore]\n{note}"
        outcome.parser = PARSER_NAME
        outcome.parser_version = PARSER_VERSION
        outcome.normalized_pdf = normalized is not None
        return outcome
    finally:
        shutil.rmtree(work, ignore_errors=True)
        if docx_copy is not None:
            shutil.rmtree(docx_copy.parent, ignore_errors=True)
