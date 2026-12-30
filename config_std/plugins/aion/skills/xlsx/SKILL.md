---
name: xlsx
description: "Create, edit, fill in, clean or analyse Excel workbooks (.xlsx, .xlsm) and CSV files with Python: live formulas, correct number formats, readable sheets and native charts. Use whenever the user mentions Excel, a spreadsheet or an .xlsx or .csv file, or asks for a budget, price list, schedule, register or table to compute with. Not for Word (docx), slides (pptx) or PDF (pdf)."
tags: [office, excel, spreadsheet, data]
status: verified
source: curated
version: 10
---

# Excel workbooks (.xlsx)

Two rules hold for every task:

- **Never save over a file of the user.** Files in `uploads/`, `project/` and `agent/` are only read. Write the
  result in `workspace/`, check it, then deliver it.
- **Use the Python that is already there.** `openpyxl` and `pandas` are installed: never install them again, and use no
  Node package for this. Write each script with `sandbox_write_workspace_file` as `workspace/<name>.py` and run it with
  `sandbox_run_python_file`, passing its arguments in `extra_args`. Scripts run in the root of the session, so paths
  look like `uploads/budget.xlsx` and `workspace/budget.xlsx`.

| Task | Go to |
|---|---|
| Understand a workbook, answer a question on its data | 1 |
| Create a new workbook | 2, 3, 5, 6 |
| Change or fill in an existing one | 1, 4, 5, 6 |

## 1. Read a workbook

A cell with a formula has two faces: the formula, and the last value Excel computed. Load the file twice to see both:

```python read
import sys, openpyxl

path = sys.argv[1]
formulas = openpyxl.load_workbook(path)                    # what is written in the cells
values = openpyxl.load_workbook(path, data_only=True)      # what Excel showed: NEVER save this one
for ws in formulas.worksheets:
    print(f"## {ws.title} {ws.dimensions} state={ws.sheet_state} tables={list(ws.tables)} "
          f"charts={len(ws._charts)} merged={[str(m) for m in ws.merged_cells.ranges][:5]}")
    for row in ws.iter_rows(max_row=30):                   # the first rows: raise it when needed
        for cell in row:
            if cell.value is not None:
                shown = values[ws.title][cell.coordinate].value
                extra = f"  -> {shown!r}" if isinstance(cell.value, str) and cell.value.startswith("=") else ""
                print(f"{cell.coordinate}: {cell.value!r}{extra}")
```

- For questions on large data use `pandas.read_excel(path, sheet_name=None, header=None)` first, to find where the
  header row really is, then read again with `header=n`. Check the types: a column of numbers read as text gives
  wrong sums. Keep codes, VAT numbers and postcodes as text (`dtype=str`), or they lose their leading zeros.
- Italian CSV files often use `;` and decimal commas: `pd.read_csv(path, sep=";", decimal=",", thousands=".")`,
  with `encoding="cp1252"` if `utf-8-sig` fails.
- An old `.xls` file cannot be opened: ask the user to save it as `.xlsx` from Excel.

## 2. Plan before writing code

1. **Question.** What will the user read or decide with this file? That result goes on the first sheet, at the top.
2. **Sheets.** Keep apart what has a different role: `Riepilogo` (results), `Ipotesi` (values the user can change),
   `Dati` (one row per record). A small table needs one sheet only. Name the sheets in the user's language.
3. **Data as a list.** One header row, one record per row, one kind of value per column, no blank rows, no merged
   cells and no subtotals in the middle. Filters, formulas and pivot tables need this shape.
4. **What is typed and what is computed.** Each assumption (rate, price, percentage) lives in one labelled cell;
   everything that follows from it is a formula.
5. **Real data only.** Never invent figures. An example value or an estimate of yours is labelled as such next to
   the cell, with its source when there is one.

If the user gave names of sheets or columns, or a formula, use exactly those.

## 3. Create a workbook

Copy this base into your script and adapt sheets and columns:

```python create
import datetime as dt
from openpyxl import Workbook
from openpyxl.chart import BarChart, Reference
from openpyxl.chart.shapes import GraphicalProperties
from openpyxl.drawing.line import LineProperties
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

FONT, ACCENT = "Calibri", "1F4E79"                   # one accent colour, that of the user's brand if known
EUR, PCT, DATE, INT = '#,##0.00 "€"', "0.0%", "dd/mm/yyyy", "#,##0"

wb = Workbook()

def title(ws, text, note=None):
    ws["A1"], ws["A1"].font = text, Font(name=FONT, size=16, bold=True, color=ACCENT)
    if note:
        ws["A2"], ws["A2"].font = note, Font(name=FONT, size=10, italic=True, color="595959")

def write_table(ws, top, headers, rows, formats, widths, total=()):
    """Writes a list with its header at row `top`. `formats` has one number format (or None) per column; `total`
    lists the columns (from 1) summed in a last row. Returns the first and the last row of the data."""
    first, last = top + 1, top + len(rows)
    thin = Side(style="thin", color="D9D9D9")
    for c, (name, width) in enumerate(zip(headers, widths), 1):
        cell = ws.cell(top, c, name)
        cell.font = Font(name=FONT, bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor=ACCENT)
        cell.alignment = Alignment(horizontal="right" if formats[c - 1] not in (None, DATE) else "left",
                                   vertical="center", wrap_text=True)
        ws.column_dimensions[get_column_letter(c)].width = width
    for r, row in enumerate(rows, first):
        for c, value in enumerate(row, 1):
            cell = ws.cell(r, c, value)
            cell.font, cell.border = Font(name=FONT), Border(bottom=thin)
            if formats[c - 1]:
                cell.number_format = formats[c - 1]
            if formats[c - 1] == DATE:
                cell.alignment = Alignment(horizontal="left")
    if total:
        for c in range(1, len(headers) + 1):
            cell = ws.cell(last + 1, c, "Totale" if c == 1 else None)
            if c in total:
                col = get_column_letter(c)
                cell.value, cell.number_format = f"=SUM({col}{first}:{col}{last})", formats[c - 1]
            cell.font, cell.border = Font(name=FONT, bold=True), Border(top=Side(style="medium", color=ACCENT))
    ws.auto_filter.ref = f"A{top}:{get_column_letter(len(headers))}{last}"
    ws.freeze_panes = ws.cell(first, 1)              # the header stays visible while scrolling
    ws.print_title_rows = f"{top}:{top}"             # and is repeated on every printed page
    return first, last

def finish(ws, landscape=False):
    """Screen and print setup, the same for every sheet."""
    ws.sheet_view.showGridLines = False
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.orientation = "landscape" if landscape else "portrait"
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0   # one page wide, as long as needed

summary = wb.active
summary.title = "Riepilogo"
inputs, data = wb.create_sheet("Ipotesi"), wb.create_sheet("Dati")

# --- assumptions: the cells the user can change
title(inputs, "Ipotesi", "Le celle in blu si possono modificare: il resto si ricalcola.")
inputs["A4"], inputs["B4"], inputs["C4"] = "Aliquota IVA", 0.22, "Aliquota ordinaria"
inputs["B4"].number_format = PCT
inputs["B4"].font = Font(name=FONT, color="0000FF")
inputs["B4"].fill = PatternFill("solid", fgColor="FFF9E5")
for col, width in zip("ABC", (28, 14, 40)):
    inputs.column_dimensions[col].width = width

# --- data: values typed, amounts computed
title(data, "Vendite")
records = [(dt.date(2025, 1, 15), "Nord", 10, 120.0), (dt.date(2025, 2, 3), "Sud", 4, 95.5),
           (dt.date(2025, 2, 20), "Nord", 7, 120.0)]
rows = [(*rec, f"=C{r}*D{r}", f"=E{r}*(1+Ipotesi!$B$4)") for r, rec in enumerate(records, 5)]   # data from row 5
first, last = write_table(data, 4, ["Data", "Zona", "Quantità", "Prezzo", "Imponibile", "Totale IVA incl."], rows,
                          [DATE, None, INT, EUR, EUR, EUR], [13, 14, 11, 13, 15, 17], total=(3, 5, 6))
choice = DataValidation(type="list", formula1='"Nord,Centro,Sud"', allow_blank=True)
data.add_data_validation(choice)
choice.add(f"B{first}:B{last}")

# --- summary: formulas over the data
title(summary, "Vendite per zona", "Importi al netto dell'IVA")
zones = ["Nord", "Sud"]
top, end = write_table(summary, 4, ["Zona", "Imponibile", "Quota"],
                       [(z, f"=SUMIFS(Dati!$E${first}:$E${last},Dati!$B${first}:$B${last},A{r})",
                         f"=IF(B${5 + len(zones)}=0,0,B{r}/B${5 + len(zones)})") for r, z in enumerate(zones, 5)],
                       [None, EUR, PCT], [22, 16, 12], total=(2, 3))

chart = BarChart()
chart.type, chart.style, chart.title, chart.legend = "bar", None, "Imponibile per zona (€)", None
chart.add_data(Reference(summary, min_col=2, min_row=top, max_row=end))
chart.set_categories(Reference(summary, min_col=1, min_row=top, max_row=end))
chart.series[0].graphicalProperties.solidFill = ACCENT
chart.x_axis.delete = chart.y_axis.delete = False    # openpyxl hides the axes in recent versions of Excel
chart.x_axis.scaling.orientation = "maxMin"          # horizontal bars: first row at the top...
chart.y_axis.crosses = "max"                         # ...and the values still at the bottom
chart.y_axis.majorGridlines.spPr = GraphicalProperties(ln=LineProperties(solidFill="D9D9D9"))
chart.y_axis.number_format, chart.y_axis.numFmt.sourceLinked = "#,##0", False
chart.title.overlay, chart.roundedCorners, chart.gapWidth = False, False, 60
chart.width, chart.height = 16, 7.5                  # cm
summary.add_chart(chart, "E4")

for ws in wb.worksheets:
    finish(ws, landscape=ws.title == "Riepilogo")
wb.calculation.fullCalcOnLoad = True                 # Excel computes everything when it opens the file
wb.properties.creator = ""
wb.save("workspace/Vendite.xlsx")
```

### Formulas

- **What can be computed is a formula, not a number from Python**: totals, percentages, differences, lookups. The
  file must stay right when the user changes a value. Python prepares and cleans the data.
- Write them as Excel stores them: **English names and commas**, `=IF(A1>0,SUM(B1:B5),0)`, never
  `=SE(A1>0;SOMMA(B1:B5);0)`. The user sees them translated in their Excel.
- Quote sheet names with spaces: `='Dati 2025'!B4`. Fix a reference that must not move when copied: `$B$4`.
- Prefer functions every Excel has: `SUMIFS`, `COUNTIFS`, `INDEX` with `MATCH`, `IFERROR`, `SUMPRODUCT`.
  `IFS`, `MAXIFS`, `MINIFS`, `TEXTJOIN` and `XLOOKUP` need the `_xlfn.` prefix in the file. Avoid `FILTER`, `SORT`,
  `UNIQUE` and `SEQUENCE`: from openpyxl they show one cell only.
- Protect divisions from zero with `IF`. Do not wrap everything in `IFERROR`: it hides real mistakes.
- No hidden constants: `=B5*(1+Ipotesi!$B$4)`, not `=B5*1.22`.
- Every row of a column has the same formula. An exception is highlighted and explained.

### Formats

- **Real types**: dates as `datetime.date`, numbers as numbers, percentages as fractions (`0.22` with `0.0%`).
  Never text such as `"1.200,00 €"`: it cannot be summed. Every new cell with a number needs its `number_format`,
  formulas included.
- Codes in English whatever the user's language: `#,##0.00` and `dd/mm/yyyy`; Excel shows them the local way.
  Close the quotes around a unit: `'#,##0 "kg"'`. A year is a plain number with format `0`.
- Colours with a meaning: blue text for typed assumptions, black for formulas. One accent colour for headers.
- Column widths wide enough for the longest value (`####` means too narrow); long text with `wrap_text=True`.
- Put the unit in the header (`Importo (€)`, `Peso (kg)`). Use conditional formatting only to point at what matters.
- **Charts are native** (`openpyxl.chart`), never images: bars to compare, line for a trend, pie only for at most 5
  parts of a total. The title says what is measured and in which unit. Place it beside or below the data.

## 4. Change an existing workbook

`wb = openpyxl.load_workbook(path)`, change the cells, save **in `workspace/`** with the same extension.

- **Follow the file's own conventions**: its fonts, colours, formats, language, position of the totals. Write only
  in the input cells and do not touch formulas you were not asked to change.
- **New row**: `ws.insert_rows()` does NOT update formulas, merged cells, charts or conditional formatting below. Add
  the record at the end of the data and correct the ranges by hand (`SUM(E5:E20)` becomes `SUM(E5:E21)`, also in
  other sheets, in `ws.auto_filter.ref` and in `ws.tables[name].ref`). Move a totals row with
  `ws.move_range("A21:F21", rows=1)`, then rewrite its formulas.
- **Style of a new cell**: copy it from the cell above with `new._style = copy.copy(old._style)`.
- **Merged cells**: only the top left one can be written.
- **Never save a workbook opened with `data_only=True`**: every formula would become a fixed number.
- **From pandas**: write the values into the existing sheet cell by cell. `df.to_excel(path)` replaces the whole file.

### What the library loses

Look for these parts first: print `zipfile.ZipFile(path).namelist()`.

| The file contains | What happens when openpyxl saves it |
|---|---|
| `xl/charts/` | Existing charts are rebuilt with part of their formatting lost |
| `xl/drawings/` with shapes or text boxes, `xl/slicers/` | Removed |
| `xl/pivotTables/` | Kept, but not refreshed; slicers linked to it are lost |
| `xl/vbaProject.bin` (`.xlsm`) | Macros are lost unless you load with `keep_vba=True` and keep the `.xlsm` extension |
| `xl/threadedComments/` | Become plain notes |
| Text partly bold inside a cell | Flattened unless you load with `rich_text=True` |

If one of these would be damaged, **edit the XML** instead: an `.xlsx` is a ZIP. With `zipfile`, copy every entry of
the original into a new file in `workspace/`, changing only `xl/worksheets/sheetN.xml` (the name to file
mapping is in `xl/workbook.xml` and its `.rels`). Write text as `<c r="B4" t="inlineStr"><is><t>...</t></is></c>`, keep
the `s="..."` style, and remove the old `<v>` from the formulas that depend on the change. If neither way is safe, say
what would be lost and ask.

## 5. Check the result

Nothing here computes Excel formulas, so check them in two steps. First run this and fix every `!!` line:

```python check
import re, sys, openpyxl
from openpyxl.formula import Tokenizer
from openpyxl.utils import range_boundaries

NEW = "IFS MAXIFS MINIFS TEXTJOIN CONCAT SWITCH XLOOKUP XMATCH LET".split()      # need the _xlfn. prefix
SPILL = "FILTER SORT SORTBY UNIQUE SEQUENCE".split()
ITALIAN = "SE SOMMA SOMMA.SE SOMMA.PIÙ.SE CONTA.SE CONTA.PIÙ.SE MEDIA CERCA.VERT INDICE CONFRONTA SE.ERRORE ARROTONDA OGGI".split()
wb = openpyxl.load_workbook(sys.argv[1])             # fails here if the file is damaged
formulas = 0
for ws in wb.worksheets:
    print(f"{ws.title}: {ws.dimensions}, {len(ws._charts)} charts")
    for cell in (c for row in ws.iter_rows() for c in row):
        v, where = cell.value, f"{ws.title}!{cell.coordinate}"
        if isinstance(v, str) and re.fullmatch(r"\s*-?[\d.]*\d,\d+\s*[€%]?\s*|#(REF|NAME\?|VALUE|DIV/0|N/A)!?", v):
            print(f"!! {where}: number or error stored as text: {v}")
        if not (isinstance(v, str) and v.startswith("=")):
            continue
        formulas += 1
        if v.count("(") != v.count(")") or ";" in re.sub(r'"[^"]*"', "", v):
            print(f"!! {where}: brackets or separators: {v}")
        if cell.number_format == "General":
            print(f"!! {where}: formula without a number format (fine only if it returns text)")
        for tok in Tokenizer(v).items:
            if tok.type == "FUNC" and tok.subtype == "OPEN" and tok.value[:-1].upper() in NEW + SPILL:
                print(f"!! {where}: {tok.value[:-1]} needs _xlfn. or shows one cell only")
            if tok.type == "FUNC" and tok.value[:-1].upper() in ITALIAN:
                print(f"!! {where}: use the English name of {tok.value[:-1]}")
            if tok.type != "OPERAND" or tok.subtype != "RANGE" or "[" in tok.value:
                continue
            sheet, _, ref = tok.value.rpartition("!")
            sheet = sheet.strip("'").replace("''", "'") or ws.title
            if sheet not in wb.sheetnames:
                print(f"!! {where}: sheet not found: {sheet}")
                continue
            try:
                c1, r1, c2, r2 = range_boundaries(ref.replace("$", ""))
            except ValueError:                       # a defined name, not a range
                if ref not in wb.defined_names and ref not in ws.defined_names:
                    print(f"!! {where}: unknown name: {ref}")
                continue
            if None in (c1, r1, c2, r2):             # whole column or row
                continue
            if sheet == ws.title and c1 <= cell.column <= c2 and r1 <= cell.row <= r2:
                print(f"!! {where}: refers to itself: {v}")
            cells = wb[sheet].iter_rows(r1, r2, c1, c2, values_only=True)
            if all(x is None for row in cells for x in row):
                print(f"!! {where}: refers to empty cells: {tok.value}")
print(f"{formulas} formulas checked")
```

Then **check the numbers**: compute the main totals with pandas from the same data, and reread two or three formulas
to see that they point at the right rows and columns. A range one row short gives no error, only a wrong total.
After an edit, compare the number of sheets, formulas and charts with the original.

The computed values appear when the file is opened in Excel: until then, previews (the chat's too) show the formula
cells empty. Tell the user in one sentence, and take the figures you quote from your pandas check.

## 6. Deliver it, once

- Save the final file in `workspace/` with a clear name in the user's language (`Vendite.xlsx`): the user downloads it from
  the chat. For a changed file keep the original name and add what it is, e.g. `_rev1`, so the two are not confused.
- If the user asked for another destination (file server, email, cloud storage), send the checked file there with the
  tools of that service, once, and ask before replacing a file that exists.
- After that **the request is fulfilled**: do not generate the file again. Say what was done, the name of the file,
  the main figures and the assumptions you made.
