"""Page-aware PDF parser (plan §9).

Each page is classified (native text, scanned/image-only, mixed) using the
KHub rule: an image covering at least 80% of the page without usable text (or
a mixed page) goes through OCR. Native text is extracted as Markdown with
``pymupdf4llm`` when available (falling back to PyMuPDF plain text). OCR uses
the configured remote GLM-OCR, else Tesseract with the Italian language when
installed; if OCR returns less text than the native layer, the native text is
kept. A failed OCR page is marked ``failed`` and never indexed as text.
"""

from __future__ import annotations

import contextlib
import io
import logging
import sys
from pathlib import Path
from typing import Callable, List, Optional

from src.datasets import errors as E
from src.datasets.parsers.base import (
    MIN_TEXT_CHARS,
    OCR_DPI,
    OcrError,
    OcrUnavailable,
    ParsedPage,
    ParseError,
    ParseOutcome,
    ocr_image_bytes,
    ocr_source,
)

PARSER_NAME = "pdf"
PARSER_VERSION = "1"
IMAGE_COVERAGE_THRESHOLD = 0.80


def _open_pdf(path: Path):
    try:
        import pymupdf  # type: ignore

        return pymupdf.open(str(path))
    except ImportError:  # pragma: no cover
        import fitz  # type: ignore

        return fitz.open(str(path))


def _coverage(page) -> float:
    """Fraction of the page area covered by images (clipped rects sum)."""
    try:
        rect = page.rect
        page_area = max(1.0, float(rect.width) * float(rect.height))
        total = 0.0
        infos = page.get_image_info(xrefs=False) or []
        for info in infos:
            bbox = info.get("bbox")
            if not bbox or len(bbox) != 4:
                continue
            x0, y0, x1, y1 = [float(v) for v in bbox]
            inter = pymupdf_rect_intersection(rect, (x0, y0, x1, y1))
            if inter is not None:
                total += inter
        if infos:
            return min(1.0, total / page_area)
        # No bbox info: if the page has images assume they matter when there is
        # almost no text (the caller also checks text length).
        return 1.0 if page.get_images(full=True) else 0.0
    except Exception:  # noqa: BLE001
        return 0.0


def pymupdf_rect_intersection(rect, bbox) -> Optional[float]:
    x0 = max(float(rect.x0), bbox[0])
    y0 = max(float(rect.y0), bbox[1])
    x1 = min(float(rect.x1), bbox[2])
    y1 = min(float(rect.y1), bbox[3])
    if x1 <= x0 or y1 <= y0:
        return None
    return (x1 - x0) * (y1 - y0)


def classify_page(page, native_text: str) -> str:
    """Return ``native``, ``scanned`` or ``mixed`` for one page."""
    text_len = len((native_text or "").strip())
    coverage = _coverage(page)
    image_large = coverage >= IMAGE_COVERAGE_THRESHOLD
    if image_large:
        return "mixed" if text_len >= MIN_TEXT_CHARS else "scanned"
    if text_len >= MIN_TEXT_CHARS:
        return "native"
    # Short text with some image: treat as mixed so OCR can recover content.
    if coverage > 0.05 and page.get_images(full=True):
        return "mixed"
    return "native" if text_len > 0 else "native"


def _native_markdown(path: Path, page_index: int, page) -> str:
    """Markdown text of a page via pymupdf4llm, falling back to PyMuPDF text.

    pymupdf4llm can write progress messages to stdout, which would corrupt
    the child process JSON protocol: redirect its stdout to stderr.
    """
    md = ""
    try:
        import pymupdf4llm  # type: ignore

        buf = io.StringIO()
        with contextlib.redirect_stdout(sys.stderr):
            md = pymupdf4llm.to_markdown(
                str(path), pages=[page_index], use_ocr=False, show_progress=False
            )
    except Exception:  # noqa: BLE001 - optional layout extraction
        md = ""
    if md and md.strip():
        return md.strip()
    try:
        return (page.get_text("text") or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def _render_png(page) -> bytes:
    pix = page.get_pixmap(dpi=OCR_DPI)
    return pix.tobytes("png")


async def _ocr_page(page, language: str) -> str:
    return await ocr_image_bytes(_render_png(page), "image/png", language)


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
    import asyncio

    try:
        doc = _open_pdf(path)
    except Exception as exc:  # noqa: BLE001
        raise ParseError(E.ERR_PARSE_FAILED, f"cannot open PDF: {exc}") from exc
    try:
        if getattr(doc, "needs_pass", False):
            raise ParseError("pdf_password_protected", "PDF is password protected")
        total_pages = int(doc.page_count)
        limit = min(total_pages, max(1, int(max_pages or total_pages)))
        pages: List[ParsedPage] = []
        warnings: List[str] = []
        tesseract_pages = 0
        first_error_code: Optional[str] = None
        first_error_msg: Optional[str] = None
        for idx in range(limit):
            page_no = idx + 1
            # Restart resume (plan §8.2.6): a page file already on disk from
            # the interrupted run is reused and never sent to OCR again.
            if resume and out_dir is not None:
                existing = out_dir / "pages" / f"p{page_no:04d}.md"
                if existing.is_file():
                    try:
                        saved = existing.read_text(encoding="utf-8").strip()
                    except OSError:
                        saved = ""
                    if saved:
                        page_kind = "native"
                        try:
                            page = doc.load_page(idx)
                            if _coverage(page) >= IMAGE_COVERAGE_THRESHOLD:
                                page_kind = "ocr"
                        except Exception:  # noqa: BLE001
                            pass
                        if ocr_source() == "tesseract":
                            tesseract_pages += 1
                        pages.append(
                            ParsedPage(
                                page_no=page_no,
                                text=saved,
                                kind=page_kind,
                                status="ok",
                                section=f"p.{page_no}",
                            )
                        )
                        if progress:
                            progress(page_no, limit)
                        continue
            try:
                page = doc.load_page(idx)
                native = _native_markdown(path, idx, page)
            except Exception as exc:  # noqa: BLE001
                pages.append(
                    ParsedPage(
                        page_no=page_no,
                        kind="native",
                        status="failed",
                        section=f"p.{page_no}",
                    )
                )
                if not first_error_code:
                    first_error_code = E.ERR_PARSE_FAILED
                    first_error_msg = str(exc)[:200]
                if progress:
                    progress(page_no, limit)
                continue
            kind = classify_page(page, native)
            text = native
            page_status = "ok" if text.strip() else "empty"
            page_kind = "native"
            if kind in ("scanned", "mixed"):
                before_source = ocr_source()
                try:
                    ocr_text = asyncio.run(_ocr_page(page, language))
                    if ocr_source() == "tesseract" and before_source != "tesseract":
                        tesseract_pages += 1
                    elif ocr_source() == "tesseract":
                        tesseract_pages += 1
                    if ocr_text.strip():
                        # Keep the native layer when OCR returns less text
                        # (plan §9: mixed pages may lose content otherwise).
                        if (
                            native.strip()
                            and len(native.strip()) >= MIN_TEXT_CHARS
                            and len(ocr_text.strip()) <= len(native.strip())
                        ):
                            text = native
                            page_kind = "native"
                        else:
                            text = ocr_text.strip()
                            page_kind = "ocr"
                        page_status = "ok"
                    else:
                        if native.strip():
                            # An OCR-empty mixed page still has usable native text.
                            text = native
                            page_kind = "native"
                            page_status = "ok"
                        else:
                            page_status = "failed"
                            if not first_error_code:
                                first_error_code = "ocr_empty"
                                first_error_msg = (
                                    f"page {page_no}: OCR returned no text"
                                )
                except OcrUnavailable as exc:
                    if native.strip():
                        text = native
                        page_kind = "native"
                        page_status = "ok"
                        if not first_error_code:
                            first_error_code = exc.code
                            first_error_msg = "OCR not configured"
                    else:
                        page_status = "failed"
                        if not first_error_code:
                            first_error_code = exc.code
                            first_error_msg = "OCR not configured"
                except OcrError as exc:
                    if native.strip():
                        text = native
                        page_kind = "native"
                        page_status = "ok"
                    else:
                        page_status = "failed"
                        if not first_error_code:
                            first_error_code = exc.code
                            first_error_msg = str(exc)[:300]
            pages.append(
                ParsedPage(
                    page_no=page_no,
                    text=text if page_status == "ok" else "",
                    kind=page_kind,
                    status=page_status,
                    section=f"p.{page_no}",
                )
            )
            if progress:
                progress(page_no, limit)
        if total_pages > limit:
            warnings.append(
                f"page_limit: first {limit} of {total_pages} pages extracted"
            )
        if tesseract_pages:
            warnings.append(
                f"ocr_local: {tesseract_pages} page(s) OCR'd with Tesseract "
                "(lower quality; configure an OCR endpoint and retry)"
            )
        outcome = ParseOutcome(
            parser=PARSER_NAME,
            parser_version=PARSER_VERSION,
            pages=pages,
            warning="; ".join(warnings) or None,
        )
        if first_error_code and not outcome.pages_ok:
            outcome.error_code = first_error_code
        elif first_error_code and outcome.pages_failed:
            outcome.error_code = first_error_code
            outcome.error_message = first_error_msg
        return outcome
    finally:
        try:
            doc.close()
        except Exception:  # noqa: BLE001
            pass
