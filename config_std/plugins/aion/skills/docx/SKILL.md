---
name: docx
description: "Create, edit, fill in or read Word documents (.docx) with Python: real heading styles, lists, tables, page numbers and a clear layout. Use whenever the user mentions Word or a .docx file, or asks for a report, letter, offer, contract, minutes or manual as a file to open, print or send. Not for spreadsheets (xlsx), slides (pptx) or PDF (pdf)."
tags: [office, word, documents]
status: verified
source: curated
version: 10
---

# Word documents (.docx)

Two rules hold for every task:

- **Never save over a file of the user.** Files in `uploads/`, `project/` and `agent/` are only read. Write the
  result in `workspace/`, check it, then deliver it.
- **Use the Python that is already there.** `python-docx` (`import docx`), `matplotlib`, `Pillow` and `pandas` are installed: never install them again, and use no
  Node package for this. Write each script with `sandbox_write_workspace_file` as `workspace/<name>.py` and run it with
  `sandbox_run_python_file`, passing its arguments in `extra_args`. Scripts run in the root of the session, so paths
  look like `uploads/offer.docx` and `workspace/offer.docx`.

| Task | Go to |
|---|---|
| Understand a document | 1 |
| Create a new document | 2, 3, 5, 6 |
| Change or fill in an existing one | 1, 4, 5, 6 |

## 1. Read a document

This script prints texts and tables in order, with their styles:

```python read
import sys, docx
from docx.table import Table

doc = docx.Document(sys.argv[1])
for block in doc.iter_inner_content():          # paragraphs and tables, in document order
    if isinstance(block, Table):
        print(f"[table {len(block.rows)}x{len(block.columns)}, style {block.style.name if block.style else '-'}]")
        for row in block.rows:
            print("  | " + " | ".join(c.text.replace("\n", " / ") for c in row.cells))
    elif block.text.strip():
        print(f"[{block.style.name}] {block.text}")
for i, s in enumerate(doc.sections):
    print(f"[section {i}] header={s.header.paragraphs[0].text if s.header.paragraphs else ''!r} "
          f"footer={s.footer.paragraphs[0].text if s.footer.paragraphs else ''!r}")
```

An old `.doc` file is converted when it is uploaded: use the `.docx` named in the attachments block
(`derived/converted/...`). If the conversion failed, ask the user to save it as `.docx` from Word.

## 2. Plan before writing code

Decide these points first; they matter more than the formatting:

1. **Reader and purpose.** Who reads it, and what must they know or decide afterwards?
2. **Main point first.** A report opens with a short summary holding the conclusion, the key figures and what
   is asked of the reader. Background comes later.
3. **Outline.** Write the list of headings. Read alone, it must tell the story: "Costs fall by 12% in 2025"
   says more than "Costs". Use two heading levels, three only for long manuals.
4. **Right form for each piece.** Reasoning: paragraphs of 3 to 5 sentences. Parallel items: bullets. Steps in
   order: numbered list. Values to compare: table. Trend: chart image. Do not turn everything into bullets.
5. **Real content only.** Use the facts the user gave or that you found in their files. Never invent figures,
   names, dates or sources: mark a gap as `[da completare: ...]` in the document's language and list the gaps in
   your answer.

Usual structures:

| Document | Structure |
|---|---|
| Report | Title, author and date; summary; findings by topic; conclusions; next steps with owner and date |
| Offer | Title and client; the need; proposed solution; what is included and excluded; price table; timing; conditions; acceptance |
| Minutes | Date, place, participants; decisions; actions table (what, who, by when); discussion by topic |
| Letter | Sender; recipient; place and date; subject; body; closing; signature. One page, no headings |
| Manual or procedure | Purpose; who does what; numbered steps; exceptions; contacts |

If the user gave a page limit, cut words to respect it. Do not shrink the text below 10 pt or squeeze the margins,
and never drop a condition, a price or a warning without saying so.

## 3. Create a document

Copy this base into your script, then replace the content at the bottom. The helpers avoid the usual
`python-docx` traps, explained after the code.

```python create
import docx
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

FONT, ACCENT, GREY = "Calibri", "1F4E79", "595959"   # one accent colour, that of the user's brand if known
LANGUAGE = "it-IT"                                   # language of the text, for Word's spell checker

doc = docx.Document()

def set_style(name, size, bold=False, color=None, before=0, after=0, line=1.0):
    """Sets a built-in style, so the whole document changes from one place."""
    st = doc.styles[name]
    st.font.name, st.font.size, st.font.bold, st.font.italic = FONT, Pt(size), bold, False
    fonts = st.element.get_or_add_rPr().get_or_add_rFonts()
    for attr in ("asciiTheme", "hAnsiTheme", "eastAsiaTheme", "cstheme"):  # they win over font.name
        fonts.attrib.pop(qn("w:" + attr), None)
    if color:
        st.font.color.rgb = RGBColor.from_string(color)
    pf = st.paragraph_format
    pf.space_before, pf.space_after, pf.line_spacing = Pt(before), Pt(after), line

set_style("Normal", 11, after=8, line=1.15)
set_style("Title", 26, True, ACCENT, after=4)
set_style("Subtitle", 13, color=GREY, after=18)
set_style("Heading 1", 16, True, ACCENT, before=20, after=6)
set_style("Heading 2", 13, True, ACCENT, before=14, after=4)
set_style("Heading 3", 11, True, before=10, after=2)
set_style("List Bullet", 11, after=4, line=1.15)
set_style("List Number", 11, after=4, line=1.15)
set_style("Caption", 9, color=GREY, before=4, after=12)
for line in doc.styles["Title"].element.xpath(".//w:pBdr"):
    line.getparent().remove(line)                    # default blue line under the title
for border in doc.styles["Table Grid"].element.xpath(".//w:tblBorders/*"):
    border.set(qn("w:color"), "BFBFBF")              # light grey grid instead of black
for lang in doc.styles.element.xpath("w:docDefaults//w:lang"):
    lang.set(qn("w:val"), LANGUAGE)

section = doc.sections[0]                            # A4; US Letter is 21.59 x 27.94 cm
section.page_width, section.page_height = Cm(21), Cm(29.7)
section.left_margin = section.right_margin = Cm(2.5)
section.top_margin = section.bottom_margin = Cm(2.5)
TEXT_CM = 16.0                                       # page width less the margins

def field(paragraph, code, shown="1"):
    """Adds a Word field (PAGE, NUMPAGES, TOC...); `shown` is what is seen before Word updates it."""
    for kind, text in (("begin", None), (None, code), ("separate", None), ("text", shown), ("end", None)):
        run = paragraph.add_run()
        if kind in ("begin", "separate", "end"):
            el = OxmlElement("w:fldChar")
            el.set(qn("w:fldCharType"), kind)
        elif kind is None:
            el = OxmlElement("w:instrText")
            el.set(qn("xml:space"), "preserve")
            el.text = f" {text} "
        else:
            run.text = text
            continue
        run._r.append(el)

def table(headers, rows, widths_cm, numeric=(), total=False):
    """Table with a repeated header row; `numeric` lists the right-aligned columns, `total` bolds the last row."""
    t = doc.add_table(rows=1 + len(rows), cols=len(headers), style="Table Grid")
    t.alignment, t.autofit = WD_TABLE_ALIGNMENT.CENTER, False
    for r, values in enumerate([headers, *rows]):
        props = t.rows[r]._tr.get_or_add_trPr()
        props.append(OxmlElement("w:cantSplit"))     # a row never breaks across pages
        if r == 0:
            props.append(OxmlElement("w:tblHeader"))
        for c, value in enumerate(values):
            cell = t.cell(r, c)
            cell.width = Cm(widths_cm[c])            # Word reads the width of cells, not of columns
            p = cell.paragraphs[0]
            p.paragraph_format.space_before = p.paragraph_format.space_after = Pt(3)
            p.paragraph_format.keep_with_next = r < len(rows) and len(rows) <= 12   # short table on one page
            p.alignment = WD_ALIGN_PARAGRAPH.RIGHT if c in numeric else WD_ALIGN_PARAGRAPH.LEFT
            run = p.add_run(str(value))
            run.font.size = Pt(10)
            run.bold = r == 0 or (total and r == len(rows))
            if r == 0:
                run.font.color.rgb = RGBColor(255, 255, 255)
                shade = OxmlElement("w:shd")
                for k, v in (("val", "clear"), ("color", "auto"), ("fill", ACCENT)):
                    shade.set(qn("w:" + k), v)
                cell._tc.get_or_add_tcPr().append(shade)
    for c, w in enumerate(widths_cm):
        t.columns[c].width = Cm(w)
    return t

def bullets(items):
    for item in items:
        doc.add_paragraph(item, style="List Bullet")

def numbered(items):
    """Numbered list that starts again from 1 (the style alone continues the previous list)."""
    numbering = doc.part.numbering_part.element
    style_num = doc.styles["List Number"].element.pPr.numPr.numId.val
    abstract = next(n for n in numbering.num_lst if n.numId == style_num).abstractNumId.val
    num = numbering.add_num(abstract)
    num.add_lvlOverride(ilvl=0).add_startOverride(1)
    for item in items:
        p = doc.add_paragraph(item, style="List Number")
        props = p._p.get_or_add_pPr().get_or_add_numPr()
        props.get_or_add_ilvl().val, props.get_or_add_numId().val = 0, num.numId

def picture(path, caption, alt, width_cm=TEXT_CM):
    """Centred image with a caption; `alt` describes it to who cannot see it."""
    p = doc.add_paragraph()
    p.alignment, p.paragraph_format.keep_with_next = WD_ALIGN_PARAGRAPH.CENTER, True
    shape = p.add_run().add_picture(path, width=Cm(width_cm))
    shape._inline.docPr.set("descr", alt)
    doc.add_paragraph(caption, style="Caption").alignment = WD_ALIGN_PARAGRAPH.CENTER

# --- header, footer, properties
doc.core_properties.title, doc.core_properties.author = "Offerta commerciale", ""
doc.core_properties.comments = ""                    # the library writes its own name here
footer = section.footer.paragraphs[0]
footer.alignment = WD_ALIGN_PARAGRAPH.RIGHT
field(footer, "PAGE")
footer.add_run(" / ")
field(footer, "NUMPAGES")

# --- content: replace from here
doc.add_paragraph("Offerta commerciale", style="Title")
doc.add_paragraph("Rossi S.r.l. | 12 marzo 2025", style="Subtitle")
doc.add_heading("In sintesi", level=1)
p = doc.add_paragraph("Il servizio costa ")
p.add_run("4.200 € all'anno").bold = True
p.add_run(" e parte entro 30 giorni dalla firma.")
doc.add_heading("Cosa comprende", level=1)
bullets(["Assistenza in orario d'ufficio", "Aggiornamenti inclusi"])
doc.add_heading("Prezzi", level=1)
table(["Voce", "Quantità", "Importo"],
      [["Canone annuo", "1", "3.600 €"], ["Attivazione", "1", "600 €"], ["Totale", "", "4.200 €"]],
      [9, 3, 4], numeric=(1, 2), total=True)
doc.add_heading("Prossimi passi", level=1)
numbered(["Firma dell'offerta", "Riunione di avvio", "Attivazione del servizio"])
doc.save("workspace/Offerta.docx")
```

### Layout rules

- **Styles, not manual formatting.** Every heading is `add_heading(text, level=n)`: a bold paragraph is not a
  heading, and Word's navigation and table of contents ignore it. Never skip a level.
- **Space comes from the styles.** No empty paragraphs to make room, no spaces or tabs to align. A new page is
  `paragraph_format.page_break_before = True` on the heading that starts it.
- **Lists use the list styles.** Never type `•`, `-` or `1.` by hand. One paragraph per item, never `\n`.
- **Sober look.** One font, one accent colour, body text at 10.5 to 12 pt, left aligned. Bold for a few key words.
- **Tables**: header row, unit in the header or in every cell, numbers aligned right, widths that add up to the
  text width (16 cm here). More than 6 columns: use a landscape section.
- **Images**: introduce each one in the text, give it a caption, keep it within the text width. Draw charts with
  matplotlib at `dpi=200`, with the same font and accent colour as the document.
- **Header and footer**: page numbers from two pages up. A one-page letter has none.

### When needed

- **Table of contents** (from about 8 pages, with headings made as above):
  `field(doc.add_paragraph(), 'TOC \\o "1-2" \\h \\z \\u', "Clic destro > Aggiorna campo")`. Python cannot
  compute it: tell the user to right-click it and choose "Aggiorna campo".
- **Landscape section**: `s = doc.add_section()`, then swap `s.page_width` and `s.page_height` and set
  `s.orientation = docx.enum.section.WD_ORIENT.LANDSCAPE`. Add another section to go back to portrait.
- **Company template**: open the user's file with `docx.Document(path)`, remove its sample body and use ITS
  styles (list them with `[s.name for s in doc.styles]`); do not apply `set_style`.

## 4. Change an existing document

Keep the user's fonts, styles and structure: change only what was asked. Do not rebuild the document from its
text, because that loses its formatting.

Word splits a sentence into several "runs", so a phrase you can read is often not inside one run, and
`paragraph.text = ...` erases bold, links and images. Replace text with this:

```python edit
import copy, docx
from docx.oxml.ns import qn
from docx.text.paragraph import Paragraph

def all_paragraphs(doc):
    """Every paragraph: body, tables (nested too), text boxes, headers and footers."""
    roots = [doc.element.body]
    for s in doc.sections:
        for part in (s.header, s.footer, s.first_page_header, s.first_page_footer):
            if not part.is_linked_to_previous:
                roots.append(part._element)
    for root in roots:
        for p in root.iter(qn("w:p")):
            yield Paragraph(p, doc)

def replace(doc, old, new):
    """Replaces `old` with `new` keeping the format of its first character. Returns how many were changed."""
    count = 0
    for p in all_paragraphs(doc):
        start = 0
        while (at := "".join(r.text for r in p.runs).find(old, start)) >= 0:
            pos, end, first = 0, at + len(old), True
            for run in p.runs:
                text, a = run.text, pos
                pos += len(text)
                if pos <= at or a >= end or not text:
                    continue
                keep_left, keep_right = text[:max(0, at - a)], text[max(0, end - a):]
                run.text = keep_left + (new if first else "") + keep_right
                first = False
            count, start = count + 1, at + len(new)
    return count

def insert_after(paragraph, text):
    """New paragraph after `paragraph`, with its style and the format of its first run."""
    twin = copy.deepcopy(paragraph._p)
    paragraph._p.addnext(twin)
    new = Paragraph(twin, paragraph._parent)
    for run in new.runs[1:]:
        run._r.getparent().remove(run._r)
    if new.runs:
        new.runs[0].text = text
    else:
        new.add_run(text)
    return new

def add_row(table, values, like=-1):
    """New row at the end of `table`, formatted like row `like`."""
    twin = copy.deepcopy(table.rows[like]._tr)
    table._tbl.append(twin)
    for cell, value in zip(table.rows[-1].cells, values):
        p = cell.paragraphs[0]
        for run in p.runs[1:]:
            run._r.getparent().remove(run._r)
        if p.runs:
            p.runs[0].text = str(value)
        else:
            p.add_run(str(value))

doc = docx.Document("uploads/Offerta.docx")               # the original, only read
print(replace(doc, "4.200 €", "4.500 €"), "replaced")       # 0 means the text was not found: look again
doc.save("workspace/Offerta_rev1.docx")             # a new file
```

To fill in a form, replace each placeholder (`{{cliente}}`, `[NOME]`, `____`) and check that none is left.

### What the library cannot handle

Look for these parts first: print `zipfile.ZipFile(path).namelist()`.

| The document contains | What to do |
|---|---|
| Tracked changes (`<w:ins`, `<w:del` in `word/document.xml`) | `python-docx` does not see inserted text. Ask the user whether to accept the changes in Word first |
| Content controls (`<w:sdt`), SmartArt, embedded objects | They survive a save, but the library does not see their text: edit the XML |
| Comments (`word/comments.xml`) | They survive if you do not rewrite the paragraphs they refer to |
| Table of contents, cross-references | Not recomputed: tell the user to update the fields in Word (Ctrl+A, F9) |

**Editing the XML**: a `.docx` is a ZIP. With `zipfile`, copy every entry of the original into a new file in
`workspace/`, changing only `word/document.xml` with a precise string replacement; leave the other entries as
they are. Escape `&`, `<` and `>` in the text you insert. If neither way is safe, say what would be lost and ask.

## 5. Check the result

Run this on the generated file and fix every `!!` line, then read the outline as the reader would:

```python check
import re, sys, docx

doc = docx.Document(sys.argv[1])                     # fails here if the file is damaged
level = 0
paragraphs = list(doc.paragraphs)
for p in paragraphs:
    style, text = p.style.name, p.text.strip()
    if m := re.fullmatch(r"Heading (\d)", style):
        n = int(m[1])
        print("  " * n + text)
        if n > level + 1:
            print(f"!! heading level skipped before: {text}")
        if (after := p._p.getnext()) is None or after.tag.endswith("sectPr"):
            print(f"!! heading with nothing after it: {text}")
        level = n
    if re.match(r"[•\-–*]\s|\d+[.)]\s", text) and style.startswith(("Normal", "Body")):
        print(f"!! list typed by hand: {text[:60]}")
    if style == "Normal" and text and len(text) < 80 and p.runs and all(r.bold for r in p.runs if r.text.strip()):
        print(f"!! bold line used as a heading? {text}")
empty = sum(1 for a, b in zip(paragraphs, paragraphs[1:]) if not a._p.xpath(".//w:drawing|.//w:br|.//w:sectPr")
            and not a.text.strip() and not b.text.strip())
if empty:
    print(f"!! {empty} pairs of empty paragraphs used as spacing")
text = "\n".join(t.text or "" for t in doc.element.body.iter("{*}t"))
for m in re.finditer(r"\{\{.*?\}\}|lorem ipsum|\bTODO\b|\bXXX+\b|\[(?:da completare|insert|nome)[^\]]*\]", text, re.I):
    print(f"!! placeholder left: {m[0]}")
print(f"{len(paragraphs)} paragraphs, {len(doc.tables)} tables, {len(doc.inline_shapes)} images, {len(text.split())} words")
```

A `[da completare: ...]` you left on purpose is fine: tell the user. After an edit, run it on the original too:
tables and images must be as many as before, apart from what you were asked to change. You cannot see the pages
from here, so never claim that you checked how they look.

## 6. Deliver it, once

- Save the final file in `workspace/` with a clear name in the user's language (`Offerta.docx`): the user downloads it from
  the chat. For a changed file keep the original name and add what it is, e.g. `_rev1`, so the two are not confused.
- If the user asked for another destination (file server, email, cloud storage), send the checked file there with the
  tools of that service, once, and ask before replacing a file that exists.
- After that **the request is fulfilled**: do not generate the file again. Say what was done, the name of the file,
  and what is left to complete, such as a table of contents to update or a gap to fill.
