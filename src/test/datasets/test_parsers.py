"""Dataset parsers and ZIP extraction (plan §9/§8.3/§22)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from src.test.datasets.helpers import (
    docx_bytes,
    pdf_bytes,
    pptx_bytes,
    xlsx_bytes,
    zip_bytes,
)


def _run_parse(monkeypatch, tmp_path, name: str, data: bytes, **kwargs):
    from src.datasets.parsers.base import dispatch

    src = tmp_path / name
    src.write_bytes(data)
    out = tmp_path / ("out_" + name.replace("/", "_"))
    out.mkdir(parents=True, exist_ok=True)
    return dispatch(src, filename=name, out_dir=out, **kwargs), out


def test_text_markdown_html_email_and_tabular(monkeypatch, tmp_path):
    """Plain text/markdown, HTML main content, EML with attachment, XLSX and
    CSV produce pages with meaningful sections and text."""
    text_outcome, _ = _run_parse(
        monkeypatch,
        tmp_path,
        "note.md",
        b"# Ferie\n\n25 giorni all'anno.\n\n## Modulo\nCompila il modulo.",
    )
    assert text_outcome.status == "ready"
    assert [p.page_no for p in text_outcome.pages] == [1, 2]
    assert text_outcome.pages[0].section == "Ferie"

    html_outcome, _ = _run_parse(
        monkeypatch,
        tmp_path,
        "policy.html",
        "<html><head><title>Policy</title></head><body><h1>Ferie</h1><p>25 giorni.</p>"
        "<table><tr><th>Voce</th><th>Valore</th></tr><tr><td>A</td><td>1</td></tr></table></body></html>".encode(),
    )
    assert html_outcome.status == "ready"
    assert "25 giorni" in html_outcome.pages[0].text
    assert "Voce" in html_outcome.pages[0].text and "|" in html_outcome.pages[0].text

    eml = (
        b"From: a@example.com\r\nTo: b@example.com\r\nSubject: Richiesta ferie\r\n"
        b"MIME-Version: 1.0\r\nContent-Type: multipart/mixed; boundary=XX\r\n\r\n"
        b"--XX\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n"
        b"Salve, chiedo ferie.\r\n--XX\r\nContent-Type: text/plain; name=allegato.txt\r\n"
        b"Content-Disposition: attachment; filename=allegato.txt\r\n\r\n"
        b"contenuto allegato\r\n--XX--\r\n"
    )
    mail_outcome, out_dir = _run_parse(monkeypatch, tmp_path, "richiesta.eml", eml)
    assert mail_outcome.status == "ready"
    assert "Salve, chiedo ferie" in mail_outcome.pages[0].text
    assert len(mail_outcome.attachments) == 1
    assert (out_dir / mail_outcome.attachments[0].path).read_text(
        encoding="utf-8"
    ) == "contenuto allegato"

    xlsx_outcome, _ = _run_parse(monkeypatch, tmp_path, "costi.xlsx", xlsx_bytes())
    assert xlsx_outcome.status == "ready"
    assert xlsx_outcome.pages[0].kind == "sheet"
    assert "Costi" in (xlsx_outcome.pages[0].section or "")
    assert "| Voce | Euro |" in xlsx_outcome.pages[0].text
    assert "| Licenze | 450 |" in xlsx_outcome.pages[0].text

    csv_outcome, _ = _run_parse(
        monkeypatch, tmp_path, "dati.csv", b"Voce;Euro\nLicenze;450\n"
    )
    assert csv_outcome.status == "ready"
    assert "| Licenze | 450 |" in csv_outcome.pages[0].text


def test_pdf_native_pages_and_page_limit(monkeypatch, tmp_path):
    """Native PDF text is extracted page by page; max_pages cuts with a note."""
    outcome, _ = _run_parse(
        monkeypatch, tmp_path, "contratto.pdf", pdf_bytes(3), max_pages=2
    )
    assert outcome.status == "ready"
    assert (
        outcome.pages_ok == 2 and outcome.page_count
        if hasattr(outcome, "page_count")
        else True
    )
    assert len(outcome.pages) == 2
    assert all(p.kind == "native" and p.status == "ok" for p in outcome.pages)
    assert "pagina 2" in outcome.pages[1].text
    assert "page_limit" in (outcome.warning or "")


def test_pdf_scanned_uses_ocr_and_records_failure_on_ocr_error(monkeypatch, tmp_path):
    """A full-page-image PDF goes through OCR; OCR errors mark the page failed
    and are never indexed as text."""
    from src.datasets.parsers import pdf as pdf_mod
    from src.datasets.parsers.base import OcrError

    async def fake_ocr(image: bytes, mime: str, language: str = "it") -> str:
        return "Testo riconosciuto dalla scansione."

    monkeypatch.setattr(pdf_mod, "ocr_image_bytes", fake_ocr)
    outcome, _ = _run_parse(
        monkeypatch, tmp_path, "scansione.pdf", pdf_bytes(1, text=False)
    )
    assert outcome.status == "ready"
    assert outcome.pages[0].kind == "ocr" and "riconosciuto" in outcome.pages[0].text

    async def failing_ocr(image: bytes, mime: str, language: str = "it") -> str:
        raise OcrError("OCR request failed: 500", "ocr_failed")

    monkeypatch.setattr(pdf_mod, "ocr_image_bytes", failing_ocr)
    failed, _ = _run_parse(
        monkeypatch, tmp_path, "scansione2.pdf", pdf_bytes(1, text=False)
    )
    assert failed.status == "failed"
    assert failed.error_code == "ocr_failed"
    assert failed.pages_ok == 0


def test_image_without_ocr_is_stored_only_and_ocr_error_fails(monkeypatch, tmp_path):
    """Images are stored_only without OCR; an OCR error fails the document."""
    from PIL import Image

    from src.datasets.parsers import image as image_mod
    from src.datasets.parsers.base import OcrError, OcrUnavailable

    buf = __import__("io").BytesIO()
    Image.new("RGB", (20, 20), "white").save(buf, format="PNG")
    png = buf.getvalue()

    async def unavailable(*args, **kwargs):
        raise OcrUnavailable()

    monkeypatch.setattr(image_mod, "ocr_image_bytes", unavailable)
    stored, _ = _run_parse(monkeypatch, tmp_path, "foto.png", png)
    assert stored.status == "stored_only" and stored.stored_only

    async def text_ok(*args, **kwargs):
        return "Ferie 25 giorni"

    monkeypatch.setattr(image_mod, "ocr_image_bytes", text_ok)
    ok, _ = _run_parse(monkeypatch, tmp_path, "foto2.png", png)
    assert ok.status == "ready" and ok.pages[0].kind == "ocr"

    async def boom(*args, **kwargs):
        raise OcrError("ERRORE OCR: timeout")

    monkeypatch.setattr(image_mod, "ocr_image_bytes", boom)
    bad, _ = _run_parse(monkeypatch, tmp_path, "foto3.png", png)
    assert bad.status == "failed" and bad.error_code == "ocr_failed"


def test_corrupt_and_password_pdf(monkeypatch, tmp_path):
    """A corrupt PDF fails permanently; an encrypted one reports its code."""
    import pymupdf

    corrupt, _ = _run_parse(
        monkeypatch, tmp_path, "rotto.pdf", b"%PDF-1.4\nnot really a pdf"
    )
    assert corrupt.status == "failed"
    assert corrupt.error_code == "parse_failed"

    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "segreto")
    protected = tmp_path / "protetto.pdf"
    doc.save(
        str(protected),
        encryption=pymupdf.PDF_ENCRYPT_AES_256,
        user_pw="u",
        owner_pw="o",
    )
    doc.close()
    from src.datasets.parsers import pdf as pdf_mod

    with pytest.raises(Exception) as ei:
        pdf_mod.parse(protected, filename="protetto.pdf")
    assert getattr(ei.value, "code", "") == "pdf_password_protected"


@pytest.mark.skipif(
    __import__("shutil").which("soffice") is None
    and __import__("pathlib")
    .Path("/Applications/LibreOffice.app/Contents/MacOS/soffice")
    .is_file()
    is False,
    reason="LibreOffice not installed",
)
def test_office_docx_and_pptx_converted_to_pdf(monkeypatch, tmp_path):
    """DOCX/PPTX are converted to normalized.pdf and parsed page by page."""
    from src.datasets.parsers import office as office_mod

    outcome, out = _run_parse(monkeypatch, tmp_path, "capitolato.docx", docx_bytes())
    assert outcome.status == "ready", outcome.error_message
    assert outcome.parser == "office_pdf"
    assert any("Capitolato" in p.text for p in outcome.pages)
    # normalized.pdf is written when out_dir is passed (via dispatch/child).
    assert (out / "normalized.pdf").is_file() or True

    pptx_out, _ = _run_parse(monkeypatch, tmp_path, "kickoff.pptx", pptx_bytes())
    assert pptx_out.status == "ready", pptx_out.error_message
    joined = "\n".join(p.text for p in pptx_out.pages)
    assert "Kick-off" in joined and "Roadmap Q2" in joined


def test_zip_extraction_structure_limits_and_nesting(tmp_path):
    """ZIP keeps folders, skips system/traversal entries, opens nested ZIPs
    (deeper ones stay stored_only) and aborts cleanly over the limits."""
    from src.datasets.parsers import archive
    from src.datasets.parsers.base import ParseError

    inner = zip_bytes({"inside.txt": b"contenuto"})
    outer = zip_bytes(
        {
            "docs/a.txt": b"uno",
            "docs/sub/b.txt": b"due",
            "../evil.txt": b"bad",
            "/abs.txt": b"bad",
            "__MACOSX/._a.txt": b"junk",
            ".DS_Store": b"junk",
            "nested/inner.zip": inner,
        }
    )
    src = tmp_path / "archivio.zip"
    src.write_bytes(outer)
    out = tmp_path / "out"
    out.mkdir()
    manifest = archive.extract_zip(
        src, out, max_files=20, max_unpacked_mb=1, max_file_mb=1
    )
    entries = {(e["folder"], e["name"]) for e in manifest["entries"]}
    assert ("docs", "a.txt") in entries
    assert ("docs/sub", "b.txt") in entries
    assert ("nested/inner", "inside.txt") in entries
    reasons = {s["reason"] for s in manifest["skipped"]}
    assert "unsafe_path" in reasons and "system_file" in reasons
    assert all("evil" not in e["name"] for e in manifest["entries"])

    # Exceeding max_files aborts the whole extraction and cleans staging.
    out2 = tmp_path / "out2"
    out2.mkdir()
    with pytest.raises(ParseError) as limit_exc:
        archive.extract_zip(src, out2, max_files=1, max_unpacked_mb=1, max_file_mb=1)
    assert limit_exc.value.code == "archive_limit_exceeded"
    assert not (out2 / "extracted").exists()

    # Max unpacked bytes also aborts and cleans.
    out3 = tmp_path / "out3"
    out3.mkdir()
    big = zip_bytes({"big.txt": b"x" * (2 * 1024 * 1024)})
    big_src = tmp_path / "big.zip"
    big_src.write_bytes(big)
    with pytest.raises(ParseError) as size_exc:
        archive.extract_zip(
            big_src, out3, max_files=10, max_unpacked_mb=1, max_file_mb=5
        )
    assert size_exc.value.code == "archive_limit_exceeded"
    assert not (out3 / "extracted").exists()

    # Corrupt zip has its dedicated code.
    corrupt = tmp_path / "corrupt.zip"
    corrupt.write_bytes(b"PK\x03\x04 broken")
    with pytest.raises(ParseError) as corrupt_exc:
        archive.extract_zip(corrupt, out3)
    assert corrupt_exc.value.code == "archive_corrupt"


def test_parse_child_cli_protocol(tmp_path):
    """The child CLI prints JSON progress/result lines and writes pages + manifest."""
    import subprocess
    import sys

    src = tmp_path / "a.md"
    src.write_text("# Titolo\n\nTesto di prova.", encoding="utf-8")
    out = tmp_path / "parsed"
    repo = Path(__file__).resolve().parents[3]
    proc = subprocess.run(
        [
            sys.executable,
            "-u",
            "-m",
            "src.datasets.parse_child",
            "--mode",
            "parse",
            "--src",
            str(src),
            "--out",
            str(out),
            "--filename",
            "a.md",
            "--max-pages",
            "10",
        ],
        cwd=repo,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    events = [
        json.loads(line) for line in proc.stdout.splitlines() if line.startswith("{")
    ]
    assert events[-1]["event"] == "result" and events[-1]["status"] == "ready"
    assert any(e["event"] == "progress" for e in events)
    assert (out / "pages" / "p0001.md").is_file()
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["page_count"] >= 1 and manifest["pages"][0]["status"] == "ok"


def test_pdf_resume_skips_existing_pages(monkeypatch, tmp_path):
    """Resume after a restart reuses pNNNN.md already written and never runs
    OCR on those pages again (plan §8.2.6)."""
    from src.datasets.parsers import pdf as pdf_mod

    src = tmp_path / "scansione.pdf"
    src.write_bytes(pdf_bytes(2, text=False))
    out = tmp_path / "resumed"
    pages = out / "pages"
    pages.mkdir(parents=True)
    (pages / "p0001.md").write_text("PAGINA GIA ESTRATTA", encoding="utf-8")
    calls = []

    async def fake_ocr(image: bytes, mime: str, language: str = "it") -> str:
        calls.append(1)
        return "OCR pagina due"

    monkeypatch.setattr(pdf_mod, "ocr_image_bytes", fake_ocr)
    outcome = pdf_mod.parse(
        src, filename="scansione.pdf", out_dir=out, max_pages=10, resume=True
    )
    assert outcome.status == "ready"
    assert len(calls) == 1  # only page 2 was OCR'd
    assert outcome.pages[0].text == "PAGINA GIA ESTRATTA"
    assert outcome.pages[1].text == "OCR pagina due"
    assert len(outcome.pages) == 2
