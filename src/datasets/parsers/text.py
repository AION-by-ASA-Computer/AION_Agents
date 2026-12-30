"""Plain-text/code parser (TXT, MD, JSON, YAML, XML, sources).

Decodes with encoding detection and splits into parts by Markdown headings or
size; the heading becomes the page ``section`` so citations stay meaningful.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional

from src.datasets.parsers.base import (
    ParseOutcome,
    ParsedPage,
    decode_text_file,
    split_sections,
)

PARSER_NAME = "text"
PARSER_VERSION = "1"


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
    text = decode_text_file(path)
    sections = split_sections(text)
    if not sections:
        return ParseOutcome(parser=PARSER_NAME, stored_only=True, status="stored_only")
    kept = sections[: max(1, max_pages)]
    pages = [
        ParsedPage(
            page_no=i + 1,
            text=chunk,
            kind="text",
            status="ok" if chunk.strip() else "empty",
            section=section,
        )
        for i, (section, chunk) in enumerate(kept)
    ]
    warning = None
    if len(sections) > len(kept):
        warning = f"page_limit: first {len(kept)} of {len(sections)} parts extracted"
    if progress:
        for i in range(len(pages)):
            progress(i + 1, len(pages))
    return ParseOutcome(
        parser=PARSER_NAME,
        parser_version=PARSER_VERSION,
        pages=pages,
        warning=warning,
    )
