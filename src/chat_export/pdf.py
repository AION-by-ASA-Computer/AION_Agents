"""Render a ``ChatExportDocument`` as an A4 PDF (reportlab Platypus).

Layout (a reading document, not a screenshot of the chat):
- first page opens with the tenant logo (raster only, followed by the
  mandatory "Powered by AION" line, see docs/configuration/branding.md), the
  chat title and a meta line (agent, dates, number of questions);
- each question is introduced by a thin rule and a "You" label in the brand
  colour, each answer by the agent name; answers keep their markdown
  structure (headings, lists, tables, code blocks, quotes, links);
- the parts of a chat look different at a glance: the question sits on a
  tinted band with a brand-coloured bar, optional reasoning is italic, light
  grey and set off by a thin grey bar, tool calls are labelled monospace
  boxes, the answer is plain body text;
- charts of the ``charts`` tools are drawn as vector charts (reportlab
  graphics: line or bar) where the answer showed them;
- generated files are flagged inline where the agent produced them, uploads
  under the question that carried them, and a closing "Files" section lists
  them all, grouped (uploaded, documents, images, scripts and code; files
  found only on disk included), with a preview of the images still on disk;
- every page after the first repeats the title in the header; the footer
  carries the export date and "page x of y".

Fonts: DejaVu Sans / Sans Mono when installed (the backend image ships
``fonts-dejavu-core``; ``AION_PDF_FONT_DIR`` overrides the folder), else the
Vera fonts bundled with reportlab plus Courier. Characters missing from the
chosen font (typically emoji) are dropped instead of printing black boxes.

Called by ``GET /chat-ui/conversations/{id}/export.pdf`` (src/api/chat_ui.py).
"""

from __future__ import annotations

import io
import logging
import os
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union
from xml.sax.saxutils import escape, quoteattr

import markdown as md
from reportlab.graphics.charts.barcharts import VerticalBarChart
from reportlab.graphics.charts.legends import Legend
from reportlab.graphics.charts.linecharts import HorizontalLineChart
from reportlab.graphics.shapes import Drawing
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas as rl_canvas
from reportlab.platypus import (
    CondPageBreak,
    Flowable,
    HRFlowable,
    Image,
    KeepTogether,
    ListFlowable,
    ListItem,
    Paragraph,
    Preformatted,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from src.chat_export.document import (
    ChatExportDocument,
    ExportBlock,
    ExportFile,
    ExportTurn,
)

logger = logging.getLogger("aion.chat_export.pdf")

# ---------------------------------------------------------------------------
# Labels (the PDF follows the chat-ui language, sent by the client)
# ---------------------------------------------------------------------------

_LABELS: Dict[str, Dict[str, str]] = {
    "it": {
        "you": "Tu",
        "agent": "Agente",
        "created": "Creata il",
        "exported": "Esportata il",
        "questions": "domande",
        "includes": "Include",
        "reasoning": "Ragionamento",
        "tool_calls": "chiamate agli strumenti",
        "tool": "Strumento",
        "error": "errore",
        "input": "Input",
        "output": "Output",
        "chart": "Grafico",
        "approval": "Richiesta di approvazione",
        "generated_file": "File generato",
        "attachments": "Allegati",
        "files": "File della chat",
        "generated": "Generati dall'agente",
        "uploaded": "Caricati dall'utente",
        "name": "Nome",
        "type": "Tipo",
        "size": "Dimensione",
        "turn": "Messaggio",
        "page": "Pagina {n} di {total}",
        "missing": "non più disponibile",
        "no_files": "Nessun file.",
        "documents": "Documenti",
        "images": "Immagini",
        "scripts": "Script e codice",
        "no_turn": "—",
    },
    "en": {
        "you": "You",
        "agent": "Agent",
        "created": "Created",
        "exported": "Exported",
        "questions": "questions",
        "includes": "Includes",
        "reasoning": "Reasoning",
        "tool_calls": "tool calls",
        "tool": "Tool",
        "error": "error",
        "input": "Input",
        "output": "Output",
        "chart": "Chart",
        "approval": "Approval request",
        "generated_file": "Generated file",
        "attachments": "Attachments",
        "files": "Chat files",
        "generated": "Generated by the agent",
        "uploaded": "Uploaded by the user",
        "name": "Name",
        "type": "Type",
        "size": "Size",
        "turn": "Message",
        "page": "Page {n} of {total}",
        "missing": "no longer available",
        "no_files": "No files.",
        "documents": "Documents",
        "images": "Images",
        "scripts": "Scripts and code",
        "no_turn": "—",
    },
    "de": {
        "you": "Du",
        "agent": "Agent",
        "created": "Erstellt am",
        "exported": "Exportiert am",
        "questions": "Fragen",
        "includes": "Enthält",
        "reasoning": "Überlegungen",
        "tool_calls": "Tool-Aufrufe",
        "tool": "Tool",
        "error": "Fehler",
        "input": "Eingabe",
        "output": "Ausgabe",
        "chart": "Diagramm",
        "approval": "Freigabeanfrage",
        "generated_file": "Erzeugte Datei",
        "attachments": "Anhänge",
        "files": "Dateien des Chats",
        "generated": "Vom Agenten erzeugt",
        "uploaded": "Vom Benutzer hochgeladen",
        "name": "Name",
        "type": "Typ",
        "size": "Größe",
        "turn": "Nachricht",
        "page": "Seite {n} von {total}",
        "missing": "nicht mehr verfügbar",
        "no_files": "Keine Dateien.",
        "documents": "Dokumente",
        "images": "Bilder",
        "scripts": "Skripte und Code",
        "no_turn": "—",
    },
    "es": {
        "you": "Tú",
        "agent": "Agente",
        "created": "Creada el",
        "exported": "Exportada el",
        "questions": "preguntas",
        "includes": "Incluye",
        "reasoning": "Razonamiento",
        "tool_calls": "llamadas a herramientas",
        "tool": "Herramienta",
        "error": "error",
        "input": "Entrada",
        "output": "Salida",
        "chart": "Gráfico",
        "approval": "Solicitud de aprobación",
        "generated_file": "Archivo generado",
        "attachments": "Adjuntos",
        "files": "Archivos del chat",
        "generated": "Generados por el agente",
        "uploaded": "Subidos por el usuario",
        "name": "Nombre",
        "type": "Tipo",
        "size": "Tamaño",
        "turn": "Mensaje",
        "page": "Página {n} de {total}",
        "missing": "ya no disponible",
        "no_files": "Sin archivos.",
        "documents": "Documentos",
        "images": "Imágenes",
        "scripts": "Scripts y código",
        "no_turn": "—",
    },
    "fr": {
        "you": "Vous",
        "agent": "Agent",
        "created": "Créée le",
        "exported": "Exportée le",
        "questions": "questions",
        "includes": "Inclut",
        "reasoning": "Raisonnement",
        "tool_calls": "appels d'outils",
        "tool": "Outil",
        "error": "erreur",
        "input": "Entrée",
        "output": "Sortie",
        "chart": "Graphique",
        "approval": "Demande d'approbation",
        "generated_file": "Fichier généré",
        "attachments": "Pièces jointes",
        "files": "Fichiers du chat",
        "generated": "Générés par l'agent",
        "uploaded": "Téléversés par l'utilisateur",
        "name": "Nom",
        "type": "Type",
        "size": "Taille",
        "turn": "Message",
        "page": "Page {n} sur {total}",
        "missing": "plus disponible",
        "no_files": "Aucun fichier.",
        "documents": "Documents",
        "images": "Images",
        "scripts": "Scripts et code",
        "no_turn": "—",
    },
}


def labels_for(lang: Optional[str]) -> Dict[str, str]:
    """Labels of ``lang`` (``it-IT`` → ``it``); English when unknown."""
    code = (lang or "").split("-")[0].strip().lower()
    return _LABELS.get(code, _LABELS["en"])


# ---------------------------------------------------------------------------
# Palette and page geometry
# ---------------------------------------------------------------------------

INK = colors.HexColor("#18181B")
MUTED = colors.HexColor("#71717A")
FAINT = colors.HexColor("#A1A1AA")
RULE = colors.HexColor("#E4E4E7")
SURFACE = colors.HexColor("#F4F4F5")
CODE_SURFACE = colors.HexColor("#F6F6F7")
ERROR = colors.HexColor("#B91C1C")
# Reasoning: lighter than MUTED so it reads as a side note, still legible.
REASONING_INK = colors.HexColor("#8A8A93")
# Chart series after the brand accent (first series): distinct, print-safe.
CHART_COLORS = ("#2563EB", "#16A34A", "#D97706", "#7C3AED", "#0891B2", "#DB2777")
# AION default primary, used when the tenant set no brand colour.
DEFAULT_ACCENT = "#E11D48"

PAGE_W, PAGE_H = A4
MARGIN_X = 20 * mm
MARGIN_TOP = 22 * mm
MARGIN_BOTTOM = 20 * mm
# Usable width: the platypus Frame keeps 6pt of padding on each side.
CONTENT_W = PAGE_W - 2 * MARGIN_X - 12

# Generated images get a preview in the closing section when small enough.
_PREVIEW_MIMES = ("image/png", "image/jpeg", "image/jpg", "image/gif")
_PREVIEW_EXTS = (".png", ".jpg", ".jpeg", ".gif")
_PREVIEW_MAX_BYTES = 8 * 1024 * 1024
_PREVIEW_MAX_W = 110 * mm
_PREVIEW_MAX_H = 80 * mm


@dataclass(frozen=True)
class PdfBranding:
    """Tenant brand applied to the PDF (from ``get_email_branding``).

    ``logo_bytes`` is a PNG/JPEG logo or None; ``custom_logo`` is true when the
    tenant uploaded any logo (then "Powered by AION" is always printed, also if
    the logo itself is an SVG the PDF cannot embed); ``accent`` is a hex colour.
    """

    logo_bytes: Optional[bytes] = None
    custom_logo: bool = False
    accent: Optional[str] = None


# ---------------------------------------------------------------------------
# Fonts
# ---------------------------------------------------------------------------


@dataclass
class _Fonts:
    sans: str
    sans_bold: str
    sans_italic: str
    mono: str
    mono_bold: str
    # Keep only the characters each font can draw.
    clean_sans: Callable[[str], str]
    clean_mono: Callable[[str], str]


_FONTS: Optional[_Fonts] = None


def _font_dirs() -> List[Path]:
    dirs = []
    if os.getenv("AION_PDF_FONT_DIR"):
        dirs.append(Path(os.environ["AION_PDF_FONT_DIR"]))
    dirs += [
        Path("/usr/share/fonts/truetype/dejavu"),
        Path("/usr/share/fonts/dejavu"),
        Path("/usr/share/fonts/TTF"),
        Path("/Library/Fonts"),
        Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts",
    ]
    return dirs


def _find_font(filename: str) -> Optional[Path]:
    for d in _font_dirs():
        p = d / filename
        if p.is_file():
            return p
    return None


# ASCII stand-ins for common symbols when the font lacks them (Vera fallback).
_SYMBOL_FALLBACK = {
    "→": "->",
    "←": "<-",
    "↔": "<->",
    "⇒": "=>",
    "⇐": "<=",
    "↑": "^",
    "↓": "v",
    "✓": "v",
    "✔": "v",
    "✗": "x",
    "✘": "x",
    "≤": "<=",
    "≥": ">=",
    "≠": "!=",
    "≈": "~",
    "…": "...",
    "•": "-",
    "–": "-",
    "—": "-",
    "“": '"',
    "”": '"',
    "‘": "'",
    "’": "'",
    "€": "EUR",
    "×": "x",
    "−": "-",
}


def _cleaner(covered: Callable[[int], bool]) -> Callable[[str], str]:
    """Drop characters the font lacks: symbols/emoji vanish, letters become '?'."""

    def clean(text: str) -> str:
        out = []
        for ch in text:
            cp = ord(ch)
            if ch in "\n\t" or covered(cp):
                out.append(ch)
                continue
            if ch in _SYMBOL_FALLBACK:
                out.append(_SYMBOL_FALLBACK[ch])
                continue
            cat = unicodedata.category(ch)
            # Emoji, pictographs, variation selectors, joiners: no stand-in.
            if cat in ("So", "Sk", "Cs", "Mn", "Cf", "Co"):
                continue
            out.append("?")
        return "".join(out)

    return clean


def _ttf_covered(font: TTFont) -> Callable[[int], bool]:
    cmap = set(getattr(font.face, "charToGlyph", {}).keys())
    return lambda cp: cp in cmap


def _register_ttf(name: str, path: Path) -> TTFont:
    if name not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(name, str(path)))
    return pdfmetrics.getFont(name)  # type: ignore[return-value]


def _fonts() -> _Fonts:
    """Register the export fonts once per process and return their names."""
    global _FONTS
    if _FONTS is not None:
        return _FONTS

    from reportlab.lib.fonts import addMapping

    dejavu = {
        k: _find_font(f)
        for k, f in {
            "r": "DejaVuSans.ttf",
            "b": "DejaVuSans-Bold.ttf",
            "i": "DejaVuSans-Oblique.ttf",
            "bi": "DejaVuSans-BoldOblique.ttf",
            "m": "DejaVuSansMono.ttf",
            "mb": "DejaVuSansMono-Bold.ttf",
        }.items()
    }

    if all(dejavu[k] for k in ("r", "b", "i", "bi")):
        sans = {
            k: _register_ttf(f"AionExport-{k}", dejavu[k])
            for k in ("r", "b", "i", "bi")
        }  # type: ignore[arg-type]
        family = "AionExport"
    else:
        # Vera ships with reportlab: always available, Latin coverage.
        import reportlab

        vera_dir = Path(reportlab.__file__).parent / "fonts"
        sans = {
            k: _register_ttf(f"AionExportVera-{k}", vera_dir / f)
            for k, f in {
                "r": "Vera.ttf",
                "b": "VeraBd.ttf",
                "i": "VeraIt.ttf",
                "bi": "VeraBI.ttf",
            }.items()
        }
        family = "AionExportVera"

    names = {k: f"{family}-{k}" for k in ("r", "b", "i", "bi")}
    addMapping(family, 0, 0, names["r"])
    addMapping(family, 1, 0, names["b"])
    addMapping(family, 0, 1, names["i"])
    addMapping(family, 1, 1, names["bi"])
    for k, n in names.items():
        # <b>/<i> inside a paragraph look up the family of the current face.
        addMapping(n, 0, 0, names["r"])
        addMapping(n, 1, 0, names["b"])
        addMapping(n, 0, 1, names["i"])
        addMapping(n, 1, 1, names["bi"])

    if dejavu["m"] and dejavu["mb"]:
        mono_r = _register_ttf("AionExportMono-r", dejavu["m"])  # type: ignore[arg-type]
        _register_ttf("AionExportMono-b", dejavu["mb"])  # type: ignore[arg-type]
        mono, mono_bold = "AionExportMono-r", "AionExportMono-b"
        addMapping(mono, 0, 0, mono)
        addMapping(mono, 1, 0, mono_bold)
        addMapping(mono, 0, 1, mono)
        addMapping(mono, 1, 1, mono_bold)
        clean_mono = _cleaner(_ttf_covered(mono_r))
    else:
        mono, mono_bold = "Courier", "Courier-Bold"

        def _cp1252(cp: int) -> bool:
            try:
                chr(cp).encode("cp1252")
                return True
            except UnicodeEncodeError:
                return False

        clean_mono = _cleaner(_cp1252)

    _FONTS = _Fonts(
        sans=names["r"],
        sans_bold=names["b"],
        sans_italic=names["i"],
        mono=mono,
        mono_bold=mono_bold,
        clean_sans=_cleaner(_ttf_covered(sans["r"])),
        clean_mono=clean_mono,
    )
    return _FONTS


# ---------------------------------------------------------------------------
# Styles
# ---------------------------------------------------------------------------


class _Styles:
    """Paragraph styles of the export, built around the brand accent."""

    def __init__(self, fonts: _Fonts, accent: colors.Color):
        self.f = fonts
        self.accent = accent
        base = dict(fontName=fonts.sans, textColor=INK, alignment=TA_LEFT)
        self.body = ParagraphStyle(
            "body", fontSize=9.5, leading=14, spaceAfter=5, **base
        )
        self.title = ParagraphStyle(
            "title",
            fontName=fonts.sans_bold,
            fontSize=19,
            leading=24,
            textColor=INK,
            spaceAfter=4,
        )
        self.meta = ParagraphStyle(
            "meta", fontName=fonts.sans, fontSize=8.5, leading=12, textColor=MUTED
        )
        self.powered = ParagraphStyle(
            "powered", fontName=fonts.sans, fontSize=7, leading=9, textColor=FAINT
        )
        self.role_user = ParagraphStyle(
            "role_user",
            fontName=fonts.sans_bold,
            fontSize=8.5,
            leading=11,
            textColor=accent,
            spaceAfter=3,
        )
        self.role_agent = ParagraphStyle(
            "role_agent",
            fontName=fonts.sans_bold,
            fontSize=8.5,
            leading=11,
            textColor=INK,
            spaceAfter=3,
        )
        # Question: indented past the accent bar, on a light brand tint.
        self.question = ParagraphStyle(
            "question",
            parent=self.body,
            fontName=fonts.sans,
            fontSize=10.5,
            leading=15,
            leftIndent=10,
            backColor=_tint(accent, 0.06),
            borderPadding=(3, 6, 3, 0),
        )
        self.headings = {
            1: ParagraphStyle(
                "h1",
                fontName=fonts.sans_bold,
                fontSize=14,
                leading=18,
                spaceBefore=8,
                spaceAfter=4,
                textColor=INK,
            ),
            2: ParagraphStyle(
                "h2",
                fontName=fonts.sans_bold,
                fontSize=12.5,
                leading=16,
                spaceBefore=7,
                spaceAfter=3,
                textColor=INK,
            ),
            3: ParagraphStyle(
                "h3",
                fontName=fonts.sans_bold,
                fontSize=11,
                leading=14.5,
                spaceBefore=6,
                spaceAfter=3,
                textColor=INK,
            ),
        }
        self.h_small = ParagraphStyle(
            "h4",
            fontName=fonts.sans_bold,
            fontSize=10,
            leading=13.5,
            spaceBefore=5,
            spaceAfter=2,
            textColor=INK,
        )
        self.quote = ParagraphStyle(
            "quote", parent=self.body, textColor=MUTED, leftIndent=10, borderPadding=0
        )
        self.code = ParagraphStyle(
            "code",
            fontName=fonts.mono,
            fontSize=7.6,
            leading=10.2,
            textColor=INK,
            backColor=CODE_SURFACE,
            borderPadding=(5, 6, 5, 6),
            leftIndent=6,
            rightIndent=6,
            spaceBefore=6,
            spaceAfter=8,
        )
        self.cell = ParagraphStyle(
            "cell", fontName=fonts.sans, fontSize=8, leading=10.5, textColor=INK
        )
        self.cell_head = ParagraphStyle(
            "cell_head", parent=self.cell, fontName=fonts.sans_bold
        )
        self.cell_muted = ParagraphStyle(
            "cell_muted", parent=self.cell, textColor=MUTED, fontSize=7, leading=9
        )
        self.aside_label = ParagraphStyle(
            "aside_label",
            fontName=fonts.sans_bold,
            fontSize=7.5,
            leading=10,
            textColor=MUTED,
            spaceBefore=4,
            spaceAfter=2,
        )
        # Reasoning: italic, light grey, indented past a thin grey bar.
        self.reasoning = ParagraphStyle(
            "reasoning",
            fontName=fonts.sans_italic,
            fontSize=8.5,
            leading=12.5,
            textColor=REASONING_INK,
            leftIndent=10,
            spaceAfter=4,
        )
        self.note = ParagraphStyle(
            "note",
            fontName=fonts.sans_italic,
            fontSize=8.5,
            leading=12,
            textColor=MUTED,
            spaceAfter=4,
        )
        self.tool_code = ParagraphStyle(
            "tool_code",
            parent=self.code,
            fontSize=7,
            leading=9.4,
            textColor=colors.HexColor("#3F3F46"),
            spaceBefore=2,
            spaceAfter=5,
        )
        self.chip = ParagraphStyle(
            "chip",
            fontName=fonts.sans,
            fontSize=8,
            leading=11,
            textColor=INK,
            backColor=SURFACE,
            borderPadding=(3, 6, 3, 6),
            borderRadius=4,
            leftIndent=6,
            rightIndent=6,
            spaceBefore=4,
            spaceAfter=6,
        )
        self.attachments = ParagraphStyle(
            "attachments",
            fontName=fonts.sans,
            fontSize=8,
            leading=11.5,
            textColor=MUTED,
            spaceBefore=2,
        )
        self.section = ParagraphStyle(
            "section",
            fontName=fonts.sans_bold,
            fontSize=14,
            leading=18,
            textColor=INK,
            spaceAfter=6,
        )
        self.subsection = ParagraphStyle(
            "subsection",
            fontName=fonts.sans_bold,
            fontSize=10.5,
            leading=14,
            textColor=INK,
            spaceBefore=8,
            spaceAfter=5,
        )
        self.caption = ParagraphStyle(
            "caption",
            fontName=fonts.sans,
            fontSize=7.5,
            leading=10,
            textColor=MUTED,
            spaceAfter=8,
        )
        self.chart_caption = ParagraphStyle(
            "chart_caption", parent=self.caption, spaceBefore=1, spaceAfter=6
        )

    def text(self, value: str) -> str:
        """Escape plain text for a Paragraph, dropping glyphs the font lacks."""
        return escape(self.f.clean_sans(value))


# ---------------------------------------------------------------------------
# Markdown → flowables
# ---------------------------------------------------------------------------

_MD_EXTENSIONS = ["fenced_code", "tables", "sane_lists"]
_VOID = {"br", "hr", "img", "input", "meta", "link", "col", "source", "wbr"}
_SKIP = {"script", "style", "head", "title"}
_BLOCK = {
    "p",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "ul",
    "ol",
    "pre",
    "blockquote",
    "table",
    "hr",
    "div",
    "section",
    "article",
    "details",
    "figure",
    "dl",
}


class _Node:
    __slots__ = ("tag", "attrs", "children")

    def __init__(self, tag: str, attrs: Optional[Dict[str, str]] = None):
        self.tag = tag
        self.attrs = attrs or {}
        self.children: List[Union["_Node", str]] = []

    def text(self) -> str:
        return "".join(c if isinstance(c, str) else c.text() for c in self.children)


class _TreeBuilder(HTMLParser):
    """Tolerant HTML → ``_Node`` tree (markdown output may embed raw HTML)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _Node("root")
        self.stack = [self.root]
        self.skip_depth = 0

    def handle_starttag(self, tag, attrs):
        if self.skip_depth or tag in _SKIP:
            if tag in _SKIP:
                self.skip_depth += 1
            return
        node = _Node(tag, {k: v or "" for k, v in attrs})
        self.stack[-1].children.append(node)
        if tag not in _VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        if not self.skip_depth and tag not in _SKIP:
            self.stack[-1].children.append(_Node(tag, {k: v or "" for k, v in attrs}))

    def handle_endtag(self, tag):
        if tag in _SKIP:
            self.skip_depth = max(0, self.skip_depth - 1)
            return
        if self.skip_depth:
            return
        # Close up to the matching open tag; ignore stray end tags.
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return

    def handle_data(self, data):
        if not self.skip_depth:
            self.stack[-1].children.append(data)


def _parse_html(html: str) -> _Node:
    b = _TreeBuilder()
    b.feed(html)
    b.close()
    return b.root


class _MarkdownRenderer:
    """Turns answer markdown into Platypus flowables with the export styles."""

    def __init__(self, st: _Styles):
        self.st = st

    # -- inline -------------------------------------------------------------

    def inline(self, nodes: Sequence[Union[_Node, str]]) -> str:
        """Paragraph markup for inline content (reportlab mini-HTML)."""
        out: List[str] = []
        for n in nodes:
            if isinstance(n, str):
                out.append(self.st.text(re.sub(r"\s+", " ", n)))
                continue
            tag = n.tag
            inner = self.inline(n.children)
            if tag in ("strong", "b"):
                out.append(f"<b>{inner}</b>")
            elif tag in ("em", "i"):
                out.append(f"<i>{inner}</i>")
            elif tag in ("del", "s", "strike"):
                out.append(f"<strike>{inner}</strike>")
            elif tag == "u":
                out.append(f"<u>{inner}</u>")
            elif tag == "code":
                code = escape(self.st.f.clean_mono(n.text()))
                out.append(
                    f'<font face="{self.st.f.mono}" size="8" color="#3F3F46" backColor="#EFEFF1">{code}</font>'
                )
            elif tag == "a":
                href = (n.attrs.get("href") or "").strip()
                if href.startswith(("http://", "https://", "mailto:")):
                    out.append(
                        f'<a href={quoteattr(href)} color="{self.st.accent.hexval().replace("0x", "#")}">{inner}</a>'
                    )
                else:
                    out.append(inner)
            elif tag == "br":
                out.append("<br/>")
            elif tag == "img":
                alt = n.attrs.get("alt") or ""
                if alt:
                    out.append(f"<i>[{self.st.text(alt)}]</i>")
            elif tag in ("sup", "sub"):
                out.append(f"<{tag}>{inner}</{tag}>")
            else:
                out.append(inner)
        return "".join(out)

    # -- blocks -------------------------------------------------------------

    def blocks(
        self, children: Sequence[Union[_Node, str]], style: ParagraphStyle
    ) -> List[Flowable]:
        """Flowables for mixed content: inline runs become paragraphs."""
        flow: List[Flowable] = []
        run: List[Union[_Node, str]] = []

        def flush() -> None:
            markup = self.inline(run).strip()
            run.clear()
            if markup:
                flow.append(Paragraph(markup, style))

        for c in children:
            if isinstance(c, _Node) and (c.tag in _BLOCK or c.tag in ("li", "tr")):
                flush()
                flow.extend(self.block(c, style))
            else:
                run.append(c)
        flush()
        return flow

    def block(self, n: _Node, style: ParagraphStyle) -> List[Flowable]:
        tag = n.tag
        if tag == "p":
            markup = self.inline(n.children).strip()
            return [Paragraph(markup, style)] if markup else []
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            level = int(tag[1])
            hs = self.st.headings.get(level, self.st.h_small)
            markup = self.inline(n.children).strip()
            return [Paragraph(markup, hs)] if markup else []
        if tag in ("ul", "ol"):
            return [self.list(n, style)]
        if tag == "pre":
            return [self.code_block(n.text())]
        if tag == "blockquote":
            return self.blocks(n.children, self.st.quote)
        if tag == "table":
            t = self.table(n)
            return [t] if t is not None else []
        if tag == "hr":
            return [
                HRFlowable(
                    width="100%", thickness=0.5, color=RULE, spaceBefore=6, spaceAfter=6
                )
            ]
        return self.blocks(n.children, style)

    def code_block(self, code: str) -> Flowable:
        text = self.st.f.clean_mono(code.rstrip("\n")) or " "
        # Wrap long lines: ~ chars that fit the box at the code font size.
        max_chars = int((CONTENT_W - 24) / (self.st.code.fontSize * 0.6))
        return Preformatted(
            text, self.st.code, maxLineLength=max_chars, newLineChars=""
        )

    def list(self, n: _Node, style: ParagraphStyle) -> Flowable:
        ordered = n.tag == "ol"
        items: List[ListItem] = []
        for li in n.children:
            if not isinstance(li, _Node) or li.tag != "li":
                continue
            content = self.blocks(li.children, style) or [Paragraph("", style)]
            items.append(ListItem(content))
        kwargs = dict(
            bulletType="1" if ordered else "bullet",
            leftIndent=14,
            bulletFontName=self.st.f.sans,
            bulletFontSize=8.5 if ordered else 7,
            bulletColor=MUTED,
            spaceBefore=1,
            spaceAfter=4,
        )
        if ordered:
            kwargs["bulletFormat"] = "%s."
            try:
                kwargs["start"] = int(n.attrs.get("start") or 1)
            except ValueError:
                pass
        else:
            kwargs["start"] = "•"
        return ListFlowable(items, **kwargs)

    def table(self, n: _Node) -> Optional[Flowable]:
        rows: List[List[Paragraph]] = []
        header_rows = 0

        def walk(node: _Node) -> None:
            nonlocal header_rows
            for c in node.children:
                if not isinstance(c, _Node):
                    continue
                if c.tag in ("thead", "tbody", "tfoot"):
                    walk(c)
                elif c.tag == "tr":
                    cells = [
                        x
                        for x in c.children
                        if isinstance(x, _Node) and x.tag in ("th", "td")
                    ]
                    is_head = bool(cells) and all(x.tag == "th" for x in cells)
                    st = self.st.cell_head if is_head else self.st.cell
                    rows.append(
                        [Paragraph(self.inline(x.children).strip(), st) for x in cells]
                    )
                    if is_head and len(rows) == header_rows + 1:
                        header_rows += 1

        walk(n)
        if not rows:
            return None
        cols = max(len(r) for r in rows)
        for r in rows:
            r.extend(Paragraph("", self.st.cell) for _ in range(cols - len(r)))
        t = Table(
            rows,
            colWidths=[CONTENT_W / cols] * cols,
            repeatRows=header_rows,
            hAlign="LEFT",
        )
        style = [
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LINEBELOW", (0, 0), (-1, -1), 0.4, RULE),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ("LEFTPADDING", (0, 0), (-1, -1), 5),
            ("RIGHTPADDING", (0, 0), (-1, -1), 5),
        ]
        if header_rows:
            style += [
                ("BACKGROUND", (0, 0), (-1, header_rows - 1), SURFACE),
                ("LINEBELOW", (0, header_rows - 1), (-1, header_rows - 1), 0.8, FAINT),
            ]
        t.setStyle(TableStyle(style))
        t.spaceBefore, t.spaceAfter = 4, 8
        return t

    def render(self, text: str, style: ParagraphStyle) -> List[Flowable]:
        html = md.markdown(
            _normalize_markdown(text or ""),
            extensions=_MD_EXTENSIONS,
            output_format="html",
        )
        return self.blocks(_parse_html(html).children, style)


_LIST_ITEM_RE = re.compile(r"^(\s*)([-*+]|\d+[.)])\s+")
_FENCE_RE = re.compile(r"^\s*(```|~~~)")


def _normalize_markdown(text: str) -> str:
    """Adapt chat markdown (CommonMark/GFM, as chat-ui renders it) to
    Python-Markdown, which is stricter:

    - a list or table right after a paragraph line needs a blank line first;
    - nested list items need 4 spaces of indent, while models often use 2-3:
      each deeper indent seen in a list is mapped to the next 4-space level.
    Fenced code is left untouched.
    """
    out: List[str] = []
    in_fence = False
    levels: List[int] = []  # source indents of the open list levels
    prev = ""
    for line in text.replace("\r\n", "\n").split("\n"):
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            if in_fence and prev.strip() and not _LIST_ITEM_RE.match(prev):
                out.append("")
            out.append(line)
            prev = line
            continue
        if in_fence:
            out.append(line)
            prev = line
            continue
        m = _LIST_ITEM_RE.match(line)
        is_table = line.lstrip().startswith("|")
        if (
            (m or is_table)
            and prev.strip()
            and not _LIST_ITEM_RE.match(prev)
            and not prev.lstrip().startswith("|")
        ):
            # Only a top-level item / table starts a new block; an indented
            # line under a paragraph is a continuation, leave it.
            if not m or not m.group(1):
                out.append("")
                levels = []
        if m:
            indent = len(m.group(1).expandtabs(4))
            while levels and indent < levels[-1]:
                levels.pop()
            if not levels or indent > levels[-1]:
                levels.append(indent)
            depth = len(levels) - 1
            line = " " * (4 * depth) + line.lstrip()
        elif not line.strip():
            pass
        elif not line.startswith((" ", "\t")):
            levels = []
        out.append(line)
        prev = line
    return "\n".join(out)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_KIND_BY_EXT = {
    "pdf": "PDF",
    "doc": "Word",
    "docx": "Word",
    "odt": "Writer",
    "rtf": "RTF",
    "xls": "Excel",
    "xlsx": "Excel",
    "xlsm": "Excel",
    "ods": "Calc",
    "csv": "CSV",
    "ppt": "PowerPoint",
    "pptx": "PowerPoint",
    "odp": "Impress",
    "png": "PNG",
    "jpg": "JPEG",
    "jpeg": "JPEG",
    "gif": "GIF",
    "webp": "WebP",
    "svg": "SVG",
    "md": "Markdown",
    "txt": "Text",
    "json": "JSON",
    "html": "HTML",
    "htm": "HTML",
    "xml": "XML",
    "yaml": "YAML",
    "yml": "YAML",
    "py": "Python",
    "js": "JavaScript",
    "ts": "TypeScript",
    "tsx": "TSX",
    "sql": "SQL",
    "zip": "ZIP",
    "mp3": "MP3",
    "wav": "WAV",
    "mp4": "MP4",
    "eml": "Email",
    "msg": "Email",
}


def file_kind(f: ExportFile) -> str:
    """Short readable type of a file ("Excel", "PDF", …)."""
    ext = Path(f.name or f.path).suffix.lower().lstrip(".")
    if ext in _KIND_BY_EXT:
        return _KIND_BY_EXT[ext]
    if f.mime and "/" in f.mime and f.mime != "application/octet-stream":
        return f.mime.split("/", 1)[1].split(";")[0].upper()[:16]
    return ext.upper() or "—"


# Extensions grouped as "scripts and code" in the closing file list.
_CODE_EXTS = frozenset(
    {
        "py",
        "js",
        "mjs",
        "cjs",
        "ts",
        "tsx",
        "jsx",
        "sh",
        "bash",
        "ps1",
        "sql",
        "r",
        "rb",
        "go",
        "java",
        "c",
        "cpp",
        "h",
        "cs",
        "php",
        "ipynb",
        "yaml",
        "yml",
        "toml",
        "ini",
        "css",
        "scss",
        "html",
        "htm",
    }
)
_IMAGE_EXTS = frozenset(
    {"png", "jpg", "jpeg", "gif", "webp", "svg", "bmp", "tif", "tiff"}
)


def file_category(f: ExportFile) -> str:
    """Group of a generated file in the closing list: ``images``,
    ``scripts`` (code, notebooks, markup) or ``documents`` (the rest)."""
    ext = Path(f.name or f.path).suffix.lower().lstrip(".")
    if ext in _IMAGE_EXTS or (f.mime or "").lower().startswith("image/"):
        return "images"
    if ext in _CODE_EXTS:
        return "scripts"
    return "documents"


def format_size(size: Optional[int]) -> str:
    if size is None:
        return "—"
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{int(value)} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} B"


def format_datetime(dt: Optional[datetime], lang: str, tz) -> str:
    """Date and time in the reader's zone (``tz``: tzinfo, None = UTC)."""
    if dt is None:
        return "—"
    if dt.tzinfo is None:
        # The DB stores UTC timestamps without zone.
        dt = dt.replace(tzinfo=timezone.utc)
    local = dt.astimezone(tz or timezone.utc)
    if (lang or "").startswith("en"):
        return local.strftime("%d %b %Y, %H:%M")
    return local.strftime("%d/%m/%Y %H:%M")


def _tint(color: colors.Color, amount: float) -> colors.Color:
    """``color`` mixed with white (``amount`` = share of the colour)."""
    r, g, b = color.red, color.green, color.blue
    return colors.Color(
        1 - (1 - r) * amount, 1 - (1 - g) * amount, 1 - (1 - b) * amount
    )


class _BarParagraph(Paragraph):
    """Paragraph with a vertical bar in its left indent.

    Marks a whole part of a turn (question, reasoning) without a box: a box
    cannot split across pages, a paragraph can, and ``Paragraph.split``
    rebuilds pieces with ``self.__class__`` so every piece keeps the bar.
    """

    bar_color: colors.Color = RULE
    bar_width: float = 1.0

    def draw(self):
        canv = self.canv
        canv.saveState()
        canv.setStrokeColor(self.bar_color)
        canv.setLineWidth(self.bar_width)
        x = self.bar_width / 2
        canv.line(x, -2, x, self.height + 1)
        canv.restoreState()
        super().draw()


def _with_bar(
    flow: List[Flowable], color: colors.Color, width: float
) -> List[Flowable]:
    """Give the plain paragraphs of ``flow`` a left bar (lists, tables and
    code blocks keep their own look)."""
    cls = type("_Bar", (_BarParagraph,), {"bar_color": color, "bar_width": width})
    out: List[Flowable] = []
    for f in flow:
        if type(f) is Paragraph:
            out.append(cls(f.text, f.style))
        else:
            out.append(f)
    return out


# Charts: a long time series is thinned to this many points (paper resolution).
_CHART_MAX_POINTS = 160
_CHART_LABELS = 6


def _num(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def _x_label(value: Any, span_seconds: float, tz=None) -> str:
    """Readable x tick: epoch seconds / ms become a date or a time in the
    reader's zone (``tz``, UTC when None)."""
    n = _num(value)
    if n is not None and n > 1e9:
        ts = n / 1000 if n > 1e12 else n
        try:
            dt = datetime.fromtimestamp(ts, tz=tz or timezone.utc)
        except (OverflowError, OSError, ValueError):
            return str(value)[:12]
        return dt.strftime("%H:%M" if span_seconds <= 86400 else "%d/%m %H:%M")
    text = str(value)
    # ISO timestamps: drop the date part when everything is on one day.
    return text[:16].replace("T", " ") if len(text) > 16 else text


def _compact(v: float) -> str:
    """Axis value without long tails (12.5k, 3.2M)."""
    a = abs(v)
    for limit, suffix in ((1e9, "G"), (1e6, "M"), (1e3, "k")):
        if a >= limit:
            return f"{v / limit:.1f}".rstrip("0").rstrip(".") + suffix
    return f"{v:.2f}".rstrip("0").rstrip(".") if a < 10 else f"{v:.0f}"


def chart_series(
    chart: Dict[str, Any],
) -> Tuple[List[Any], List[Tuple[str, List[float]]]]:
    """x values and numeric series of a chart payload (thinned).

    Series come from ``series_keys`` or, when absent, from every numeric
    column of the first row except ``x_key``. Missing values repeat the
    previous point (the line chart has no gaps). Empty lists: nothing to draw.
    """
    rows = [r for r in (chart.get("data") or []) if isinstance(r, dict)]
    if not rows:
        return [], []
    x_key = str(chart.get("x_key") or "index")
    keys = [str(k) for k in (chart.get("series_keys") or [])]
    if not keys:
        keys = [k for k, v in rows[0].items() if k != x_key and _num(v) is not None]
    step = max(1, -(-len(rows) // _CHART_MAX_POINTS))
    rows = rows[::step]
    xs = [r.get(x_key, i) for i, r in enumerate(rows)]
    series: List[Tuple[str, List[float]]] = []
    for k in keys[:8]:
        values: List[float] = []
        last = 0.0
        for r in rows:
            v = _num(r.get(k))
            last = v if v is not None else last
            values.append(last)
        if any(_num(r.get(k)) is not None for r in rows):
            series.append((k, values))
    return xs, series


def _chart_drawing(
    chart: Dict[str, Any], accent: colors.Color, fonts: "_Fonts", tz=None
) -> Optional[Drawing]:
    """Vector drawing of a chart payload (line/area as lines, bar as bars),
    ``None`` when the payload has no numeric series."""
    xs, series = chart_series(chart)
    if not series:
        return None
    n = len(xs)
    nums = [_num(x) for x in xs]
    span = (
        (max(nums) - min(nums)) if all(v is not None for v in nums) and n > 1 else 0.0
    )
    if span > 1e12:
        span /= 1000  # epoch milliseconds
    every = max(1, -(-n // _CHART_LABELS))
    names = [_x_label(x, span, tz) if i % every == 0 else "" for i, x in enumerate(xs)]

    legend = len(series) > 1 and not chart.get("legend_off")
    # The legend sits under the x labels, with room for one row of keys.
    legend_h = 9 * mm if legend else 0
    width, height = CONTENT_W, 62 * mm + legend_h
    d = Drawing(width, height)
    kind = str(chart.get("chart_kind") or "line")
    plot = VerticalBarChart() if kind == "bar" else HorizontalLineChart()
    plot.x, plot.y = 34, 18 + legend_h
    plot.width, plot.height = width - 44, 62 * mm - 30
    plot.data = [vals for _, vals in series]
    palette = [accent] + [colors.HexColor(c) for c in CHART_COLORS]

    cat, val = plot.categoryAxis, plot.valueAxis
    cat.categoryNames = names
    for axis in (cat, val):
        axis.labels.fontName = fonts.sans
        axis.labels.fontSize = 6.5
        axis.labels.fillColor = MUTED
        axis.strokeColor = RULE
    cat.tickDown = 0
    val.labelTextFormat = _compact
    val.visibleGrid = True
    val.gridStrokeColor = colors.HexColor("#EDEDF0")
    val.gridStrokeWidth = 0.4
    lows = min(min(v) for _, v in series)
    if lows >= 0:
        val.valueMin = 0
    if kind == "bar":
        cat.style = "stacked" if chart.get("stacked") else "parallel"
        plot.barSpacing = 0.5
        plot.groupSpacing = 2 if n > 40 else 5
        for i in range(len(series)):
            plot.bars[i].fillColor = palette[i % len(palette)]
            plot.bars[i].strokeColor = None
    else:
        cat.labels.boxAnchor = "n"
        plot.joinedLines = 1
        for i in range(len(series)):
            plot.lines[i].strokeColor = palette[i % len(palette)]
            plot.lines[i].strokeWidth = 1.2
    d.add(plot)

    if legend:
        lg = Legend()
        lg.x, lg.y = 34, 2
        lg.alignment = "right"
        lg.fontName, lg.fontSize = fonts.sans, 6.5
        lg.columnMaximum = 1
        lg.deltax, lg.dx, lg.dy = 70, 6, 6
        lg.boxAnchor = "sw"
        lg.colorNamePairs = [
            (palette[i % len(palette)], fonts.clean_sans(name)[:28])
            for i, (name, _) in enumerate(series)
        ]
        d.add(lg)
    return d


def _accent_color(value: Optional[str]) -> colors.Color:
    try:
        return colors.HexColor(value or DEFAULT_ACCENT)
    except (ValueError, TypeError):
        return colors.HexColor(DEFAULT_ACCENT)


# ---------------------------------------------------------------------------
# Page decoration (header, footer, "page x of y")
# ---------------------------------------------------------------------------


def _numbered_canvas_class(
    title: str, footer_left: str, page_label: str, fonts: _Fonts
):
    """Canvas that knows the total page count when drawing the footer.

    Pages are buffered and decorated in ``save`` (classic reportlab recipe),
    so "page x of y" is exact without a second layout pass.
    """

    class _NumberedCanvas(rl_canvas.Canvas):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._saved_pages: List[dict] = []

        def showPage(self):  # noqa: N802 (reportlab API)
            self._saved_pages.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            total = len(self._saved_pages)
            for state in self._saved_pages:
                self.__dict__.update(state)
                self._decorate(total)
                super().showPage()
            super().save()

        def _decorate(self, total: int) -> None:
            n = self._pageNumber
            self.saveState()
            self.setStrokeColor(RULE)
            self.setLineWidth(0.5)
            # Header (from page 2): the chat title, so loose pages stay identifiable.
            if n > 1:
                self.setFont(fonts.sans, 7.5)
                self.setFillColor(FAINT)
                head = title if len(title) <= 90 else title[:89] + "…"
                self.drawString(MARGIN_X, PAGE_H - 12 * mm, head)
                self.line(
                    MARGIN_X, PAGE_H - 13.5 * mm, PAGE_W - MARGIN_X, PAGE_H - 13.5 * mm
                )
            # Footer: export date left, page counter right.
            self.line(MARGIN_X, 13 * mm, PAGE_W - MARGIN_X, 13 * mm)
            self.setFont(fonts.sans, 7.5)
            self.setFillColor(FAINT)
            self.drawString(MARGIN_X, 9 * mm, footer_left)
            self.drawRightString(
                PAGE_W - MARGIN_X, 9 * mm, page_label.format(n=n, total=total)
            )
            self.restoreState()

    return _NumberedCanvas


# ---------------------------------------------------------------------------
# Document assembly
# ---------------------------------------------------------------------------


class _Builder:
    def __init__(self, doc: ChatExportDocument, branding: PdfBranding, lang: str, tz):
        self.doc = doc
        self.branding = branding
        self.lang = lang
        self.tz = tz
        self.L = labels_for(lang)
        self.fonts = _fonts()
        self.st = _Styles(self.fonts, _accent_color(branding.accent))
        self.mdr = _MarkdownRenderer(self.st)

    # -- first page ---------------------------------------------------------

    def cover(self) -> List[Flowable]:
        st, L, doc = self.st, self.L, self.doc
        flow: List[Flowable] = []
        logo = self._logo()
        if logo is not None:
            flow.append(logo)
        if self.branding.custom_logo:
            # Product rule: with a custom logo "Powered by AION" is always shown.
            flow.append(Spacer(1, 1.5 * mm))
            flow.append(Paragraph("Powered by AION", st.powered))
        if logo is not None or self.branding.custom_logo:
            flow.append(Spacer(1, 6 * mm))

        flow.append(Paragraph(st.text(doc.title), st.title))
        meta = [
            f"{L['agent']}: <b>{st.text(doc.agent_name)}</b>",
            f"{L['created']} {format_datetime(doc.created_at, self.lang, self.tz)}",
            f"{L['exported']} {format_datetime(doc.exported_at, self.lang, self.tz)}",
            f"{doc.question_count} {L['questions']}",
        ]
        flow.append(Paragraph("  ·  ".join(meta), st.meta))
        extras = []
        if doc.options.include_reasoning:
            extras.append(L["reasoning"].lower())
        if doc.options.include_tools:
            extras.append(L["tool_calls"])
        if extras:
            flow.append(Paragraph(f"{L['includes']}: {', '.join(extras)}", st.meta))
        flow.append(Spacer(1, 4 * mm))
        flow.append(
            HRFlowable(width="100%", thickness=1.2, color=st.accent, spaceAfter=2)
        )
        return flow

    def _logo(self) -> Optional[Flowable]:
        if not self.branding.logo_bytes:
            return None
        try:
            reader = ImageReader(io.BytesIO(self.branding.logo_bytes))
            w, h = reader.getSize()
            if not w or not h:
                return None
            height = 11 * mm
            width = min(w * height / h, 60 * mm)
            height = width * h / w
            img = Image(
                io.BytesIO(self.branding.logo_bytes), width=width, height=height
            )
            img.hAlign = "LEFT"
            return img
        except Exception as exc:  # corrupt asset: export without logo
            logger.warning("chat export: logo not usable: %s", exc)
            return None

    # -- turns --------------------------------------------------------------

    def turn(self, t: ExportTurn) -> List[Flowable]:
        st, L = self.st, self.L
        when = format_datetime(t.created_at, self.lang, self.tz) if t.created_at else ""
        when_markup = (
            f'  <font color="#A1A1AA" size="7.5">{when}</font>' if when else ""
        )
        flow: List[Flowable] = []

        if t.role == "user":
            # Each exchange opens with a rule: questions are easy to find when skimming.
            flow.append(Spacer(1, 3 * mm))
            flow.append(
                HRFlowable(width="100%", thickness=0.5, color=RULE, spaceAfter=7)
            )
            label = Paragraph(f"{st.text(L['you'])}{when_markup}", st.role_user)
            body_style = st.question
        else:
            name = self.doc.agent_name if t.role == "assistant" else t.role
            label = Paragraph(f"{st.text(name)}{when_markup}", st.role_agent)
            flow.append(Spacer(1, 2 * mm))
            body_style = st.body

        body: List[Flowable] = []
        for b in t.blocks:
            part = self.block(b, body_style)
            if t.role == "user" and b.kind == "text":
                # The question carries the brand bar: it opens each exchange.
                part = _with_bar(part, st.accent, 2.2)
            body.extend(part)
        if t.uploads:
            names = ", ".join(
                f"{st.text(f.name)} <font color='#A1A1AA'>({file_kind(f)}, {format_size(f.size_bytes)})</font>"
                for f in t.uploads
            )
            body.append(
                Paragraph(f"<b>{L['attachments']}:</b> {names}", st.attachments)
            )

        # Keep the label with the first piece of content (no orphan labels).
        if body:
            flow.append(KeepTogether([label, body[0]]))
            flow.extend(body[1:])
        else:
            flow.append(label)
        return flow

    def block(self, b: ExportBlock, body_style: ParagraphStyle) -> List[Flowable]:
        st, L = self.st, self.L
        if b.kind == "text":
            return self.mdr.render(b.text, body_style)
        if b.kind == "reasoning":
            label = Paragraph(st.text(L["reasoning"]), st.aside_label)
            return [label] + _with_bar(self.mdr.render(b.text, st.reasoning), RULE, 1.2)
        if b.kind == "chart" and b.chart:
            return self.chart(b.chart)
        if b.kind == "tool":
            status = (
                f'  <font color="#B91C1C">· {L["error"]}</font>' if b.is_error else ""
            )
            out: List[Flowable] = [
                Paragraph(
                    f"{L['tool']} · <font face='{self.fonts.mono}'>{st.text(b.title)}</font>{status}",
                    st.aside_label,
                )
            ]
            max_chars = int((CONTENT_W - 24) / (st.tool_code.fontSize * 0.6))
            for label, text in (
                (L["input"], b.tool_input),
                (L["output"], b.tool_output),
            ):
                if not text.strip():
                    continue
                out.append(
                    Paragraph(f'<font color="#A1A1AA">{label}</font>', st.cell_muted)
                )
                out.append(
                    Preformatted(
                        self.fonts.clean_mono(text),
                        st.tool_code,
                        maxLineLength=max_chars,
                        newLineChars="",
                    )
                )
            return out
        if b.kind == "note":
            label = L.get(b.title, b.title)
            text = f": {st.text(b.text)}" if b.text else ""
            return [Paragraph(f"{label}{text}", st.note)]
        if b.kind == "file" and b.file is not None:
            f = b.file
            return [
                Paragraph(
                    f"<b>{L['generated_file']}:</b> {st.text(f.name)}"
                    f" <font color='#71717A'>· {file_kind(f)} · {format_size(f.size_bytes)}</font>",
                    st.chip,
                )
            ]
        return []

    # -- closing files section ----------------------------------------------

    def files_section(self) -> List[Flowable]:
        doc, st, L = self.doc, self.st, self.L
        if not doc.generated_files and not doc.uploaded_files:
            return []
        flow: List[Flowable] = [
            CondPageBreak(70 * mm),
            Spacer(1, 8 * mm),
            HRFlowable(width="100%", thickness=1.2, color=st.accent, spaceAfter=8),
            Paragraph(st.text(L["files"]), st.section),
        ]
        # Uploads first (what the user brought), then what the agent produced,
        # split the way a reader looks for it: documents, images, code.
        groups: Dict[str, List[ExportFile]] = {
            "documents": [],
            "images": [],
            "scripts": [],
        }
        for f in doc.generated_files:
            groups[file_category(f)].append(f)
        sections = [("uploaded", doc.uploaded_files)]
        sections += [(k, groups[k]) for k in ("documents", "images", "scripts")]
        for key, files in sections:
            if not files:
                continue
            flow.append(Paragraph(f"{st.text(L[key])} ({len(files)})", st.subsection))
            flow.append(self.files_table(files))
            if key in ("uploaded", "images"):
                flow.extend(self.previews(files))
        return flow

    def chart(self, chart: Dict[str, Any]) -> List[Flowable]:
        """A chart of the answer: drawing plus a caption (label / query)."""
        st, L = self.st, self.L
        drawing = _chart_drawing(chart, st.accent, self.fonts, self.tz)
        if drawing is None:
            return [
                Paragraph(
                    f"{L['chart']}: {st.text(str(chart.get('query') or ''))}", st.note
                )
            ]
        caption = [f"<b>{st.text(L['chart'])}</b>"]
        if chart.get("y_label"):
            caption.append(st.text(str(chart["y_label"])))
        query = str(chart.get("query") or "").strip()
        if query:
            q = query if len(query) <= 160 else query[:159] + "…"
            caption.append(
                f"<font face='{self.fonts.mono}' size='6.5'>{escape(self.fonts.clean_mono(q))}</font>"
            )
        return [
            KeepTogether(
                [
                    Spacer(1, 2 * mm),
                    drawing,
                    Paragraph(" · ".join(caption), st.chart_caption),
                ]
            )
        ]

    def files_table(self, files: List[ExportFile]) -> Flowable:
        st, L = self.st, self.L
        head = [Paragraph(L[k], st.cell_head) for k in ("name", "type", "size", "turn")]
        rows: List[List[Flowable]] = [head]
        for f in files:
            missing = "" if f.local_path else f" · {L['missing']}"
            name = Paragraph(
                f"{st.text(f.name)}<br/><font face='{self.fonts.mono}' size='6.5' color='#A1A1AA'>"
                f"{escape(self.fonts.clean_mono(f.path))}{st.text(missing)}</font>",
                st.cell,
            )
            rows.append(
                [
                    name,
                    Paragraph(file_kind(f), st.cell),
                    Paragraph(format_size(f.size_bytes), st.cell),
                    Paragraph(
                        f"#{f.turn_number}" if f.turn_number else L["no_turn"], st.cell
                    ),
                ]
            )
        widths = [
            CONTENT_W * 0.55,
            CONTENT_W * 0.15,
            CONTENT_W * 0.14,
            CONTENT_W * 0.16,
        ]
        t = Table(rows, colWidths=widths, repeatRows=1, hAlign="LEFT")
        t.setStyle(
            TableStyle(
                [
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("BACKGROUND", (0, 0), (-1, 0), SURFACE),
                    ("LINEBELOW", (0, 0), (-1, 0), 0.8, FAINT),
                    ("LINEBELOW", (0, 1), (-1, -1), 0.4, RULE),
                    ("TOPPADDING", (0, 0), (-1, -1), 4),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                    ("LEFTPADDING", (0, 0), (-1, -1), 5),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                ]
            )
        )
        return t

    def previews(self, files: List[ExportFile]) -> List[Flowable]:
        """Image previews of generated pictures still on disk."""
        flow: List[Flowable] = []
        for f in files:
            is_image = (f.mime or "").lower() in _PREVIEW_MIMES or Path(
                f.name
            ).suffix.lower() in _PREVIEW_EXTS
            if not f.local_path or not is_image:
                continue
            try:
                if os.path.getsize(f.local_path) > _PREVIEW_MAX_BYTES:
                    continue
                w, h = ImageReader(f.local_path).getSize()
                if not w or not h:
                    continue
                scale = min(
                    _PREVIEW_MAX_W / w, _PREVIEW_MAX_H / h, 1.0 if w > 400 else 2.0
                )
                img = Image(f.local_path, width=w * scale, height=h * scale)
                img.hAlign = "LEFT"
                flow.append(
                    KeepTogether(
                        [
                            Spacer(1, 4 * mm),
                            img,
                            Spacer(1, 1.5 * mm),
                            Paragraph(
                                self.st.text(f.name)
                                + (f" · #{f.turn_number}" if f.turn_number else ""),
                                self.st.caption,
                            ),
                        ]
                    )
                )
            except Exception as exc:  # unreadable image: the table row is enough
                logger.debug("chat export: no preview for %s: %s", f.path, exc)
        return flow

    # -- whole document -----------------------------------------------------

    def build(self) -> bytes:
        buf = io.BytesIO()
        pdf = SimpleDocTemplate(
            buf,
            pagesize=A4,
            leftMargin=MARGIN_X,
            rightMargin=MARGIN_X,
            topMargin=MARGIN_TOP,
            bottomMargin=MARGIN_BOTTOM,
            title=self.doc.title,
            author=self.doc.agent_name,
            subject="AION chat export",
            creator="AION",
        )
        story: List[Flowable] = self.cover()
        for t in self.doc.turns:
            story.extend(self.turn(t))
        story.extend(self.files_section())

        footer = f"{self.doc.agent_name} · {self.L['exported']} {format_datetime(self.doc.exported_at, self.lang, self.tz)}"
        canvas_cls = _numbered_canvas_class(
            self.fonts.clean_sans(self.doc.title),
            self.fonts.clean_sans(footer),
            self.L["page"],
            self.fonts,
        )
        pdf.build(story, canvasmaker=canvas_cls)
        return buf.getvalue()


def render_chat_pdf(
    doc: ChatExportDocument,
    *,
    branding: Optional[PdfBranding] = None,
    lang: str = "en",
    tz=None,
) -> bytes:
    """Render ``doc`` as PDF bytes.

    ``lang`` picks the labels (it/en/de/es/fr), ``tz`` (a tzinfo) the zone of
    the printed dates (UTC when None). CPU-bound: the API runs it in a thread.
    """
    return _Builder(doc, branding or PdfBranding(), lang, tz).build()
