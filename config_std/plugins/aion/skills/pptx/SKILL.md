---
name: pptx
description: "Create, edit, fill in or read PowerPoint presentations (.pptx) with Python: one message per slide, a consistent theme, native charts and tables and text that fits. Use whenever the user mentions PowerPoint, slides, a deck, a pitch or a presentation as a file, or a .pptx file. Not for Word (docx), spreadsheets (xlsx) or PDF (pdf)."
tags: [office, powerpoint, slides, presentation]
status: verified
source: curated
version: 10
---

# PowerPoint presentations (.pptx)

Two rules hold for every task:

- **Never save over a file of the user.** Files in `uploads/`, `project/` and `agent/` are only read. Write the
  result in `workspace/`, check it, then deliver it.
- **Use the Python that is already there.** `python-pptx` (`import pptx`), `Pillow` and `matplotlib` are installed: never install them again, and use no
  Node package for this. Write each script with `sandbox_write_workspace_file` as `workspace/<name>.py` and run it with
  `sandbox_run_python_file`, passing its arguments in `extra_args`. Scripts run in the root of the session, so paths
  look like `uploads/deck.pptx` and `workspace/deck.pptx`.

| Task | Go to |
|---|---|
| Understand a presentation | 1 |
| Create a new one | 2, 3, 5, 6 |
| Change or fill in an existing one, or use a company template | 1, 4, 5, 6 |

## 1. Read a presentation

This script prints the texts, tables and notes, with the names and positions of the shapes you need to change them:

```python read
import sys
from pptx import Presentation

prs = Presentation(sys.argv[1])
print(f"slide {prs.slide_width.inches:.2f} x {prs.slide_height.inches:.2f} in; layouts:",
      [(i, l.name) for i, l in enumerate(prs.slide_layouts)])
for n, slide in enumerate(prs.slides, 1):
    print(f"--- {n} ({slide.slide_layout.name})")
    for s in slide.shapes:
        kind = f"placeholder {s.placeholder_format.idx}" if s.is_placeholder else str(s.shape_type).split(" ")[0]
        box = [round((v or 0) / 914400, 2) for v in (s.left, s.top, s.width, s.height)]
        print(f"  [{s.shape_id}] {s.name} | {kind} | {box} | {s.text_frame.text[:80]!r}" if s.has_text_frame
              else f"  [{s.shape_id}] {s.name} | {kind} | {box}")
        if getattr(s, "has_table", False):
            for row in s.table.rows:
                print("    | " + " | ".join(c.text for c in row.cells))
    if slide.has_notes_slide:
        print("  notes:", slide.notes_slide.notes_text_frame.text[:200])
```

An old `.ppt` file cannot be opened: ask the user to save it as `.pptx` from PowerPoint.

## 2. Plan before writing code

Write the outline first, one line per slide: **title | what is shown | layout**.

1. **Audience and aim.** What must they decide, know or do at the end? Projected slides carry few words and the rest
   goes in the notes; slides sent by email must be understood alone.
2. **Number of slides.** For a talk, about one every two minutes. Without instructions, 6 to 10.
3. **One message per slide, and the title states it**: "Le vendite crescono del 18% nel Nord", not "Vendite". The
   titles read one after the other must tell the whole story. At most two lines, no full stop.
4. **Order.** Cover; the conclusion or the request; the arguments, strongest first; next steps with owner and date.
   Section slides only from about 12 slides up.
5. **Show, do not list.** Choose the form from the content and vary it along the deck:

| Content | Form |
|---|---|
| One to three key figures | Big numbers with a short label |
| Trend, comparison, share | Native chart, with the point to notice written beside it |
| Two options, before and after | Two columns with the same structure |
| Three or four parallel ideas | Cards in a row, a short title and one sentence each |
| Process, plan over time | Numbered steps from left to right |
| Exact values | Table with at most 6 rows and 5 columns |
| Explanation with no structure | At most 5 bullets of about 12 words, never on two slides in a row |

6. **Real content only.** Never invent figures, quotes, customers or sources. Mark a gap as `[da completare: ...]` and
   list the gaps in your answer. Put the source of the data in small text at the bottom of the slide.

## 3. Create a presentation

Copy this base into your script, then replace the slides at the bottom. It turns the library's old 4:3 template into
a 16:9 one with its own colours and fonts. Positions are in inches on a 13.33 x 7.5 slide; content goes from x 0.6
to 12.73 and from y 1.7 to 6.8.

```python create
import copy
from lxml import etree
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LABEL_POSITION, XL_LEGEND_POSITION
from pptx.enum.dml import MSO_THEME_COLOR as C
from pptx.enum.shapes import MSO_SHAPE, PP_PLACEHOLDER
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.opc.constants import RELATIONSHIP_TYPE as RT
from pptx.oxml.ns import qn
from pptx.util import Inches, Pt

# Choose the colours for THIS subject or brand: dk2 dark for titles, lt2 very light for cards, accent1 the main
# colour, accent2 only to point at something.
THEME = {"dk1": "262626", "lt1": "FFFFFF", "dk2": "12355B", "lt2": "EEF3F8", "accent1": "1B6CA8", "accent2": "E07A1F",
         "accent3": "5B8E7D", "accent4": "8C6BB1", "accent5": "7F8C9A", "accent6": "C44E52"}
HEAD_FONT, BODY_FONT = "Calibri", "Calibri"          # fonts every Office has
LEFT, WIDTH = 0.6, 12.13

prs = Presentation()
ratio = Inches(13.333) / prs.slide_width
prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
master = prs.slide_master

theme = master.part.part_related_by(RT.THEME)        # colours and fonts live in the theme, not on the shapes
root = etree.fromstring(theme.blob)
for name, value in THEME.items():
    node = root.find(f".//{qn('a:clrScheme')}/{qn('a:' + name)}")
    for old in list(node):
        node.remove(old)
    etree.SubElement(node, qn("a:srgbClr")).set("val", value)
for tag, font in (("a:majorFont", HEAD_FONT), ("a:minorFont", BODY_FONT)):
    root.find(f".//{qn(tag)}/{qn('a:latin')}").set("typeface", font)
theme._blob = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)

def place(shape, x, y, w, h):
    shape.left, shape.top, shape.width, shape.height = (Inches(v) for v in (x, y, w, h))

for holder in (master, *prs.slide_layouts):          # widen every layout from 4:3 to 16:9
    for s in holder.placeholders:
        if s._element.spPr.find(qn("a:xfrm")) is not None:
            s.left, s.width = int(s.left * ratio), int(s.width * ratio)
        if s.placeholder_format.type == PP_PLACEHOLDER.SLIDE_NUMBER:
            place(s, 11.73, 6.95, 1.0, 0.3)
        elif holder is master and s.placeholder_format.type == PP_PLACEHOLDER.TITLE:
            place(s, LEFT, 0.45, WIDTH, 1.0)
            s.text_frame.vertical_anchor = MSO_ANCHOR.MIDDLE
            s.text_frame.margin_left = 0             # the title lines up with the content below
        elif holder is master and s.placeholder_format.type == PP_PLACEHOLDER.BODY:
            place(s, LEFT, 1.7, WIDTH, 5.0)
            s.text_frame.margin_left = 0
styles = master._element.find(qn("p:txStyles"))
level = styles.find(f"{qn('p:titleStyle')}/{qn('a:lvl1pPr')}")
level.set("algn", "l")
run = level.find(qn("a:defRPr"))
run.set("sz", "2800")
run.set("b", "1")
run.find(f".//{qn('a:schemeClr')}").set("val", "tx2")
for n, size in enumerate((2000, 1800, 1600, 1400, 1400), 1):
    styles.find(f"{qn('p:bodyStyle')}/{qn(f'a:lvl{n}pPr')}/{qn('a:defRPr')}").set("sz", str(size))

COVER, CONTENT, SECTION, TITLE_ONLY = (prs.slide_layouts[i] for i in (0, 1, 2, 5))
for layout, title_y in ((COVER, 2.3), (SECTION, 2.6)):   # dark slides, text on the left
    layout.background.fill.solid()
    layout.background.fill.fore_color.theme_color = C.TEXT_2
    head, sub = layout.placeholders[0], layout.placeholders[1]
    place(head, 0.9, title_y, 11.0, 1.6)
    place(sub, 0.9, title_y + 1.75, 11.0, 0.9)
    for s, size, anchor in ((head, 40, MSO_ANCHOR.BOTTOM), (sub, 20, MSO_ANCHOR.TOP)):
        s.text_frame.vertical_anchor = anchor
        lst = s._element.txBody.find(qn("a:lstStyle"))
        for old in list(lst):
            lst.remove(old)
        lvl = etree.SubElement(lst, qn("a:lvl1pPr"), algn="l", marL="0", indent="0")
        etree.SubElement(lvl, qn("a:buNone"))
        rpr = etree.SubElement(lvl, qn("a:defRPr"), sz=str(size * 100), b="1" if s is head else "0", cap="none")
        etree.SubElement(etree.SubElement(rpr, qn("a:solidFill")), qn("a:schemeClr")).set("val", "bg1")

def new_slide(layout, title, notes=None):
    """Adds a slide with its title in the real title placeholder, the page number and the speaker notes."""
    slide = prs.slides.add_slide(layout)
    slide.shapes.title.text = title
    if layout not in (COVER, SECTION):
        for s in layout.placeholders:                # the library does not copy the slide number by itself
            if s.placeholder_format.type == PP_PLACEHOLDER.SLIDE_NUMBER:
                slide.shapes._spTree.append(copy.deepcopy(s._element))
    if notes:
        slide.notes_slide.notes_text_frame.text = notes
    return slide

def text(slide, x, y, w, h, content, size=16, bold=False, color=C.TEXT_1, align=PP_ALIGN.LEFT, anchor=MSO_ANCHOR.TOP):
    """Text box; `content` is a string or a list of paragraphs."""
    tf = slide.shapes.add_textbox(*(Inches(v) for v in (x, y, w, h))).text_frame
    tf.word_wrap, tf.vertical_anchor = True, anchor
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0   # edges line up with other shapes
    for i, line in enumerate([content] if isinstance(content, str) else content):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.alignment, p.space_after = align, Pt(6)
        r = p.add_run()
        r.text, r.font.size, r.font.bold, r.font.color.theme_color = line, Pt(size), bold, color
    return tf

def bullets(slide, items):
    """Fills the content placeholder: its bullets are the real ones of the layout."""
    tf = slide.placeholders[1].text_frame
    for i, item in enumerate(items):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.text, p.space_after = item, Pt(10)

def cards(slide, items, y=2.0, h=3.6, gap=0.35, number=False):
    """Row of 2 to 4 equal cards from (heading, sentence); with `number` the heading is a big figure. Choose `h` so
    that the text fills the card."""
    w = (WIDTH - gap * (len(items) - 1)) / len(items)
    for i, (heading, sentence) in enumerate(items):
        x = LEFT + i * (w + gap)
        box = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, *(Inches(v) for v in (x, y, w, h)))
        box.fill.solid()
        box.fill.fore_color.theme_color = C.BACKGROUND_2
        box.line.fill.background()
        box.shadow.inherit = False
        head_h = 1.1 if number else 0.8
        text(slide, x + 0.3, y + 0.3, w - 0.6, head_h, heading, 44 if number else 20, True, C.ACCENT_1)
        text(slide, x + 0.3, y + 0.4 + head_h, w - 0.6, h - head_h - 0.7, sentence, 16)

def chart(slide, kind, categories, series, x=LEFT, y=1.7, w=7.6, h=4.9, number_format="#,##0", highlight=None):
    """Native chart the user can edit; `series` is {name: values}, `highlight` the index of the bar to point at."""
    data = CategoryChartData(number_format=number_format)
    data.categories = categories
    for name, values in series.items():
        data.add_series(name, values)
    ch = slide.shapes.add_chart(kind, *(Inches(v) for v in (x, y, w, h)), data).chart
    ch.font.size, ch.font.name, ch.has_title = Pt(14), BODY_FONT, False    # the slide title says it already
    ch.has_legend = len(series) > 1 or kind in (XL_CHART_TYPE.PIE, XL_CHART_TYPE.DOUGHNUT)
    if ch.has_legend:
        ch.legend.position, ch.legend.include_in_layout = XL_LEGEND_POSITION.BOTTOM, False
    plot = ch.plots[0]
    plot.vary_by_categories = kind in (XL_CHART_TYPE.PIE, XL_CHART_TYPE.DOUGHNUT)   # else one colour per series
    if len(series) == 1:                             # values on the marks, so the axis and its grid are noise
        plot.has_data_labels = True
        plot.data_labels.number_format, plot.data_labels.number_format_is_linked = number_format, False
        plot.data_labels.show_value = True
        if kind in (XL_CHART_TYPE.COLUMN_CLUSTERED, XL_CHART_TYPE.BAR_CLUSTERED):
            plot.gap_width, plot.data_labels.position = 60, XL_LABEL_POSITION.OUTSIDE_END
            ch.value_axis.visible = ch.value_axis.has_major_gridlines = False
            ch.value_axis.minimum_scale = 0
    if highlight is not None:
        fill = plot.series[0].points[highlight].format.fill
        fill.solid()
        fill.fore_color.theme_color = C.ACCENT_2
    return ch

def table(slide, headers, rows, widths, y=1.8, size=14, numeric=()):
    """Table with a dark header and no banding; `numeric` lists the right-aligned columns."""
    t = slide.shapes.add_table(len(rows) + 1, len(headers), Inches(LEFT), Inches(y), Inches(sum(widths)),
                               Inches(0.45 * (len(rows) + 1))).table
    t.horz_banding = False
    for c, w in enumerate(widths):
        t.columns[c].width = Inches(w)
    for r, values in enumerate([headers, *rows]):
        for c, value in enumerate(values):
            cell = t.cell(r, c)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            cell.fill.solid()
            cell.fill.fore_color.theme_color = C.TEXT_2 if r == 0 else C.BACKGROUND_2 if r % 2 == 0 else C.BACKGROUND_1
            p = cell.text_frame.paragraphs[0]
            p.alignment = PP_ALIGN.RIGHT if c in numeric else PP_ALIGN.LEFT
            run = p.add_run()
            run.text, run.font.size, run.font.bold = str(value), Pt(size), r == 0
            run.font.color.theme_color = C.BACKGROUND_1 if r == 0 else C.TEXT_1
    return t

# --- slides: replace from here
s = new_slide(COVER, "Vendite 2025: il Nord traina la crescita")
s.placeholders[1].text = "Riunione commerciale | 12 marzo 2025"

s = new_slide(TITLE_ONLY, "Il 2025 chiude sopra gli obiettivi", notes="Aprire con il dato sul fatturato.")
cards(s, [("+18%", "Fatturato rispetto al 2024"), ("42", "Nuovi clienti"), ("96%", "Clienti che rinnovano")],
      y=2.4, h=2.4, number=True)

s = new_slide(TITLE_ONLY, "Il Nord vende più di Centro e Sud insieme")
chart(s, XL_CHART_TYPE.COLUMN_CLUSTERED, ["Nord", "Centro", "Sud"], {"Fatturato": (620, 310, 240)}, highlight=0)
text(s, 8.7, 2.2, 4.0, 0.5, "Cosa significa", 20, True, C.ACCENT_1)
text(s, 8.7, 2.8, 4.0, 3.0, ["Il Nord pesa per il 53% del totale.", "Il Sud cresce, ma parte da una base piccola."])
text(s, LEFT, 6.75, 9.0, 0.3, "Fatturato in migliaia di euro. Fonte: gestionale, marzo 2025", 11)

s = new_slide(CONTENT, "Tre scelte per il prossimo trimestre")
bullets(s, ["Assumere due venditori per il Centro", "Rinnovare il listino entro aprile", "Chiudere i contratti in scadenza"])

s = new_slide(TITLE_ONLY, "Prossimi passi")
table(s, ["Attività", "Chi", "Entro"], [["Nuovo listino", "Vendite", "30/04"], ["Selezione venditori", "HR", "15/05"]],
      [7.0, 3.0, 2.13])

prs.core_properties.title, prs.core_properties.author = "Vendite 2025", ""
prs.save("workspace/Vendite.pptx")
```

### Design rules

- **The title is always in the title placeholder**, in the same place on every content slide. Never a text box: the
  outline and screen readers would not find it.
- **Colours from the theme** (`C.ACCENT_1`), so the user can restyle the deck in one click. One colour dominates; the
  second accent marks only what matters. Dark text on light, or white on dark, nothing in between.
- **Sizes**: titles 28 pt, card headings 20, body 16 to 20, never below 14; only sources and page numbers at 11.
  If the text does not fit, cut words or split the slide: do not shrink it.
- **Space**: 0.6 in margins, equal gaps between equal things, shared edges. Empty space is fine; a crowded slide is
  not. When a slide has little on it, make the main thing bigger instead of adding decoration.
- **No filler**: no lines under titles, coloured strips, clip art, or icons that say nothing.
- **Left aligned text**; only big numbers and short labels can be centred.
- **Charts and tables are native**, never pictures, so the user can edit them. At most 4 series; a pie with at most
  5 parts. Same colour for the same thing along the whole deck.
- **Images**: `slide.shapes.add_picture(path, x, y, width=...)` with only one of width and height, to keep the
  proportions. Describe it in `pic._element.nvPicPr.cNvPr.set("descr", "...")`.

## 4. Change an existing presentation or use a template

Keep the deck's own layouts, fonts and colours; do not apply the base of section 3. Find the shapes with the script
of section 1.

- **Text**: `text_frame.text = ...` erases the formatting. Change the runs instead:

```python edit
from pptx import Presentation

def set_text(paragraph, new):
    """New text for a paragraph, with the format of its first run."""
    runs = paragraph.runs
    if not runs:
        paragraph.add_run().text = new
        return
    runs[0].text = new
    for r in runs[1:]:
        r._r.getparent().remove(r._r)

def shapes_of(shapes):
    """Every shape, also inside groups."""
    for s in shapes:
        if s.shape_type == 6:                        # group
            yield from shapes_of(s.shapes)
        else:
            yield s

def replace(prs, old, new):
    """Replaces `old` in text boxes, tables and notes. Returns how many paragraphs changed."""
    count = 0
    for slide in prs.slides:
        frames = [s.text_frame for s in shapes_of(slide.shapes) if s.has_text_frame]
        frames += [c.text_frame for s in shapes_of(slide.shapes) if getattr(s, "has_table", False)
                   for row in s.table.rows for c in row.cells]
        if slide.has_notes_slide:
            frames.append(slide.notes_slide.notes_text_frame)
        for p in (p for f in frames if f is not None for p in f.paragraphs):
            whole = "".join(r.text for r in p.runs)
            if old not in whole:
                continue
            count += 1
            inside = [r for r in p.runs if old in r.text]
            if inside:                               # the usual case: the format of the other runs is kept
                for r in inside:
                    r.text = r.text.replace(old, new)
            else:
                set_text(p, whole.replace(old, new))
    return count

def delete_slide(prs, number):
    """Removes slide `number` (from 1)."""
    ids = prs.slides._sldIdLst
    node = ids[number - 1]
    prs.part.drop_rel(node.rId)
    ids.remove(node)

def move_slide(prs, number, to):
    """Moves slide `number` to position `to` (from 1)."""
    ids = prs.slides._sldIdLst
    node = ids[number - 1]
    ids.remove(node)
    ids.insert(to - 1, node)

prs = Presentation("uploads/Vendite.pptx")                  # the original, only read
print(replace(prs, "marzo 2025", "aprile 2025"), "changed") # 0 means the text was not found: look again
prs.save("workspace/Vendite_rev1.pptx")                     # a new file
```

- **New slide**: `prs.slides.add_slide(layout)` with the layout the similar slides use, then fill its placeholders by
  `idx`. Remove an unused placeholder with `s._element.getparent().remove(s._element)`: an empty one shows "Click to
  add text". The library has no safe way to duplicate a slide that holds images or charts.
- **Data of a chart**: `chart.replace_data(CategoryChartData)` keeps its look.
- **Company template**: start from the user's file, delete the sample slides you do not need and use its layouts. If a
  layout has room for four items and you have three, remove the fourth completely, with its image.
- **Animations** refer to shapes: if you delete a shape from an animated slide, also remove its `p:timing` element.
- **SmartArt, video, embedded objects** survive a save but cannot be edited with the library. For a text inside
  SmartArt, change `ppt/diagrams/dataN.xml` and `drawingN.xml` in the ZIP with `zipfile`, copying every other entry as it
  is. If it is not safe, say what would be lost and ask.

## 5. Check the result

You cannot see the slides from here, so let this script measure them. Fix every `!!` line and run it again:

```python check
import math, re, sys
from pptx import Presentation

IN = 914400
prs = Presentation(sys.argv[1])                      # fails here if the file is damaged
W, H = prs.slide_width / IN, prs.slide_height / IN

def needed_height(s):
    """Rough height of the text in inches: an average character is half its size wide, a line 1.2 times as high."""
    tf, total = s.text_frame, 0
    room = max(0.2, (s.width - tf.margin_left - tf.margin_right) / IN)
    default = 28 if s.is_placeholder and s.placeholder_format.type in (1, 3) else 18
    for p in tf.paragraphs:
        size = max([r.font.size.pt for r in p.runs if r.font.size] or [default])
        lines = max(1, math.ceil(len(p.text) * size * 0.5 / 72 / room))
        total += lines * size * 1.2 / 72 + (p.space_after.pt / 72 if p.space_after is not None else 0)
    return total + (tf.margin_top + tf.margin_bottom) / IN

for n, slide in enumerate(prs.slides, 1):
    title = slide.shapes.title
    print(f"{n}. {title.text_frame.text if title is not None else '(no title)'}")
    if title is None or not title.text_frame.text.strip():
        print("!! no title")
    boxes = []
    for s in slide.shapes:
        if s.left is None or s.width is None or (s.is_placeholder and s.placeholder_format.type == 13):   # page number
            continue
        x, y, w, h = (v / IN for v in (s.left, s.top, s.width, s.height))
        if x < -0.01 or y < -0.01 or x + w > W + 0.01 or y + h > H + 0.01:
            print(f"!! {s.name} is outside the slide")
        content = s.text_frame.text.strip() if s.has_text_frame else ""
        if s.is_placeholder and s.has_text_frame and not content:
            print(f"!! empty placeholder: {s.name}")
        if content:
            if (need := needed_height(s)) > h * 1.05:
                print(f"!! text probably too long: {s.name} needs about {need:.1f} in, has {h:.1f}: {content[:50]!r}")
            for r in (r for p in s.text_frame.paragraphs for r in p.runs):
                if r.font.size and r.font.size.pt < 11:
                    print(f"!! text at {r.font.size.pt:g} pt: {r.text[:50]!r}")
            if re.search(r"\{\{|lorem ipsum|\bTODO\b|\bXXX+\b|\[(da completare|insert|nome)|click to add", content, re.I):
                print(f"!! placeholder left: {content[:60]!r}")
        if content or s.has_chart or getattr(s, "has_table", False) or s.shape_type == 13:   # 13 = picture
            boxes.append((s.name, x, y, x + w, y + h))
    for i, a in enumerate(boxes):                    # cards are empty shapes, so text over a card is not reported
        for b in boxes[i + 1:]:
            if min(a[3], b[3]) - max(a[1], b[1]) > 0.05 and min(a[4], b[4]) - max(a[2], b[2]) > 0.05:
                print(f"!! {a[0]} overlaps {b[0]}")
print(f"{len(prs.slides)} slides")
```

The text height is an estimate: when it is close to the limit, cut some words. In a deck of the user, compare with the
same check on the original and fix only what you caused. Then read the titles in order: do they tell the story? Never
claim that you checked how the slides look.

## 6. Deliver it, once

- Save the final file in `workspace/` with a clear name in the user's language (`Vendite.pptx`): the user downloads it from
  the chat. For a changed file keep the original name and add what it is, e.g. `_rev1`, so the two are not confused.
- If the user asked for another destination (file server, email, cloud storage), send the checked file there with the
  tools of that service, once, and ask before replacing a file that exists.
- After that **the request is fulfilled**: do not generate the file again. Say what was done, the name of the file,
  and what is left to complete.
