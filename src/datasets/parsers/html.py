"""HTML parser: main content extraction and tables (plan §9).

``trafilatura`` strips boilerplate while keeping tables; BeautifulSoup is the
fallback and converts HTML tables to Markdown pipe tables so the chunker
keeps rows intact. The title becomes the first section name.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable, List, Optional

from src.datasets.parsers.base import (
    ParseOutcome,
    ParsedPage,
    decode_text_file,
    split_parts,
)

PARSER_NAME = "html"
PARSER_VERSION = "1"


def _table_to_markdown(table) -> str:
    rows: List[List[str]] = []
    for tr in table.find_all("tr"):
        cells = [
            " ".join(cell.get_text(" ", strip=True).split())
            for cell in tr.find_all(["th", "td"])
        ]
        if cells:
            rows.append(cells)
    if not rows:
        return ""
    width = max(len(r) for r in rows)
    norm = [r + [""] * (width - len(r)) for r in rows]
    lines = [
        "| " + " | ".join(norm[0]) + " |",
        "| " + " | ".join(["---"] * width) + " |",
    ]
    for row in norm[1:]:
        lines.append("| " + " | ".join(c.replace("|", "\\|") for c in row) + " |")
    return "\n".join(lines)


def _fallback_extract(html: str) -> tuple[Optional[str], str]:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()
    title = soup.title.get_text(" ", strip=True) if soup.title else None
    # Replace tables by markdown tables in place.
    for table in soup.find_all("table"):
        md = _table_to_markdown(table)
        table.replace_with(soup.new_string("\n\n" + md + "\n\n"))
    text = soup.get_text("\n")
    lines = [" ".join(line.split()) for line in text.splitlines()]
    return title, "\n".join(line for line in lines if line)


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
    html = decode_text_file(path)
    title: Optional[str] = None
    main = ""
    try:
        import trafilatura

        main = (
            trafilatura.extract(
                html,
                include_tables=True,
                include_comments=False,
                include_formatting=True,
                favor_precision=True,
                output_format="markdown",
            )
            or ""
        )
        if not main.strip():
            title, main = _fallback_extract(html)
        else:
            try:
                from bs4 import BeautifulSoup

                soup = BeautifulSoup(html, "html.parser")
                if soup.title:
                    title = soup.title.get_text(" ", strip=True)
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001
        title, main = _fallback_extract(html)
    parts = split_parts(main)
    if not parts:
        return ParseOutcome(parser=PARSER_NAME, stored_only=True, status="stored_only")
    kept = parts[: max(1, max_pages)]
    pages = [
        ParsedPage(
            page_no=i + 1,
            text=part,
            kind="text",
            status="ok",
            section=title if i == 0 else None,
        )
        for i, part in enumerate(kept)
    ]
    warning = None
    if len(parts) > len(kept):
        warning = f"page_limit: first {len(kept)} of {len(parts)} parts extracted"
    if progress:
        for i in range(len(pages)):
            progress(i + 1, len(pages))
    return ParseOutcome(parser=PARSER_NAME, pages=pages, warning=warning)
