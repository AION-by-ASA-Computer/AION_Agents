"""Chunking: page accuracy, tables, tail merge, metadata and token budget."""

from __future__ import annotations

from src.datasets.chunking import PageInput, chunk_pages, estimate_tokens


def test_chunks_stay_within_their_page():
    """Chunks never cross pages: page_start == page_end == source page."""
    pages = [
        PageInput(page_no=1, text="Parola " * 250, section="Intro"),
        PageInput(page_no=2, text="Altra pagina con ferie.", section="Ferie"),
    ]
    chunks = chunk_pages(
        pages,
        chunk_size=50,
        chunk_overlap=10,
        max_input_tokens=512,
        path_label="doc.pdf",
    )
    assert chunks
    assert all(c.page_start == c.page_end for c in chunks)
    assert {c.page_start for c in chunks} == {1, 2}
    assert any("ferie" in c.text.lower() for c in chunks)
    # The last page is short and keeps its own page number.
    tail = [c for c in chunks if c.page_start == 2]
    assert len(tail) == 1 and tail[0].section == "Ferie"


def test_tail_under_50_words_merges_into_previous_chunk():
    """A final window with fewer than 50 words joins the previous one."""
    text = "alpha " * 60 + "beta " * 5
    chunks = chunk_pages(
        [PageInput(page_no=1, text=text)],
        chunk_size=60,
        chunk_overlap=0,
        max_input_tokens=512,
    )
    assert len(chunks) == 1
    assert "alpha" in chunks[0].text and "beta" in chunks[0].text


def test_table_rows_never_split_and_header_repeats():
    """Spreadsheet tables repeat the header in every chunk and keep rows whole."""
    header = "| Voce | Importo | Note |\n| --- | --- | --- |"
    rows = [
        f"| Riga numero {i} con alcune parole descrittive | {i * 10} euro | ok |"
        for i in range(30)
    ]
    page = PageInput(
        page_no=3,
        text=header + "\n" + "\n".join(rows),
        kind="sheet",
        section="Costi · righe 2-31",
    )
    chunks = chunk_pages(
        [PageInput(page_no=3, text=page.text, kind="sheet", section=page.section)],
        chunk_size=40,
        chunk_overlap=0,
        max_input_tokens=512,
        path_label="costi.xlsx",
    )
    assert len(chunks) > 1
    for c in chunks:
        lines = c.text.splitlines()
        assert lines[0].startswith("| Voce | Importo | Note |")
        assert lines[1].startswith("| --- | --- | --- |")
        # Every data row is a complete row (starts and ends with a pipe).
        for row in lines[2:]:
            assert row.startswith("| Riga numero") and row.endswith("|")
    # Every row appears exactly once across chunks (header repeated).
    joined = "\n".join(c.text for c in chunks)
    for i in range(30):
        assert joined.count(f"Riga numero {i} ") == 1


def test_embed_text_has_file_section_and_respects_token_budget():
    """Embedded text includes path/name + section + content and stays within
    the model's max_input_tokens (built-in model budget 128)."""
    text = "parola " * 400
    chunks = chunk_pages(
        [PageInput(page_no=1, text=text, section="Procedura ferie")],
        chunk_size=80,
        chunk_overlap=20,
        max_input_tokens=128,
        path_label="HR/Procedure/manuale.pdf",
    )
    assert chunks
    for c in chunks:
        assert "HR/Procedure/manuale.pdf" in c.embed_text
        assert "Procedura ferie" in c.embed_text
        assert estimate_tokens(c.embed_text) <= 128
        # Payload text stays clean (no metadata prefix).
        assert "HR/Procedure/manuale.pdf" not in c.text


def test_empty_pages_are_skipped():
    chunks = chunk_pages(
        [
            PageInput(page_no=1, text="   "),
            PageInput(page_no=2, text="testo ok", kind="text"),
        ],
        chunk_size=20,
        chunk_overlap=5,
        max_input_tokens=512,
    )
    assert len(chunks) == 1 and chunks[0].page_start == 2
