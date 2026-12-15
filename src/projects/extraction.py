"""Text extraction of one project document, run as a **child process**.

Phase 3 of ``PLAN_projects_phases.md``. ``src.projects.documents`` starts

    python -m src.projects.extraction --src <file> --out <dir> --max-pages N

once per document, one at a time, and reads its stdout. Running outside the
API process keeps PyMuPDF / python-docx CPU work and memory spikes away from
the chats (the backend runs with ``--workers 1``) and lets the backend kill
an extraction when the document is deleted, on timeout or at shutdown.

The child never touches the DB. It writes the extracted text and prints JSON
lines on stdout (logs go to stderr):

- ``{"event": "progress", "done": 45, "total": 200}`` while it works;
- ``{"event": "result", "status": "ready"|"failed", "page_count": …,
  "pages_total": …, "error": …}`` once, at the end.

Output layout (``<out>`` = ``context/derived/docs/<doc>``): ``pages/pNNNN.txt``
plus ``manifest.json``, the same files ``doc_ingest`` writes for chat uploads,
so the agent reads both with the same sandbox tools. Plain text, one file per
page (PDF) or part of about ``PART_CHARS`` characters (other formats): a
grep hit already names the page to cite, and no file gets near the grep size
limit. OCR text (GLM-OCR) and docx tables keep their Markdown-like marks.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from xml.etree import ElementTree

STATUS_READY = "ready"
STATUS_FAILED = "failed"

# Folder of the extracted text inside ``context/`` (same as chat uploads,
# ``src.tools.doc_ingest.DOCS_SUBDIR``).
DERIVED_DOCS_SUBDIR = "derived/docs"
# Size of one text "part" for formats without pages (docx, txt, sheets, …):
# small enough to stay far below the grep file limit and cheap to read.
PART_CHARS = 8000
# Time budget of one ``ingest_document`` pass; the loop resumes until done
# (the overall limit is enforced by the parent, which kills the process).
_PDF_PASS_BUDGET_SEC = 600.0

# ``(done, total)`` progress callback.
Progress = Callable[[int, int], None]


def _no_progress(_done: int, _total: int) -> None:
    return None


@dataclass
class ExtractResult:
    """Outcome of ``extract_document``. ``error`` is the failure reason, or a
    caveat when ``ready`` (cut by the page limit, pages without text, …)."""

    status: str
    page_count: Optional[int] = None
    pages_total: Optional[int] = None
    error: Optional[str] = None


def _extension(name: str) -> str:
    return Path(name or "").suffix.lower().lstrip(".")


def extract_document(
    src: Path, out_dir: Path, *, max_pages: int, progress: Progress = _no_progress
) -> ExtractResult:
    """Extract ``src`` into ``out_dir/pages/pNNNN.txt`` + ``manifest.json``.

    PDF: one file per page through ``doc_ingest`` (text layer, OCR for pages
    without one when an OCR service is configured). Other formats: text
    split into parts of ``PART_CHARS`` (slides and sheets start a new part).
    At most ``max_pages`` pages / parts are written (§10b).
    """
    ext = _extension(src.name)
    if ext == "pdf":
        return _extract_pdf(src, out_dir, max_pages, progress)
    if ext in ("png", "jpg", "jpeg"):
        return _extract_image(src, out_dir, progress)
    if ext in ("doc", "xls"):
        return _extract_legacy_office(src, out_dir, ext, max_pages, progress)
    if ext == "docx":
        units = _docx_units(src)
    elif ext == "pptx":
        units = _pptx_units(src)
    elif ext == "xlsx":
        units = _xlsx_units(src)
    elif ext in ("txt", "md", "csv", "json"):
        units = [src.read_text(encoding="utf-8", errors="replace")]
    else:
        return ExtractResult(STATUS_FAILED, error=f"unsupported_type: .{ext}")
    return _write_units(src, out_dir, units, max_pages, progress)


def _extract_pdf(
    src: Path, out_dir: Path, max_pages: int, progress: Progress
) -> ExtractResult:
    """``doc_ingest`` pages, resumed until done (no MCP timeout here).
    Pages already on disk are skipped, so a killed run resumes cheaply."""
    from src.tools.doc_ingest import ingest_document
    from src.tools.ocr_client import ocr_enabled, ocr_image

    use_ocr = ocr_enabled()

    async def _ocr(page_no: int, image: bytes, mime: str) -> str:
        return await ocr_image(
            image,
            mime,
            f"Page {page_no}: Extract all visible text. Preserve reading order.",
        )

    # ``ingest_document`` writes to ``<root>/derived/docs/<slug>``: ``root`` is
    # the context folder, the slug comes from the stored file name.
    context_root = out_dir.parent.parent.parent
    first = 1
    manifest: Dict[str, Any] = {}
    for _ in range(1000):
        manifest = asyncio.run(
            ingest_document(
                src,
                context_root,
                first_page=first,
                last_page=max_pages,
                ocr_mode="auto" if use_ocr else "never",
                budget_sec=_PDF_PASS_BUDGET_SEC,
                ocr_page=_ocr if use_ocr else None,
                on_page=progress,
                path_prefix="project/",
            )
        )
        if not manifest.get("ok"):
            return ExtractResult(
                STATUS_FAILED, error=str(manifest.get("error") or "ingest_failed")
            )
        nxt = manifest.get("resume_from")
        if not manifest.get("partial") or not nxt or int(nxt) <= first:
            break
        first = int(nxt)
    pages_total = int(manifest.get("pages_total") or 0)
    written = len(list((out_dir / "pages").glob("p*.txt")))
    notes = []
    if pages_total > written:
        notes.append(f"page_limit: first {written} of {pages_total} pages extracted")
    empty = int(manifest.get("empty_pages_count") or 0)
    failed = int(manifest.get("ocr_failed_pages_count") or 0)
    if empty:
        notes.append(
            f"no_text: {empty} page(s) without text"
            + ("" if use_ocr else " (OCR not configured)")
        )
    if failed:
        notes.append(f"ocr_failed: {failed} page(s)")
    if written and empty + failed >= written:
        # Nothing readable (e.g. a scanned PDF without OCR): not "ready",
        # the agent would find only empty pages.
        return ExtractResult(
            STATUS_FAILED,
            page_count=written,
            pages_total=pages_total,
            error="; ".join(notes) or "no_text",
        )
    return ExtractResult(
        STATUS_READY,
        page_count=written,
        pages_total=pages_total,
        error="; ".join(notes) or None,
    )


def _extract_image(src: Path, out_dir: Path, progress: Progress) -> ExtractResult:
    """One page of OCR text, when an OCR service is configured."""
    from src.tools.ocr_client import ocr_enabled, ocr_image

    if not ocr_enabled():
        return ExtractResult(STATUS_FAILED, error="ocr_not_configured")
    mime = "image/png" if src.suffix.lower() == ".png" else "image/jpeg"
    text = asyncio.run(
        ocr_image(
            src.read_bytes(), mime, "Extract all visible text. Preserve reading order."
        )
    )
    return _write_units(src, out_dir, [text], 1, progress)


def _extract_legacy_office(
    src: Path, out_dir: Path, ext: str, max_pages: int, progress: Progress
) -> ExtractResult:
    """``.doc`` / ``.xls``: LibreOffice to OpenXML in a temp folder, then the
    OpenXML reader. The converted file is not kept (the original is)."""
    import tempfile

    from src.tools.office_convert import soffice_convert_to_docx

    target = "docx" if ext == "doc" else "xlsx"
    with tempfile.TemporaryDirectory(prefix="aion-prjdoc-") as tmp:
        out = Path(tmp) / f"{src.stem}.{target}"
        status, error = soffice_convert_to_docx(
            src.read_bytes(), src.name, out, target=target
        )
        if status != "ok":
            return ExtractResult(
                STATUS_FAILED, error=f"conversion_{status}: {error}"[:500]
            )
        units = _docx_units(out) if target == "docx" else _xlsx_units(out)
    return _write_units(src, out_dir, units, max_pages, progress)


def _docx_units(path: Path) -> List[str]:
    """Paragraphs and table rows (cells joined by `` | ``) of a .docx, in
    document order."""
    import docx  # python-docx

    document = docx.Document(str(path))
    lines: List[str] = []
    for child in document.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            lines.append(
                "".join(t.text or "" for t in child.iter() if t.tag.endswith("}t"))
            )
        elif tag == "tbl":
            for row in child.iter():
                if not row.tag.endswith("}tr"):
                    continue
                cells = [
                    " ".join(
                        (t.text or "") for t in cell.iter() if t.tag.endswith("}t")
                    ).strip()
                    for cell in row
                    if cell.tag.endswith("}tc")
                ]
                lines.append(" | ".join(cells))
    return ["\n".join(lines)]


def _pptx_units(path: Path) -> List[str]:
    """One unit per slide (text runs of ``ppt/slides/slideN.xml``)."""
    a_t = "{http://schemas.openxmlformats.org/drawingml/2006/main}t"
    units: List[str] = []
    with zipfile.ZipFile(path) as zf:
        names = [
            n for n in zf.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)
        ]
        names.sort(key=lambda n: int(re.findall(r"\d+", n)[-1]))
        for i, name in enumerate(names, start=1):
            root = ElementTree.fromstring(zf.read(name))
            texts = [el.text or "" for el in root.iter(a_t)]
            units.append(f"[Slide {i}]\n" + "\n".join(t for t in texts if t.strip()))
    return units


def _xlsx_units(path: Path) -> List[str]:
    """One unit per sheet, rows as tab-separated values (cached values)."""
    import openpyxl

    wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
    units: List[str] = []
    try:
        for ws in wb.worksheets:
            rows = []
            for row in ws.iter_rows(values_only=True):
                if row is None or all(v is None for v in row):
                    continue
                rows.append("\t".join("" if v is None else str(v) for v in row))
            units.append(f"[Sheet {ws.title}]\n" + "\n".join(rows))
    finally:
        wb.close()
    return units


def _split(text: str, size: int = PART_CHARS) -> List[str]:
    """Split on line boundaries into chunks of about ``size`` characters."""
    parts: List[str] = []
    buf: List[str] = []
    length = 0
    for line in text.splitlines():
        # Hard-cut single lines longer than a part (minified JSON, CSV blobs).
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
    return parts


def _write_units(
    src: Path, out_dir: Path, units: List[str], max_pages: int, progress: Progress
) -> ExtractResult:
    """Write units (split into parts) as ``pages/pNNNN.txt`` + a manifest in
    the same shape ``doc_ingest`` writes for PDFs."""
    parts: List[str] = []
    for unit in units:
        parts.extend(_split(unit) or [""])
    total = len(parts)
    kept = parts[: max(1, max_pages)]
    pages = out_dir / "pages"
    pages.mkdir(parents=True, exist_ok=True)
    for i, body in enumerate(kept, start=1):
        clean = body.replace("\x00", "")
        (pages / f"p{i:04d}.txt").write_text(clean, encoding="utf-8")
        progress(i, len(kept))
    slug = out_dir.name
    display_root = f"project/{DERIVED_DOCS_SUBDIR}/{slug}"
    manifest = {
        "ok": True,
        "slug": slug,
        "source": src.name,
        "root": display_root,
        "pages_total": total,
        "pages_written": len(kept),
        "unit": "part",
        "page_file_pattern": f"{display_root}/pages/pNNNN.txt",
        "grep_hint": (
            "sandbox_grep_content(pattern=<regex>, relative_root='project', "
            f"glob_filter='docs/{slug}/pages/*.txt', max_matches=200) — the file "
            "name of each hit is the page number."
        ),
    }
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    if not any(p.strip() for p in kept):
        return ExtractResult(
            STATUS_FAILED, page_count=len(kept), pages_total=total, error="no_text"
        )
    note = (
        f"page_limit: first {len(kept)} of {total} parts extracted"
        if total > len(kept)
        else None
    )
    return ExtractResult(
        STATUS_READY, page_count=len(kept), pages_total=total, error=note
    )


# --- child process entry point -------------------------------------------------------


def _emit(payload: Dict[str, Any]) -> None:
    """One JSON line on stdout (the parent's protocol), flushed at once."""
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main(argv: Optional[List[str]] = None) -> int:
    """CLI used by ``src.projects.documents``; exit code 0 whenever a
    ``result`` line was printed (``failed`` included)."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--src", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--max-pages", required=True, type=int)
    args = ap.parse_args(argv)

    def _progress(done: int, total: int) -> None:
        _emit({"event": "progress", "done": done, "total": total})

    try:
        result = extract_document(
            args.src, args.out, max_pages=args.max_pages, progress=_progress
        )
    except Exception as exc:  # noqa: BLE001 - reported to the parent as failed
        result = ExtractResult(STATUS_FAILED, error=f"extraction_error: {exc}"[:500])
    _emit({"event": "result", **asdict(result)})
    return 0


if __name__ == "__main__":
    sys.exit(main())
