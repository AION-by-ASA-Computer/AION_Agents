"""Chat PDF export: formatting (src/chat_export/document.py), markdown
normalization and rendering (src/chat_export/pdf.py) and the download route
``GET /chat-ui/conversations/{id}/export.pdf``.
"""

from datetime import datetime, timezone

import pymupdf

from src.chat_export import ExportOptions, build_chat_export, render_chat_pdf
from src.chat_export.pdf import _normalize_markdown, chart_series, file_category
from src.chat_export.session_files import list_session_files
from src.test.test_api_contract_responses import CONV, client  # noqa: F401 (fixture)

NOW = datetime(2026, 12, 11, 10, 0, tzinfo=timezone.utc)

MESSAGES = [
    {
        "role": "user",
        "content": "Fammi il report",
        "created_at": NOW,
        "artifacts": [
            {
                "storage_key": "uploads/dati.xlsx",
                "original_name": "dati.xlsx",
                "mime": "application/vnd.ms-excel",
                "size_bytes": 0,
                "kind": "user_attachment",
            }
        ],
    },
    {
        "role": "assistant",
        "content": "Ecco il report.",
        "created_at": NOW,
        "artifacts": [
            {
                "storage_key": "workspace/legacy.csv",
                "original_name": "legacy.csv",
                "mime": "text/csv",
                "size_bytes": 10,
                "kind": "artifact",
            }
        ],
        "timeline": [
            {"kind": "reasoning", "content": "Penso ai totali."},
            {
                "kind": "tool",
                "name": "run_python",
                "input": {"code": "1+1"},
                "output": "2",
                "status": "done",
            },
            {
                "kind": "artifact",
                "title": "report.pdf",
                "artType": "pdf",
                "savedPath": "workspace/report.pdf",
            },
            {"kind": "status", "content": "solo live"},
            {"kind": "text", "content": "Ecco il report."},
        ],
    },
    # Answer made only of a tool call: empty without tools, so dropped.
    {
        "role": "assistant",
        "content": "",
        "created_at": NOW,
        "artifacts": [],
        "timeline": [
            {
                "kind": "tool",
                "name": "noop",
                "input": {},
                "output": "",
                "status": "done",
            }
        ],
    },
]


def _build(options: ExportOptions):
    return build_chat_export(
        title="Report",
        agent_name="Agente Test",
        created_at=NOW,
        messages=MESSAGES,
        options=options,
        exported_at=NOW,
    )


def test_default_export_keeps_only_questions_answers_and_files():
    """Without options: no reasoning, no tool calls, no live-only segments;
    uploads and generated files (timeline + legacy rows) are all collected."""
    doc = _build(ExportOptions())
    kinds = [b.kind for t in doc.turns for b in t.blocks]
    assert "reasoning" not in kinds and "tool" not in kinds
    assert len(doc.turns) == 2  # the tool-only answer disappears
    assert [f.name for f in doc.uploaded_files] == ["dati.xlsx"]
    assert [f.name for f in doc.generated_files] == ["report.pdf", "legacy.csv"]
    assert all(f.turn_number == 2 for f in doc.generated_files)
    assert doc.question_count == 1


def test_full_export_adds_reasoning_and_tool_calls():
    """With both options the reasoning and every tool call are kept, in order."""
    doc = _build(ExportOptions(include_reasoning=True, include_tools=True))
    answer = doc.turns[1]
    assert [b.kind for b in answer.blocks][:3] == ["reasoning", "tool", "file"]
    tool = answer.blocks[1]
    assert tool.title == "run_python" and '"code": "1+1"' in tool.tool_input
    assert len(doc.turns) == 3


def test_markdown_normalization_nests_short_indents_and_splits_blocks():
    """Lists glued to a paragraph get a blank line; 2-3 space nesting becomes
    4-space nesting (Python-Markdown); fenced code is untouched."""
    src = "Intro:\n1. uno\n   - a\n   - b\n2. due\n```\n  - not a list\n```"
    out = _normalize_markdown(src)
    assert "Intro:\n\n1. uno\n    - a\n    - b\n2. due" in out
    assert "  - not a list" in out


def test_render_pdf_contains_the_conversation():
    """The rendered PDF has the title, the Q&A and the closing files section."""
    pdf = render_chat_pdf(_build(ExportOptions()), lang="it")
    assert pdf.startswith(b"%PDF")
    text = "".join(p.get_text() for p in pymupdf.open(stream=pdf, filetype="pdf"))
    for needle in (
        "Report",
        "Fammi il report",
        "Ecco il report.",
        "File della chat",
        "report.pdf",
        "dati.xlsx",
    ):
        assert needle in text, needle
    assert "Penso ai totali" not in text


def test_export_route_returns_pdf_for_owner_only(client):  # noqa: F811
    """The owner downloads a PDF (tool calls only on request); an unknown or
    foreign chat answers 404."""
    res = client.get(f"/chat-ui/conversations/{CONV}/export.pdf?lang=it&tz=Europe/Rome")
    assert res.status_code == 200, res.text
    assert res.headers["content-type"] == "application/pdf"
    assert "attachment" in res.headers["content-disposition"]
    text = "".join(
        p.get_text() for p in pymupdf.open(stream=res.content, filetype="pdf")
    )
    assert "Riassumi" in text and "sandbox_read_file" not in text
    assert "report.md" in text  # generated file of the seeded chat

    res = client.get(
        f"/chat-ui/conversations/{CONV}/export.pdf?include_tools=true&tz=Not/AZone"
    )
    assert res.status_code == 200
    text = "".join(
        p.get_text() for p in pymupdf.open(stream=res.content, filetype="pdf")
    )
    assert "sandbox_read_file" in text

    assert client.get("/chat-ui/conversations/not-mine/export.pdf").status_code == 404


_CHART = {
    "chart_kind": "bar",
    "x_key": "mese",
    "y_label": "Vendite",
    "data": [
        {"mese": m, "vendite": v} for m, v in (("Gen", 120), ("Feb", 98), ("Mar", 143))
    ],
}


def _chart_messages():
    return [
        {"role": "user", "content": "Grafico delle vendite?"},
        {
            "role": "assistant",
            "timeline": [
                {"kind": "text", "content": "Ecco il grafico."},
                {"kind": "chart", "id": "c1", "chart": _CHART},
                {"kind": "chart", "id": "c2"},  # payload gone: no block by default
            ],
        },
    ]


def test_charts_are_exported_by_default_and_drawn():
    """Charts are part of the answer: exported without the tool option, a
    chart whose payload is gone is skipped, and the PDF draws its axis labels."""
    doc = build_chat_export(
        title="Vendite",
        agent_name="AION",
        created_at=None,
        messages=_chart_messages(),
        options=ExportOptions(),
        exported_at=datetime(2026, 12, 11, tzinfo=timezone.utc),
    )
    kinds = [b.kind for b in doc.turns[1].blocks]
    assert kinds == ["text", "chart"]
    xs, series = chart_series(_CHART)
    assert xs == ["Gen", "Feb", "Mar"] and series == [("vendite", [120.0, 98.0, 143.0])]
    text = "".join(
        p.get_text()
        for p in pymupdf.open(stream=render_chat_pdf(doc, lang="it"), filetype="pdf")
    )
    assert "Feb" in text and "Grafico" in text


def test_disk_files_join_the_closing_lists(tmp_path):
    """Scripts and files written by tools (no history entry) are listed from
    the session folder; an upload stored as ``<id>_<name>`` is not repeated,
    derived/ and hidden files stay out, and generated files are grouped."""
    (tmp_path / "uploads").mkdir()
    (tmp_path / "workspace" / "out").mkdir(parents=True)
    (tmp_path / "derived").mkdir()
    (tmp_path / "uploads" / "a.xlsx").write_bytes(b"x")
    (tmp_path / "uploads" / "0123456789_a.xlsx").write_bytes(b"x")
    (tmp_path / "workspace" / "plot.py").write_text("print(1)")
    (tmp_path / "workspace" / "out" / "chart.png").write_bytes(b"png")
    (tmp_path / "workspace" / ".hidden").write_text("no")
    (tmp_path / "derived" / "page.txt").write_text("no")
    rows = list_session_files(tmp_path)
    assert [r.path for r in rows] == [
        "uploads/0123456789_a.xlsx",
        "workspace/out/chart.png",
        "workspace/plot.py",
    ]

    messages = [
        {
            "role": "user",
            "content": "Ciao",
            "artifacts": [
                {
                    "storage_key": "uploads/a.xlsx",
                    "original_name": "a.xlsx",
                    "kind": "user_attachment",
                }
            ],
        },
        {"role": "assistant", "content": "Fatto."},
    ]
    doc = build_chat_export(
        title="t",
        agent_name="AION",
        created_at=None,
        messages=messages,
        options=ExportOptions(),
        exported_at=datetime(2026, 12, 11, tzinfo=timezone.utc),
        session_files=rows,
    )
    assert [f.path for f in doc.uploaded_files] == ["uploads/a.xlsx"]
    generated = {f.path: file_category(f) for f in doc.generated_files}
    assert generated == {
        "workspace/out/chart.png": "images",
        "workspace/plot.py": "scripts",
    }
    assert all(f.turn_number == 0 for f in doc.generated_files)
