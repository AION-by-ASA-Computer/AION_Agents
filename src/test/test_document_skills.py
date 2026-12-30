"""AION's own document skills (docx, xlsx, pptx, pdf): every script they give the
agent really runs, in a folder laid out like a chat session.

The scripts are the fenced blocks of ``config_std/plugins/aion/skills/<name>/SKILL.md``, named after
the language (```` ```python create ````). A library missing here (python-pptx and
matplotlib live only in the sandbox image) skips its tests.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

SKILLS = Path(__file__).resolve().parents[2] / "config_std/plugins/aion/skills"


def _block(skill: str, name: str) -> str:
    text = (SKILLS / skill / "SKILL.md").read_text(encoding="utf-8")
    found = re.findall(rf"^```python {name}\n(.*?)^```", text, re.S | re.M)
    assert len(found) == 1, f"{skill}: {len(found)} blocks named {name}"
    return found[0]


class Session:
    """A chat session on disk; ``run`` starts a script as the sandbox does."""

    def __init__(self, root: Path):
        self.root = root
        for folder in ("uploads", "workspace"):
            (root / folder).mkdir()

    def run(self, code: str, *args: str) -> str:
        script = self.root / "workspace" / "script.py"
        script.write_text(code, encoding="utf-8")
        done = subprocess.run(
            [sys.executable, "-X", "utf8", "-W", "ignore", str(script), *args],
            cwd=self.root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
        )
        assert done.returncode == 0, done.stdout + done.stderr
        return done.stdout

    def upload(self, made: str) -> None:
        """The file just generated becomes an upload of the user."""
        (self.root / "uploads" / made).write_bytes(
            (self.root / "workspace" / made).read_bytes()
        )


@pytest.fixture
def session(tmp_path):
    return Session(tmp_path)


@pytest.mark.parametrize("skill", ["docx", "xlsx", "pptx", "pdf"])
def test_skill_is_ours_and_fits_the_chat(skill):
    """No trace of the desktop app or of other packages the sandbox lacks, and a
    version that wins over the third-party copy older installations still have."""
    import yaml

    text = (SKILLS / skill / "SKILL.md").read_text(encoding="utf-8")
    for word in ("apply_file", "C:/", "markitdown", "Ripristina", "Anthropic"):
        assert word not in text
    meta = yaml.safe_load(text.split("---")[1])
    assert meta["name"] == skill and meta["version"] >= 10


def test_word_create_read_edit_check(session):
    pytest.importorskip("docx")
    session.run(_block("docx", "create"))
    out = session.run(_block("docx", "check"), "workspace/Offerta.docx")
    assert "!!" not in out and "1 tables" in out
    assert "[Title] Offerta commerciale" in session.run(
        _block("docx", "read"), "workspace/Offerta.docx"
    )
    session.upload("Offerta.docx")
    before = (session.root / "uploads/Offerta.docx").read_bytes()
    assert "2 replaced" in session.run(_block("docx", "edit"))
    assert (session.root / "uploads/Offerta.docx").read_bytes() == before
    changed = session.run(_block("docx", "read"), "workspace/Offerta_rev1.docx")
    assert "4.500 €" in changed and "4.200 €" not in changed


def test_excel_create_read_check(session):
    pytest.importorskip("openpyxl")
    session.run(_block("xlsx", "create"))
    out = session.run(_block("xlsx", "check"), "workspace/Vendite.xlsx")
    assert "!!" not in out and "formulas checked" in out
    assert "=SUM(" in session.run(_block("xlsx", "read"), "workspace/Vendite.xlsx")


def test_powerpoint_create_read_edit_check(session):
    pytest.importorskip("pptx")
    session.run(_block("pptx", "create"))
    out = session.run(_block("pptx", "check"), "workspace/Vendite.pptx")
    assert "!!" not in out and "5 slides" in out
    # Tables are printed too: the agent cannot change what it does not see.
    assert "| Nuovo listino | Vendite" in session.run(
        _block("pptx", "read"), "workspace/Vendite.pptx"
    )
    session.upload("Vendite.pptx")
    assert "2 changed" in session.run(_block("pptx", "edit"))


def test_pdf_create_read_check(session):
    pytest.importorskip("reportlab")
    session.run(_block("pdf", "create"))
    out = session.run(_block("pdf", "check"), "workspace/Offerta.pdf")
    assert "!!" not in out and "Offerta commerciale" in out
    text = session.run(_block("pdf", "read"), "workspace/Offerta.pdf")
    assert "Totale 4.200 €" in text and "(cid:" in text  # bullets are not an error


def test_pdf_long_table_and_page_numbers(session):
    """A table longer than a page repeats its header; hostile data stays text."""
    pytest.importorskip("reportlab")
    long = 'table(["Voce", "Note"], [[f"R{i}", "A & B <c>"] for i in range(90)], [6, 10])\n'
    code = _block("pdf", "create").replace('heading("Prossimi passi")', long)
    session.run(code)
    text = session.run(_block("pdf", "read"), "workspace/Offerta.pdf")
    assert text.count("Voce Note") >= 3 and "A & B <c>" in text and "1 / 4" in text
    out = session.run(_block("pdf", "check"), "workspace/Offerta.pdf")
    assert "!!" not in out


def test_pdf_other_alphabets(session):
    """The DejaVu recipe prints what the base fonts cannot, and the check tells."""
    pytest.importorskip("reportlab")
    code = _block("pdf", "create").replace("Riunione di avvio", "Łódź → Привет ✓")
    session.run(code)
    assert "does not have" in session.run(
        _block("pdf", "check"), "workspace/Offerta.pdf"
    )
    pytest.importorskip("matplotlib")
    fonts = _block("pdf", "font")
    line = next(x for x in code.splitlines() if x.startswith("FONT, BOLD"))
    session.run(code.replace(line, fonts))
    assert "!!" not in session.run(_block("pdf", "check"), "workspace/Offerta.pdf")


def test_pdf_pages(session):
    """Merge, extract, rotate, watermark and protect."""
    pytest.importorskip("reportlab")
    session.run(_block("pdf", "create"))
    session.run(
        _block("pdf", "pages")
        + """
src = "workspace/Offerta.pdf"
merge([src, src, src], "workspace/all.pdf")
extract("workspace/all.pdf", [3, 1], "workspace/two.pdf")
rotate("workspace/two.pdf", [2], 90, "workspace/turned.pdf")
watermark("workspace/turned.pdf", "BOZZA", "workspace/draft.pdf")
protect(src, "segreta", "workspace/locked.pdf")
assert len(PdfReader("workspace/all.pdf").pages) == 3
assert len(PdfReader("workspace/two.pdf").pages) == 2
assert PdfReader("workspace/turned.pdf").pages[1].rotation == 90
assert all("BOZZA" in p.extract_text() for p in PdfReader("workspace/draft.pdf").pages)
assert PdfReader("workspace/locked.pdf").is_encrypted
"""
    )


def test_pdf_forms(session):
    """A form with fields is filled in by name, one without by its labels."""
    pytest.importorskip("reportlab")
    session.run(
        """
from reportlab.pdfgen.canvas import Canvas
c = Canvas("uploads/modulo.pdf")
c.drawString(60, 700, "Nome:")
c.drawString(60, 650, "Cognome:")
c.acroForm.textfield(name="nome", x=150, y=690, width=200, height=20)
c.acroForm.checkbox(name="consenso", x=150, y=600)
c.save()
"""
    )
    out = session.run(_block("pdf", "fields"), "uploads/modulo.pdf")
    assert "'nome' type=/Tx" in out and "/Yes" in out
    session.run(_block("pdf", "fill"))
    out = session.run(_block("pdf", "check"), "workspace/modulo_compilato.pdf")
    assert "'nome' = 'Anna Bianchi'" in out and "'consenso' = '/Yes'" in out
    session.run(_block("pdf", "overlay"))
    assert "Cognome: Bianchi" in session.run(
        _block("pdf", "read"), "workspace/modulo_compilato.pdf"
    )
