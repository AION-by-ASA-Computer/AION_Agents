"""Image parser: OCR of PNG/JPG/TIFF/WEBP/BMP (plan §9).

Without OCR configured and without a working Tesseract the image becomes
``stored_only`` (listable/downloadable, not searchable). Remote OCR errors
mark the document failed instead of indexing an error message as text.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Callable, Optional

from src.datasets import errors as E
from src.datasets.parsers.base import (
    OcrError,
    OcrUnavailable,
    ParseOutcome,
    ParsedPage,
    ocr_image_bytes,
)

PARSER_NAME = "image"
PARSER_VERSION = "1"

_MIME = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "tiff": "image/tiff",
    "webp": "image/webp",
    "bmp": "image/bmp",
}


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
    ext = Path(filename or path.name).suffix.lower().lstrip(".") or "png"
    mime = _MIME.get(ext, "image/png")
    data = path.read_bytes()
    try:
        text = asyncio.run(ocr_image_bytes(data, mime, language))
    except OcrUnavailable:
        return ParseOutcome(
            parser=PARSER_NAME,
            stored_only=True,
            status="stored_only",
            warning="ocr_not_configured",
        )
    except OcrError as exc:
        return ParseOutcome(
            parser=PARSER_NAME,
            status="failed",
            error_code=exc.code,
            error_message=str(exc)[:500],
        )
    if not text.strip():
        return ParseOutcome(
            parser=PARSER_NAME,
            stored_only=True,
            status="stored_only",
            warning="ocr_empty",
        )
    if progress:
        progress(1, 1)
    return ParseOutcome(
        parser=PARSER_NAME,
        pages=[
            ParsedPage(
                page_no=1,
                text=text.strip(),
                kind="ocr",
                status="ok",
                section=Path(filename or path.name).name[:200],
            )
        ],
    )
