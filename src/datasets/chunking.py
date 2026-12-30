"""From extracted pages to embedding chunks (plan §10).

Chunking is always **inside a page** so ``page_start`` / ``page_end`` of a
chunk are accurate citations (KHub's cross-page chunks cited the wrong page).
Long pages become windows of ``chunk_size`` words with ``chunk_overlap``;
paragraph boundaries are preferred, spreadsheet tables are never split in the
middle of a row and repeat their header in every chunk, and a tail shorter
than ``MIN_TAIL_WORDS`` is merged into the previous chunk.

The text embedded by the model is ``document_prefix`` + file path/name +
section + clean content (payload keeps the clean content); it stays within
the embedding model's ``max_input_tokens`` budget.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Iterable, List, Optional, Sequence, Tuple

MIN_TAIL_WORDS = 50
DEFAULT_DOCUMENT_PREFIX = ""


@dataclass(frozen=True)
class PageInput:
    """One extracted page passed to the chunker."""

    page_no: int
    text: str
    kind: str = "text"
    section: Optional[str] = None


@dataclass(frozen=True)
class Chunk:
    """One chunk ready to be embedded and stored in Qdrant."""

    page_start: int
    page_end: int
    section: str
    text: str
    embed_text: str


_TOKEN_RE = re.compile(r"\w+|[^\w\s]", re.UNICODE)
_TABLE_LINE_RE = re.compile(r"^\s*\|.*\|\s*$")
_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$")


def estimate_tokens(text: str) -> int:
    """Cheap language-agnostic token estimate (words + punctuation).

    Used to keep the embedded text under the model budget without shipping a
    model-specific tokenizer in the parse/index path. Falls back to a word
    based estimate when tiktoken is unavailable.
    """
    if not text:
        return 0
    try:
        import tiktoken  # type: ignore

        enc = _get_encoder(tiktoken)
        return len(enc.encode(text, disallowed_special=()))
    except Exception:  # noqa: BLE001
        return max(1, int(math.ceil(len(_TOKEN_RE.findall(text)) * 0.80)))


_ENCODERS: dict = {}


def _get_encoder(tiktoken):
    enc = _ENCODERS.get("cl100k_base")
    if enc is None:
        enc = tiktoken.get_encoding("cl100k_base")
        _ENCODERS["cl100k_base"] = enc
    return enc


def _split_words(text: str) -> List[str]:
    return (text or "").split()


def _windows(words: Sequence[str], size: int, overlap: int) -> List[str]:
    """Word windows covering ``words`` with the given overlap."""
    if not words:
        return []
    size = max(1, int(size))
    overlap = max(0, min(int(overlap), size - 1))
    step = max(1, size - overlap)
    out: List[str] = []
    start = 0
    while start < len(words):
        piece = words[start : start + size]
        out.append(" ".join(piece))
        if start + size >= len(words):
            break
        start += step
    return out


def _paragraph_units(text: str) -> List[str]:
    """Paragraph/line units preserving table rows as one unit each."""
    lines = (text or "").replace("\r\n", "\n").split("\n")
    return [line for line in lines if line.strip()]


def _is_table(text: str) -> bool:
    lines = [ln for ln in (text or "").splitlines() if ln.strip()]
    if len(lines) < 2:
        return False
    table_lines = sum(1 for ln in lines if _TABLE_LINE_RE.match(ln))
    return table_lines >= max(2, int(len(lines) * 0.6))


def _split_table(text: str, size: int, overlap: int) -> List[str]:
    """Split a markdown table keeping rows intact and repeating the header.

    The parser emits the header row, separator and data rows. Each chunk is
    ``header + separator + rows`` and never splits a row. If a single row is
    longer than ``size`` words it becomes its own chunk (never cut mid-row).
    """
    lines = [ln for ln in (text or "").splitlines() if ln.strip()]
    if not lines:
        return []
    header: List[str] = []
    body: List[str] = []
    if len(lines) >= 2 and _TABLE_SEP_RE.match(lines[1]):
        header = [lines[0], lines[1]]
        body = lines[2:]
    else:
        body = lines
    header_words = len(_split_words(" ".join(header)))
    budget = max(1, size - header_words)
    chunks: List[str] = []
    current: List[str] = []
    current_words = 0
    for row in body:
        rw = len(_split_words(row))
        if rw >= budget and not current:
            chunks.append("\n".join(header + [row]))
            continue
        if current and current_words + rw > budget:
            chunks.append("\n".join(header + current))
            current, current_words = [], 0
        current.append(row)
        current_words += rw
    if current:
        chunks.append("\n".join(header + current))
    # "Overlap" for tables means repeating the last row of the previous chunk
    # only when the table is not huge; header repetition is what matters.
    return chunks or ["\n".join(header + body)]


def _split_text(text: str, size: int, overlap: int) -> List[str]:
    """Split prose into word windows respecting paragraphs when possible."""
    words = _split_words(text)
    if not words:
        return []
    if len(words) <= size:
        return [text.strip()]
    paragraphs = [p for p in re.split(r"\n\s*\n", text) if p.strip()]
    if len(paragraphs) > 1:
        chunks: List[str] = []
        buf: List[str] = []
        buf_words = 0
        for para in paragraphs:
            pw = _split_words(para)
            if len(pw) > size:
                if buf:
                    chunks.append("\n\n".join(buf))
                    buf, buf_words = [], 0
                chunks.extend(_windows(pw, size, overlap))
                continue
            if buf and buf_words + len(pw) > size:
                chunks.append("\n\n".join(buf))
                # Keep the last ``overlap`` words of the previous chunk.
                tail = _split_words(chunks[-1])[-overlap:] if overlap else []
                buf = [" ".join(tail)] if tail else []
                buf_words = len(tail)
            buf.append(para)
            buf_words += len(pw)
        if buf:
            chunks.append("\n\n".join(buf))
        return _merge_tail(chunks, size, overlap)
    return _merge_tail(_windows(words, size, overlap), size, overlap)


def _merge_tail(chunks: List[str], size: int, overlap: int) -> List[str]:
    """Merge a very short final chunk into the previous one (plan §10.3)."""
    if len(chunks) >= 2:
        last_words = _split_words(chunks[-1])
        if len(last_words) < MIN_TAIL_WORDS:
            prev = chunks[-2]
            if len(_split_words(prev)) + len(last_words) <= size + MIN_TAIL_WORDS:
                chunks[-2] = prev + "\n" + chunks[-1]
                chunks.pop()
    return chunks


def _fit_embed_text(meta: str, content: str, max_tokens: int) -> str:
    """Compose meta + content keeping the token estimate under ``max_tokens``."""
    full = f"{meta}{content}" if meta else content
    if max_tokens <= 0 or estimate_tokens(full) <= max_tokens:
        return full
    # Reserve the metadata as-is; shrink the content by words until it fits.
    budget = max(8, max_tokens - estimate_tokens(meta)) if meta else max_tokens
    words = _split_words(content)
    while words and estimate_tokens(" ".join(words)) > budget:
        # Drop 10% (at least one word) per step for speed on long texts.
        drop = max(1, len(words) // 10)
        words = words[:-drop]
    return f"{meta}{' '.join(words)}".strip()


def _page_chunks_for_text(
    page: PageInput, size: int, overlap: int, max_tokens: int, meta: str
) -> List[Tuple[str, str]]:
    text = (page.text or "").strip()
    if not text:
        return []
    if page.kind == "sheet" or _is_table(text):
        pieces = _split_table(text, size, overlap)
    else:
        pieces = _split_text(text, size, overlap)
    out: List[Tuple[str, str]] = []
    for piece in pieces:
        clean = piece.strip()
        if not clean:
            continue
        embed = _fit_embed_text(meta, clean, max_tokens)
        out.append((clean, embed))
    return out


def chunk_pages(
    pages: Iterable[PageInput],
    *,
    chunk_size: int,
    chunk_overlap: int,
    max_input_tokens: int = 512,
    path_label: str = "",
    section_prefix: str = "",
    document_prefix: str = DEFAULT_DOCUMENT_PREFIX,
) -> List[Chunk]:
    """Turn extracted pages into chunks with accurate page bounds.

    ``path_label`` is the virtual folder + file name included in the embedded
    text (plan §10.6); ``section_prefix`` is e.g. the dataset name or an
    optional document prefix. Pages with empty text are skipped.
    """
    size = max(1, int(chunk_size))
    overlap = max(0, min(int(chunk_overlap), size - 1))
    chunks: List[Chunk] = []
    for page in pages:
        if not (page.text or "").strip():
            continue
        section = (page.section or "").strip()
        label = path_label or f"page {page.page_no}"
        meta = f"{document_prefix}File: {label}\n"
        if section:
            meta += f"Sezione: {section}\n"
        if section_prefix:
            meta = f"{section_prefix}{meta}"
        meta += "\n"
        for clean, embed in _page_chunks_for_text(
            page, size, overlap, max_input_tokens, meta
        ):
            chunks.append(
                Chunk(
                    page_start=page.page_no,
                    page_end=page.page_no,
                    section=section,
                    text=clean,
                    embed_text=embed,
                )
            )
    return chunks
