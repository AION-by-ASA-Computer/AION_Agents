---
name: pdf
description: "Create, read, merge, split, stamp, protect and fill in PDF files with Python: reports, letters and certificates ready to print, forms, page extraction, watermarks. Use whenever the user mentions a .pdf file or asks for a document as PDF. To search facts in a long PDF use long_document_protocol. Not for Word (docx), spreadsheets (xlsx) or slides (pptx)."
tags: [office, pdf, documents, forms]
status: verified
source: curated
version: 10
---

# PDF files (.pdf)

Two rules hold for every task:

- **Never save over a file of the user.** Files in `uploads/`, `project/` and `agent/` are only read. Write the
  result in `workspace/`, check it, then deliver it.
- **Use the Python that is already there.** `reportlab` (create), `pypdf` (change) and `pdfplumber` (read) are
  installed: never install them again. Write each script with `sandbox_write_workspace_file` as `workspace/<name>.py`
  and run it with `sandbox_run_python_file`, passing its arguments in `extra_args`. Scripts run in the root of the
  session, so paths look like `uploads/offer.pdf` and `workspace/offer.pdf`.

| Task | Go to |
|---|---|
| Read a PDF | 1 |
| Create a new document | 2, 3, 6, 7 |
| Merge, split, rotate, stamp, protect | 4, 6, 7 |
| Fill in a form | 5, 6, 7 |

If the user will go on editing the text, propose Word (`docx`) instead: a PDF is a final version.

## 1. Read a PDF

- An uploaded PDF is already extracted, one text file per page: look for `PDF extraction ready` in the attachments
  block and read `derived/docs/<slug>/pages/`. For more than about 10 pages follow `long_document_protocol`.
- A page with no text is a scan: read it with `ocr_file`, a few pages at a time.
- Texts and tables of a few pages (a table without vertical lines is only in the text, one row per line):

```python read
import sys, pdfplumber

with pdfplumber.open(sys.argv[1]) as pdf:
    print(f"{len(pdf.pages)} pages, {pdf.metadata}")
    for page in pdf.pages[:10]:                      # the first pages: change the range when needed
        text = page.extract_text() or ""
        print(f"--- page {page.page_number}, {page.width:.0f} x {page.height:.0f} pt")
        print(text or "(no text: a scan, use ocr_file)")
        for table in page.extract_tables():
            for row in table:
                print("  | " + " | ".join((c or "").replace("\n", " ") for c in row))
        page.close()                                 # frees the memory of the page
```

## 2. Plan before writing code

1. **Reader and purpose.** Who reads it, and what must they know, decide or sign?
2. **Main point first.** A report opens with a short summary: the conclusion, the key figures, what is asked of the reader.
3. **Outline.** Headings that tell the story when read alone. Two levels are enough.
4. **Right form for each piece.** Reasoning: short paragraphs. Parallel items: bullets. Values to compare: table.
   Trend: chart.
5. **Real content only.** Never invent figures, names, dates or sources: mark a gap as `[da completare: ...]` in the
   document's language and list the gaps in your answer.

## 3. Create a PDF

Copy this base into your script, then replace the content at the bottom:

```python create
from xml.sax.saxutils import escape

from reportlab.lib.colors import HexColor, white
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import cm
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import (CondPageBreak, Image, KeepTogether, ListFlowable, ListItem, Paragraph,
                                SimpleDocTemplate, Spacer, Table, TableStyle)

OUTPUT, TITLE, AUTHOR = "workspace/Offerta.pdf", "Offerta commerciale", ""
ACCENT, GREY, LINE = HexColor("#1F4E79"), HexColor("#595959"), HexColor("#BFBFBF")   # one accent colour
FONT, BOLD = "Helvetica", "Helvetica-Bold"           # western European languages; see "Other alphabets" below
MARGIN = 2.5 * cm
WIDTH = A4[0] - 2 * MARGIN                           # width of the text

def style(name, size, font=FONT, color=HexColor("#262626"), before=0, after=0, **more):
    return ParagraphStyle(name, fontName=font, fontSize=size, leading=size * 1.35, textColor=color,
                          spaceBefore=before, spaceAfter=after, **more)

S = {
    "title": style("title", 24, BOLD, ACCENT, after=4),
    "subtitle": style("subtitle", 12, color=GREY, after=16),
    "h1": style("h1", 15, BOLD, ACCENT, before=16, after=6, keepWithNext=1),
    "h2": style("h2", 12, BOLD, ACCENT, before=10, after=4, keepWithNext=1),
    "body": style("body", 10.5, after=7),
    "cell": style("cell", 9.5),
    "number": style("number", 9.5, alignment=TA_RIGHT),
    "caption": style("caption", 8.5, color=GREY, before=3, after=10),
}
story = []

def text(value, kind="body"):
    """Paragraph from plain text: `&` and `<` in the data cannot break the document."""
    return Paragraph(escape(str(value)), S[kind])

def heading(value, level=1):
    story.append(CondPageBreak(3 * cm))              # never alone at the bottom of a page
    p = text(value, f"h{level}")
    p.outline = (level - 1, str(value))              # read by Doc below: bookmarks of the PDF
    story.append(p)

def bullets(items, numbered=False):
    story.append(ListFlowable([ListItem(text(i), leftIndent=16) for i in items], leftIndent=16,
                              bulletType="1" if numbered else "bullet", bulletFontName=FONT, bulletFontSize=10.5,
                              start=1 if numbered else "•", bulletFormat="%s." if numbered else None))
    story.append(Spacer(1, 4))

def table(headers, rows, widths_cm, numeric=(), total=False):
    """Table that wraps long text and repeats its header; `numeric` columns are right-aligned."""
    def cell(value, c, bold, color=None):
        base = S["number" if c in numeric else "cell"]
        look = ParagraphStyle("x", parent=base, fontName=BOLD if bold else FONT, textColor=color or base.textColor)
        return Paragraph(escape(str(value)), look)
    data = [[cell(h, c, True, white) for c, h in enumerate(headers)]]
    data += [[cell(v, c, total and r == len(rows)) for c, v in enumerate(row)] for r, row in enumerate(rows, 1)]
    t = Table(data, colWidths=[w * cm for w in widths_cm], repeatRows=1)
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), ACCENT), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                           ("LINEBELOW", (0, 0), (-1, -1), 0.5, LINE), ("TOPPADDING", (0, 0), (-1, -1), 4),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]))
    story.append(KeepTogether(t) if len(rows) <= 12 else t)
    story.append(Spacer(1, 10))

def picture(path, caption, width=WIDTH):
    """Image with its proportions and a caption, kept together."""
    img = Image(path)
    img.drawWidth, img.drawHeight = width, img.imageHeight * width / img.imageWidth
    story.append(KeepTogether([img, text(caption, "caption")]))

class Doc(SimpleDocTemplate):
    def afterFlowable(self, flowable):               # headings become bookmarks
        if outline := getattr(flowable, "outline", None):
            key = f"h{self.seq.nextf('h')}"
            self.canv.bookmarkPage(key)
            self.canv.addOutlineEntry(outline[1], key, outline[0], False)

class Pages(Canvas):
    """Writes "page / total": the total is known only at the end."""
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.states = []
    def showPage(self):
        self.states.append(dict(self.__dict__))
        self._startPage()
    def save(self):
        for state in self.states:
            self.__dict__.update(state)
            if len(self.states) > 1:                 # a single page needs no number
                self.setFont(FONT, 8.5)
                self.setFillColor(GREY)
                self.drawRightString(A4[0] - MARGIN, 1.3 * cm, f"{self._pageNumber} / {len(self.states)}")
            super().showPage()
        super().save()

# --- content: replace from here
story += [text(TITLE, "title"), text("Rossi S.r.l. | 12 marzo 2025", "subtitle")]
heading("In sintesi")
story.append(Paragraph("Il servizio costa <b>4.200 € all'anno</b> e parte entro 30 giorni dalla firma.", S["body"]))
heading("Cosa comprende")
bullets(["Assistenza in orario d'ufficio", "Aggiornamenti inclusi"])
heading("Prezzi")
table(["Voce", "Quantità", "Importo"],
      [["Canone annuo", "1", "3.600 €"], ["Attivazione", "1", "600 €"], ["Totale", "", "4.200 €"]],
      [9, 3, 4], numeric=(1, 2), total=True)
heading("Prossimi passi")
bullets(["Firma dell'offerta", "Riunione di avvio", "Attivazione del servizio"], numbered=True)

Doc(OUTPUT, pagesize=A4, leftMargin=MARGIN, rightMargin=MARGIN, topMargin=2.2 * cm, bottomMargin=2.2 * cm,
    title=TITLE, author=AUTHOR).build(story, canvasmaker=Pages)
```

- **Look.** One font, one accent colour, body at 10 to 11 pt. Widths of a table add up to the text width (16 cm).
  More than 6 columns: `landscape(A4)` from `reportlab.lib.pagesizes`, with `WIDTH` recomputed.
- **Bold in a sentence**: `Paragraph("... <b>word</b> ...", S["body"])`. Escape the data you put inside with `escape()`.
- **Charts**: draw them with matplotlib, `savefig("workspace/chart.png", dpi=200, bbox_inches="tight")`, then `picture`.
- **Other alphabets** (Greek, Cyrillic, Polish, Turkish...) and symbols such as `→` or `✓`: the base fonts print a
  black box. Use DejaVu, which comes with matplotlib. Chinese, Japanese, Arabic and Hebrew are not covered: say so.

```python font
import matplotlib, os
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

folder = os.path.join(matplotlib.get_data_path(), "fonts", "ttf")
pdfmetrics.registerFont(TTFont("DejaVu", os.path.join(folder, "DejaVuSans.ttf")))
pdfmetrics.registerFont(TTFont("DejaVu-Bold", os.path.join(folder, "DejaVuSans-Bold.ttf")))
pdfmetrics.registerFontFamily("DejaVu", normal="DejaVu", bold="DejaVu-Bold", italic="DejaVu", boldItalic="DejaVu-Bold")
FONT, BOLD = "DejaVu", "DejaVu-Bold"                 # before the styles are defined
```

## 4. Merge, split, rotate, stamp, protect

Keep the pages as they are: never rebuild a PDF from its text.

```python pages
import io
from pypdf import PdfReader, PdfWriter
from reportlab.pdfgen.canvas import Canvas

def merge(paths, output):
    """Joins the files in order, with their bookmarks."""
    writer = PdfWriter()
    for path in paths:
        writer.append(path)
    writer.write(output)

def extract(path, numbers, output):
    """New file with the given pages, numbered from 1 as the user sees them."""
    reader, writer = PdfReader(path), PdfWriter()
    for n in numbers:
        writer.add_page(reader.pages[n - 1])
    writer.write(output)

def rotate(path, numbers, degrees, output):
    """Turns some pages clockwise by 90, 180 or 270 degrees."""
    writer = PdfWriter(clone_from=path)
    for n in numbers:
        writer.pages[n - 1].rotate(degrees)
    writer.write(output)

def watermark(path, words, output):
    """Large light grey text across every page."""
    writer = PdfWriter(clone_from=path)
    for page in writer.pages:
        page.transfer_rotation_to_content()          # a scan is often a rotated page
        x0, y0, w, h = page.mediabox.left, page.mediabox.bottom, page.mediabox.width, page.mediabox.height
        buffer = io.BytesIO()
        c = Canvas(buffer, pagesize=(float(x0 + w), float(y0 + h)))
        c.translate(float(x0 + w / 2), float(y0 + h / 2))
        c.rotate(45)
        c.setFont("Helvetica-Bold", min(80, float(w) * 1.2 / max(1, len(words) * 0.6)))
        c.setFillGray(0.5, 0.25)
        c.drawCentredString(0, 0, words)
        c.save()
        page.merge_page(PdfReader(buffer).pages[0])
    writer.write(output)

def protect(path, password, output):
    """Asks for a password to open the file."""
    writer = PdfWriter(clone_from=path)
    writer.encrypt(password, algorithm="AES-256")
    writer.write(output)
```

- A file that asks for a password: ask the user for it, then `reader.decrypt(password)`. Never try to guess it.
- Changing a PDF breaks its **digital signature**: if there is one, say so before you go on.
- Covering a text with a rectangle does **not** remove it: anyone can still copy it. For confidential data say that
  the page must be turned into an image, or the data removed from the source document.

## 5. Fill in a form

First list the fields. Names, types and allowed values come from the file:

```python fields
import sys
from pypdf import PdfReader

reader = PdfReader(sys.argv[1])
fields = reader.get_fields() or {}
for name, f in fields.items():
    print(f"{name!r} type={f.get('/FT')} value={f.get('/V')!r} states={f.get('/_States_', '')} label={f.get('/TU', '')!r}")
print(f"{len(fields)} fields" if fields else "no fields: write on the page instead")
```

**With fields**: one value for each name. A tick box takes one of its `states`, such as `/Yes`, never `True`.

```python fill
from pypdf import PdfReader, PdfWriter
from pypdf.generic import NameObject

VALUES = {"nome": "Anna Bianchi", "consenso": "/Yes"}

writer = PdfWriter(clone_from="uploads/modulo.pdf")
known = writer.get_fields() or {}
for name in VALUES:
    if name not in known:
        raise SystemExit(f"unknown field: {name}")
for page in writer.pages:
    if "/Annots" in page:
        values = {k: NameObject(v) if v.startswith("/") else v for k, v in VALUES.items()}
        writer.update_page_form_field_values(page, values, auto_regenerate=False)
writer.write("workspace/modulo_compilato.pdf")
```

**Without fields**: find the label on the page and write beside it. `pdfplumber` measures from the top of the page and
`reportlab` from the bottom, so turn the height over.

```python overlay
import io, pdfplumber
from pypdf import PdfReader, PdfWriter
from reportlab.pdfgen.canvas import Canvas

SOURCE, OUTPUT = "uploads/modulo.pdf", "workspace/modulo_compilato.pdf"
ENTRIES = [(1, "Cognome:", "Bianchi")]               # page, label as printed, value

writer = PdfWriter(clone_from=SOURCE)
with pdfplumber.open(SOURCE) as pdf:
    for number, label, value in ENTRIES:
        page = pdf.pages[number - 1]
        found = page.search(label, regex=False)
        if len(found) != 1:
            raise SystemExit(f"{label!r} found {len(found)} times on page {number}: use a longer label")
        buffer = io.BytesIO()
        c = Canvas(buffer, pagesize=(float(page.width), float(page.height)))
        c.setFont("Helvetica", 10)
        c.drawString(found[0]["x1"] + 6, float(page.height) - found[0]["bottom"] + 2, value)
        c.save()
        writer.pages[number - 1].merge_page(PdfReader(buffer).pages[0])
writer.write(OUTPUT)
```

Use only the data the user gave: leave the rest empty and list it. Never sign or tick a consent on your own.

## 6. Check the result

Run this on the generated file and fix every `!!` line:

```python check
import re, sys, pdfplumber
from pypdf import PdfReader

reader = PdfReader(sys.argv[1])                      # fails here if the file is damaged
if reader.is_encrypted:
    sys.exit("protected by a password: check the file before you protect it")
words = 0
with pdfplumber.open(sys.argv[1]) as pdf:
    for page in pdf.pages:
        n, text = page.page_number, page.extract_text() or ""
        words += len(text.split())
        print(f"{n}. {page.width:.0f} x {page.height:.0f} pt, {len(text.split())} words, {len(page.images)} images")
        if not text.strip() and not page.images:
            print(f"!! page {n} is empty")
        out = [c for c in page.chars if c["text"].strip() and
               (c["x0"] < -1 or c["x1"] > page.width + 1 or c["top"] < -1 or c["bottom"] > page.height + 1)]
        if out:
            print(f"!! page {n}: text outside the page: {''.join(c['text'] for c in out)[:60]!r}")
        box = any("Dingbats" in c["fontname"] and c["text"] == "n" for c in page.chars)    # reportlab's black box
        if box or re.search(r"[■□\ufffd]", text):
            print(f"!! page {n}: characters the font does not have (see Other alphabets)")
        for m in re.finditer(r"\{\{.*?\}\}|lorem ipsum|\bTODO\b|\bXXX+\b|\[(?:da completare|insert|nome)[^\]]*\]", text, re.I):
            print(f"!! placeholder left on page {n}: {m[0]}")
        page.close()
for name, f in (reader.get_fields() or {}).items():
    print(f"field {name!r} = {f.get('/V')!r}")
print(f"{len(reader.pages)} pages, {words} words, title {reader.metadata.title if reader.metadata else None!r}")
```

A `[da completare: ...]` you left on purpose is fine: tell the user. After a merge or a split compare the number of
pages with what was asked. You cannot see the pages from here, so never claim that you checked how they look.

## 7. Deliver it, once

- Save the final file in `workspace/` with a clear name in the user's language (`Offerta.pdf`): the user downloads it
  from the chat.
- If the user asked for another destination (file server, email, cloud storage), send the checked file there with the
  tools of that service, once, and ask before replacing a file that exists.
- After that **the request is fulfilled**: do not generate the file again. Say what was done, the name of the file and
  what is left to complete.
