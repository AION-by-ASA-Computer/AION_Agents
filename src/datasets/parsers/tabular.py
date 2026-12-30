"""Spreadsheet parser: XLSX/XLS/ODS/CSV/TSV (plan §9).

Each sheet (or CSV file) is emitted as Markdown pipe-table pages of bounded
rows with the header row repeated in every block; the section name carries
the sheet and row range so citations say where data came from. The chunker
never splits a table row and repeats the header in each chunk.
"""

from __future__ import annotations

import csv
import io
import shutil
import tempfile
from datetime import date, datetime
from pathlib import Path
from typing import Callable, List, Optional, Sequence, Tuple

from src.datasets.parsers.base import (
    ParseOutcome,
    ParsedPage,
    ParseError,
    decode_text_file,
)

PARSER_NAME = "tabular"
PARSER_VERSION = "1"
ROWS_PER_PAGE = 100
MAX_CELL_CHARS = 500


def _cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, datetime):
        return value.isoformat(sep=" ", timespec="seconds")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    text = str(value)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = " ".join(text.split())
    return text[:MAX_CELL_CHARS].replace("|", "\\|")


def _table_page(rows: Sequence[Sequence[object]]) -> str:
    clean = [[_cell(v) for v in row] for row in rows]
    if not clean:
        return ""
    width = max(len(r) for r in clean)
    norm = [r + [""] * (width - len(r)) for r in clean]
    header = norm[0]
    if not any(header) and len(norm) > 1:
        # Empty header row: synthesize column names so the table is valid.
        header = [f"Col {i + 1}" for i in range(width)]
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join(["---"] * width) + " |",
    ]
    for row in norm[1:]:
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def _sheet_pages(sheet_name: str, rows: List[List[object]]) -> List[Tuple[str, str]]:
    """Return ``(section, markdown_text)`` pages for one sheet."""
    non_empty = [r for r in rows if any(v not in (None, "") for v in r)]
    if not non_empty:
        return []
    header = non_empty[0]
    data = non_empty[1:]
    out: List[Tuple[str, str]] = []
    if not data:
        out.append((f"{sheet_name} · riga 1", _table_page([header])))
    else:
        for start in range(0, len(data), ROWS_PER_PAGE):
            block = data[start : start + ROWS_PER_PAGE]
            first_row = start + 2  # 1-based including header
            last_row = first_row + len(block) - 1
            section = f"{sheet_name} · righe {first_row}-{last_row}"
            out.append((section, _table_page([header] + block)))
    return out


def _read_xlsx(path: Path) -> List[Tuple[str, List[List[object]]]]:
    import openpyxl

    wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
    try:
        sheets: List[Tuple[str, List[List[object]]]] = []
        for ws in wb.worksheets:
            rows: List[List[object]] = []
            for row in ws.iter_rows(values_only=True):
                if row is None:
                    continue
                rows.append(list(row))
            sheets.append((ws.title or "Sheet", rows))
        return sheets
    finally:
        wb.close()


def _read_delimited(path: Path, ext: str) -> List[List[object]]:
    text = decode_text_file(path)
    sample = text[:4096]
    if ext == "tsv":
        delimiter = "\t"
    else:
        try:
            delimiter = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
        except csv.Error:
            delimiter = ","
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    return [list(row) for row in reader]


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
    ext = Path(filename or path.name).suffix.lower().lstrip(".")
    tmp: Optional[Path] = None
    try:
        if ext in ("csv", "tsv"):
            sheets = [
                (Path(filename or path.name).stem or "CSV", _read_delimited(path, ext))
            ]
        elif ext in ("xls", "ods"):
            from src.datasets.parsers.office import (
                _sanitize_office_source,
                libreoffice_convert,
            )

            tmp = Path(tempfile.mkdtemp(prefix="aion-ds-sheet-"))
            conversion_src = _sanitize_office_source(path, tmp)
            converted = libreoffice_convert(conversion_src, "xlsx", tmp)
            sheets = _read_xlsx(converted)
        else:
            sheets = _read_xlsx(path)
    except ParseError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ParseError("parse_failed", f"cannot read spreadsheet: {exc}") from exc
    finally:
        if tmp is not None:
            shutil.rmtree(tmp, ignore_errors=True)

    pages: List[ParsedPage] = []
    total_parts = 0
    for sheet_name, rows in sheets:
        for section, text in _sheet_pages(sheet_name, rows):
            total_parts += 1
            if len(pages) < max(1, max_pages):
                pages.append(
                    ParsedPage(
                        page_no=len(pages) + 1,
                        text=text,
                        kind="sheet",
                        status="ok" if text.strip() else "empty",
                        section=section[:500],
                    )
                )
    if not pages:
        return ParseOutcome(parser=PARSER_NAME, stored_only=True, status="stored_only")
    warning = None
    if total_parts > len(pages):
        warning = (
            f"page_limit: first {len(pages)} of {total_parts} sheet blocks extracted"
        )
    if progress:
        for i in range(len(pages)):
            progress(i + 1, len(pages))
    return ParseOutcome(parser=PARSER_NAME, pages=pages, warning=warning)
