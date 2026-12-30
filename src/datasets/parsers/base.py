"""Shared parser contracts, magic-byte type detection and OCR helpers.

Every parser returns a ``ParseOutcome`` with page metadata/text; the child
process writes page files and the manifest. Types are detected from magic
bytes (plan §9); extensions are only a hint for ambiguous containers
(legacy Office, MSG, plain text formats).
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.datasets import errors as E

logger = logging.getLogger("aion.datasets.parsers")

MIN_TEXT_CHARS = 60
OCR_DPI = 150
PART_CHARS = 8000

# File extensions whose content is a ZIP container but must NOT be opened as
# an archive (plan §8.3: DOCX/XLSX/PPTX/ODF are technically ZIPs).
OFFICE_ZIP_EXTS = {
    "docx",
    "xlsx",
    "pptx",
    "odt",
    "ods",
    "odp",
    "odg",
    "odf",
    "epub",
    "jar",
    "apk",
    "vsdx",
}
OFFICE_TO_PDF_EXTS = {
    "doc",
    "docx",
    "ppt",
    "pptx",
    "odt",
    "odp",
    "rtf",
    "dot",
    "dotx",
    "pot",
    "potx",
}
SPREADSHEET_EXTS = {"xlsx", "xls", "ods", "csv", "tsv"}
TEXT_EXTS = {
    "txt",
    "md",
    "markdown",
    "json",
    "yaml",
    "yml",
    "xml",
    "csv",
    "tsv",
    "py",
    "js",
    "ts",
    "tsx",
    "jsx",
    "java",
    "c",
    "h",
    "cpp",
    "hpp",
    "cs",
    "go",
    "rs",
    "rb",
    "php",
    "sh",
    "bash",
    "zsh",
    "sql",
    "html",
    "htm",
    "css",
    "scss",
    "toml",
    "ini",
    "cfg",
    "conf",
    "log",
    "rst",
    "tex",
}
HTML_EXTS = {"html", "htm", "xhtml"}
IMAGE_EXTS = {"png", "jpg", "jpeg", "tiff", "tif", "webp", "bmp"}
AUDIO_EXTS = {
    "mp3",
    "wav",
    "ogg",
    "opus",
    "flac",
    "m4a",
    "aac",
    "wma",
    "amr",
    "mp4",
    "mkv",
    "webm",
    "mov",
    "avi",
    "m4v",
    "mpeg",
    "mpg",
    "3gp",
}
EMAIL_EXTS = {"eml", "msg"}
ARCHIVE_EXTS = {"zip"}


class ParseError(RuntimeError):
    """Permanent parse failure with a stable error code."""

    def __init__(self, code: str, message: Optional[str] = None):
        super().__init__(message or code)
        self.code = code
        self.message = message or code


@dataclass
class ParsedPage:
    """Text and citation metadata of one page/part."""

    page_no: int
    text: str = ""
    kind: str = "text"
    status: str = "ok"  # ok | failed | empty
    section: Optional[str] = None

    def meta(self) -> Dict[str, Any]:
        return {
            "page_no": int(self.page_no),
            "kind": self.kind,
            "status": self.status,
            "char_count": len(self.text or ""),
            "section": self.section,
        }


@dataclass
class Attachment:
    """File attached to an EML / MSG message, to become a child document."""

    name: str
    path: str  # relative to derived version folder (staging path)
    mime: Optional[str] = None


@dataclass
class ParseOutcome:
    parser: str
    pages: List[ParsedPage] = field(default_factory=list)
    status: str = "ready"  # ready | partial | failed | stored_only
    error_code: Optional[str] = None
    error_message: Optional[str] = None
    warning: Optional[str] = None
    attachments: List[Attachment] = field(default_factory=list)
    normalized_pdf: bool = False
    stored_only: bool = False
    parser_version: str = "1"

    @property
    def pages_failed(self) -> int:
        return sum(1 for p in self.pages if p.status == "failed")

    @property
    def pages_ok(self) -> int:
        return sum(1 for p in self.pages if p.status == "ok" and (p.text or "").strip())

    def finalize_status(self) -> "ParseOutcome":
        """Derive the outcome status from page states (plan §8.1)."""
        if self.stored_only:
            self.status = "stored_only"
            return self
        if self.error_code and not self.pages_ok:
            self.status = "failed"
            return self
        if self.pages_failed and not self.pages_ok:
            self.status = "failed"
            if not self.error_code:
                self.error_code = E.ERR_PARSE_FAILED
            return self
        if self.pages_failed:
            self.status = "partial"
            if not self.error_code:
                self.error_code = "partial_pages"
        elif self.pages_ok:
            self.status = "ready"
        else:
            self.status = "stored_only"
            self.stored_only = True
        return self


def extension(name: str) -> str:
    return Path(name or "").suffix.lower().lstrip(".")


def sniff_magic(path: Path) -> bytes:
    try:
        with open(path, "rb") as fh:
            return fh.read(4096)
    except OSError:
        return b""


def _zip_kind(path: Path) -> str:
    """Distinguish Office/ODF ZIP containers from real archives."""
    try:
        with zipfile.ZipFile(path) as zf:
            names = set(zf.namelist())
    except Exception:  # noqa: BLE001 - corrupted zip handled by archive parser
        return "zip"
    if "word/document.xml" in names:
        return "docx"
    if "xl/workbook.xml" in names:
        return "xlsx"
    if "ppt/presentation.xml" in names:
        return "pptx"
    if "mimetype" in names:
        try:
            with zipfile.ZipFile(path) as zf:
                # Never allocate an arbitrary archive entry in the API process
                # (a ZIP can declare a huge mimetype file or use bzip2/lzma
                # whose decompressor has no bounded read in zipfile).
                info = zf.getinfo("mimetype")
                if info.compress_type not in (
                    zipfile.ZIP_STORED,
                    zipfile.ZIP_DEFLATED,
                ):
                    mime = ""
                else:
                    with zf.open(info) as fh:
                        mime = fh.read(256).decode("ascii", "ignore").strip()
        except Exception:  # noqa: BLE001
            mime = ""
        if "opendocument.text" in mime:
            return "odt"
        if "opendocument.spreadsheet" in mime:
            return "ods"
        if "opendocument.presentation" in mime:
            return "odp"
    return "zip"


def _looks_text(head: bytes) -> bool:
    if not head:
        return True
    if b"\x00" in head:
        # UTF-16 documents have NUL bytes; try decode below.
        if head.startswith((b"\xff\xfe", b"\xfe\xff")):
            return True
        return False
    try:
        head.decode("utf-8")
    except UnicodeDecodeError:
        # Still could be cp1252/latin-1 text: heuristics on control chars.
        pass
    control = sum(1 for b in head if b < 9 or 13 < b < 32)
    return control / max(1, len(head)) < 0.05


def detect_kind(path: Path, name: Optional[str] = None) -> str:
    """Detect the parser kind from magic bytes (plan §9).

    Returns one of: pdf, zip, docx, xlsx, pptx, odt, ods, odp, doc, xls,
    ppt, rtf, msg, eml, p7m, png, jpg, tiff, webp, bmp, audio, video,
    html, text, binary (stored_only).
    """
    filename = name or path.name
    ext = extension(filename) or extension(path.name)
    head = sniff_magic(path)
    if not head:
        return "binary"
    if head.startswith(b"%PDF-"):
        return "pdf"
    if head.startswith(b"PK\x03\x04") or head.startswith(b"PK\x05\x06"):
        zk = _zip_kind(path)
        if zk != "zip":
            return zk
        if ext in OFFICE_ZIP_EXTS:
            return (
                ext if ext in ("docx", "xlsx", "pptx", "odt", "ods", "odp") else "docx"
            )
        return "zip"
    if head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        # OLE2 container: legacy Office, MSG or WPS. Extension is the tie-breaker.
        if ext == "msg":
            return "msg"
        if ext in ("xls", "xlt", "xlsm"):
            return "xls"
        if ext in ("ppt", "pps", "pot"):
            return "ppt"
        if ext in ("doc", "dot", "wps"):
            return "doc"
        return "binary"
    if head.startswith(b"{\\rtf"):
        return "rtf"
    if head.startswith((b"\x89PNG\r\n\x1a\n",)):
        return "png"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if head.startswith((b"II*\x00", b"MM\x00*")):
        return "tiff"
    if head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return "webp"
    if head.startswith(b"BM"):
        return "bmp"
    if head.startswith(b"RIFF") and head[8:12] == b"WAVE":
        return "audio"
    if head.startswith(b"RIFF") and head[8:12] in (b"AVI ", b"WEBP"):
        return "video"
    if head.startswith(b"ID3") or head[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"):
        return "audio"
    if head.startswith(b"OggS"):
        return "audio"
    if head.startswith(b"fLaC"):
        return "audio"
    if len(head) >= 12 and head[4:8] == b"ftyp":
        # MP4/M4A/MOV family: video unless audio-only extension.
        if ext in ("m4a", "m4b", "m4p", "aac"):
            return "audio"
        return "video"
    if head.startswith(b"\x1aE\xdf\xa3"):  # Matroska / WebM
        return "video"
    if head.startswith(b"FLV"):
        return "video"
    if (
        head.lstrip().lower().startswith((b"<!doctype html", b"<html"))
        or ext in HTML_EXTS
    ):
        return "html"
    if ext == "p7m" or (
        head.startswith(b"-----BEGIN PKCS7-----")
        or (ext == "p7m" and head[:1] == b"\x30")
    ):
        return "p7m"
    if ext == "eml" or _looks_eml(head):
        return "eml"
    if ext in ("png", "jpg", "jpeg", "tiff", "tif", "webp", "bmp"):
        return "image"
    if ext in IMAGE_EXTS:
        return ext if ext in ("png", "jpg", "tiff", "webp", "bmp") else "jpg"
    if _looks_text(head):
        if ext in ("md", "markdown", "json", "yaml", "yml", "xml") or ext in TEXT_EXTS:
            return "text"
        # Unknown binary-ish extension but valid text content: parse as text.
        return "text"
    return "binary"


def _looks_eml(head: bytes) -> bool:
    low = head[:1024].lower()
    if b"\n\n" not in low and b"\r\n\r\n" not in low:
        return False
    markers = (
        b"\nfrom:",
        b"from:",
        b"\nsubject:",
        b"\nreceived:",
        b"\nmime-version:",
        b"\ncontent-type:",
    )
    return any(m in low for m in markers) and (
        b"\nmime-version:" in low or b"\nsubject:" in low
    )


# --- plain text decoding -------------------------------------------------------------


def decode_text_bytes(data: bytes) -> str:
    """Decode a text file with encoding detection (BOM, UTF-8, cp1252/latin-1)."""
    for bom, enc in (
        (b"\xef\xbb\xbf", "utf-8-sig"),
        (b"\xff\xfe", "utf-16"),
        (b"\xfe\xff", "utf-16"),
    ):
        if data.startswith(bom):
            return data.decode(enc, errors="replace")
    for enc in ("utf-8", "utf-8-sig", "cp1252", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def decode_text_file(path: Path, max_bytes: int = 64 * 1024 * 1024) -> str:
    with open(path, "rb") as fh:
        data = fh.read(max_bytes + 1)
    if len(data) > max_bytes:
        data = data[:max_bytes]
    return decode_text_bytes(data).replace("\x00", "")


def split_parts(text: str, size: int = PART_CHARS) -> List[str]:
    """Split text on line boundaries into parts of about ``size`` chars."""
    text = (text or "").replace("\r\n", "\n")
    if not text.strip():
        return []
    parts: List[str] = []
    buf: List[str] = []
    length = 0
    for line in text.split("\n"):
        while len(line) > size:
            if buf:
                parts.append("\n".join(buf))
                buf, length = [], 0
            parts.append(line[:size])
            line = line[size:]
        if length + len(line) + 1 > size and buf:
            parts.append("\n".join(buf))
            buf, length = [], 0
        buf.append(line)
        length += len(line) + 1
    if buf:
        parts.append("\n".join(buf))
    return [p for p in parts if p.strip()]


def split_sections(
    text: str, max_chars: int = PART_CHARS
) -> List[tuple[Optional[str], str]]:
    """Split markdown-ish text on headings / size, returning (section, part)."""
    text = (text or "").replace("\r\n", "\n")
    if not text.strip():
        return []
    sections: List[tuple[Optional[str], List[str]]] = []
    title: Optional[str] = None
    buf: List[str] = []
    length = 0

    def flush() -> None:
        nonlocal buf, length
        if buf and "".join(buf).strip():
            sections.append((title, buf))
        buf, length = [], 0

    for line in text.split("\n"):
        heading = re.match(r"^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$", line)
        if heading:
            flush()
            title = heading.group(2).strip()[:200]
        if length + len(line) + 1 > max_chars and buf:
            flush()
        buf.append(line)
        length += len(line) + 1
    flush()
    # Further split long sections preserving the section title.
    out: List[tuple[Optional[str], str]] = []
    for sec, lines in sections:
        chunk = "\n".join(lines)
        if len(chunk) <= max_chars:
            out.append((sec, chunk))
            continue
        for piece in split_parts(chunk, max_chars):
            out.append((sec, piece))
    return out


# --- OCR -----------------------------------------------------------------------------


class OcrUnavailable(RuntimeError):
    def __init__(self, code: str = E.ERR_OCR_NOT_CONFIGURED):
        super().__init__(code)
        self.code = code


class OcrError(RuntimeError):
    def __init__(self, message: str, code: str = E.ERR_OCR_FAILED):
        super().__init__(message)
        self.code = code


_OCR_SOURCE: Optional[str] = None


def ocr_source() -> Optional[str]:
    """How the last OCR ran: ``remote``, ``tesseract`` or None."""
    return _OCR_SOURCE


def _tesseract_lang(language: str) -> str:
    lang = (language or "it").lower()[:2]
    mapping = {
        "it": "ita",
        "en": "eng",
        "de": "deu",
        "es": "spa",
        "fr": "fra",
        "pt": "por",
        "nl": "nld",
    }
    wanted = mapping.get(lang, "eng")
    try:
        import pytesseract

        installed = set(pytesseract.get_languages(config=""))
    except Exception:  # noqa: BLE001 - binary missing
        raise OcrUnavailable(E.ERR_OCR_NOT_CONFIGURED)
    if wanted in installed:
        return wanted
    if "eng" in installed:
        return "eng"
    if installed:
        return sorted(installed)[0]
    raise OcrUnavailable(E.ERR_OCR_NOT_CONFIGURED)


def tesseract_available() -> bool:
    try:
        import pytesseract
        from PIL import Image  # noqa: F401

        langs = pytesseract.get_languages(config="")
        return bool(langs)
    except Exception:  # noqa: BLE001
        return False


async def ocr_image_bytes(image_bytes: bytes, mime: str, language: str = "it") -> str:
    """Run OCR on an image: remote GLM-OCR if configured, else Tesseract.

    Raises ``OcrUnavailable`` when neither is usable and ``OcrError`` when
    the configured service fails. Empty results return ``""`` (blank page).
    """
    global _OCR_SOURCE
    from src.tools import ocr_client

    override_raw = (os.getenv("AION_DATASET_OCR_OVERRIDE") or "").strip()
    if override_raw:
        try:
            cfg = json.loads(override_raw)
        except ValueError:
            cfg = {}
        base = str(cfg.get("base_url") or "").strip()
        model = str(cfg.get("model") or "").strip()
        if base and model:
            _OCR_SOURCE = "remote"
            try:
                text = await ocr_client.ocr_image(
                    image_bytes,
                    mime or "image/png",
                    "Extract all visible text. Preserve reading order and tables.",
                    base_url=base,
                    model=model,
                    api_key=str(cfg.get("api_key") or ""),
                    allow_private=False,
                )
            except Exception as exc:  # noqa: BLE001
                raise OcrError(str(exc)[:200]) from exc
            return (text or "").strip()

    if ocr_client.ocr_enabled():
        _OCR_SOURCE = "remote"
        try:
            text = await ocr_client.ocr_image(
                image_bytes,
                mime or "image/png",
                "Extract all visible text. Preserve reading order and tables.",
            )
        except Exception as exc:  # noqa: BLE001
            # Never index an error string as content (plan §4.2).
            raise OcrError(str(exc)[:200]) from exc
        return (text or "").strip()
    if not tesseract_available():
        raise OcrUnavailable(E.ERR_OCR_NOT_CONFIGURED)
    _OCR_SOURCE = "tesseract"
    try:
        import pytesseract
        from PIL import Image

        lang = _tesseract_lang(language)

        def _run() -> str:
            img = Image.open(io.BytesIO(image_bytes))
            return pytesseract.image_to_string(img, lang=lang)

        text = await asyncio.to_thread(_run)
        return (text or "").strip()
    except OcrUnavailable:
        raise
    except Exception as exc:  # noqa: BLE001
        raise OcrError(str(exc)[:200]) from exc


# --- dispatch ------------------------------------------------------------------------


def dispatch(
    path: Path,
    *,
    filename: Optional[str] = None,
    out_dir: Optional[Path] = None,
    language: str = "it",
    max_pages: int = 3000,
    progress=None,
    resume: bool = False,
) -> ParseOutcome:
    """Parse ``path`` with the parser matching its magic bytes.

    ``resume=True`` (restart requeue, plan §8.2.6) lets page-based parsers reuse
    and skip page files already written under ``out_dir/pages``.
    """
    kind = detect_kind(path, filename or path.name)
    name = filename or path.name
    ext = extension(name) or extension(path.name)
    if kind == "pdf":
        from src.datasets.parsers import pdf as mod
    elif kind in ("zip",) or ext in ARCHIVE_EXTS and kind != "zip":
        # A real archive uploaded directly: extraction is handled by the
        # extract_archive job; parsing a bare archive document (nested too
        # deep) marks it stored_only.
        return ParseOutcome(
            parser="archive",
            status="stored_only",
            stored_only=True,
            warning="archive_not_extracted",
        )
    elif kind in ("docx", "doc", "pptx", "ppt", "odt", "odp", "rtf"):
        from src.datasets.parsers import office as mod
    elif kind in ("xlsx", "xls", "ods") or (ext in ("csv", "tsv") and kind == "text"):
        from src.datasets.parsers import tabular as mod
    elif kind == "html":
        from src.datasets.parsers import html as mod
    elif kind in ("eml", "msg"):
        from src.datasets.parsers import email as mod
    elif kind in ("png", "jpg", "jpeg", "tiff", "webp", "bmp", "image"):
        from src.datasets.parsers import image as mod
    elif kind in ("audio", "video"):
        from src.datasets.parsers import audio as mod
    elif kind == "p7m":
        from src.datasets.parsers import base as mod  # local helper below

        return _parse_p7m(
            path,
            filename=name,
            out_dir=out_dir,
            language=language,
            max_pages=max_pages,
            progress=progress,
            resume=resume,
        )
    elif kind == "text":
        from src.datasets.parsers import text as mod
    else:
        return ParseOutcome(
            parser="binary",
            status="stored_only",
            stored_only=True,
            warning="no_text_format",
        )
    try:
        outcome = mod.parse(
            path,
            filename=name,
            out_dir=out_dir,
            language=language,
            max_pages=max_pages,
            progress=progress,
            resume=resume,
        )
        return outcome.finalize_status()
    except ParseError as exc:
        return ParseOutcome(
            parser=getattr(mod, "PARSER_NAME", kind),
            status="failed",
            error_code=exc.code,
            error_message=exc.message[:500],
        )


def _parse_p7m(
    path: Path,
    *,
    filename: str,
    out_dir: Optional[Path],
    language: str,
    max_pages: int,
    progress=None,
    resume: bool = False,
) -> ParseOutcome:
    """Unwrap a CAdES/PKCS#7 signed file (.p7m) and parse its inner content."""
    import shutil
    import subprocess
    import tempfile

    inner_dir = Path(tempfile.mkdtemp(prefix="aion-p7m-"))
    try:
        attempts = [
            [
                "openssl",
                "smime",
                "-verify",
                "-noverify",
                "-inform",
                "DER",
                "-in",
                str(path),
            ],
            [
                "openssl",
                "cms",
                "-verify",
                "-noverify",
                "-inform",
                "DER",
                "-in",
                str(path),
            ],
        ]
        data = None
        for cmd in attempts:
            try:
                proc = subprocess.run(cmd, capture_output=True, timeout=30, check=False)
            except Exception:  # noqa: BLE001
                continue
            if proc.returncode == 0 and proc.stdout:
                data = proc.stdout
                break
        if not data:
            # Some P7M files are base64-wrapped PEM.
            raw = path.read_bytes()
            if b"-----BEGIN" in raw:
                for cmd in (
                    ["openssl", "smime", "-verify", "-noverify", "-in", str(path)],
                    ["openssl", "cms", "-verify", "-noverify", "-in", str(path)],
                ):
                    proc = subprocess.run(
                        cmd, capture_output=True, timeout=30, check=False
                    )
                    if proc.returncode == 0 and proc.stdout:
                        data = proc.stdout
                        break
        if not data:
            raise ParseError("p7m_unwrap_failed", "cannot extract signed content")
        inner = inner_dir / "content"
        inner.write_bytes(data)
        return dispatch(
            inner,
            filename=filename.rsplit(".", 1)[0] if "." in filename else "content",
            out_dir=out_dir,
            language=language,
            max_pages=max_pages,
            progress=progress,
            resume=resume,
        )
    finally:
        shutil.rmtree(inner_dir, ignore_errors=True)
