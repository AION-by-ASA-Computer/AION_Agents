"""Chat export: turn a conversation into a readable document (PDF today).

Two steps, kept apart so other formats can reuse the first one:

- ``document.build_chat_export`` formats the chat-ui history (the same rows
  ``GET /chat-ui/conversations/{id}/messages`` serves) into a
  ``ChatExportDocument``: questions, answers, optional reasoning and tool
  calls, the files the user uploaded and the files the agent generated;
- ``pdf.render_chat_pdf`` lays that document out as an A4 PDF.

Used by ``GET /chat-ui/conversations/{id}/export.pdf`` (src/api/chat_ui.py).
See docs/clients/chat-export.md.
"""

from src.chat_export.document import (
    ChatExportDocument,
    ExportBlock,
    ExportFile,
    ExportOptions,
    ExportTurn,
    build_chat_export,
)
from src.chat_export.pdf import PdfBranding, render_chat_pdf
from src.chat_export.session_files import SessionFile, list_session_files

__all__ = [
    "ChatExportDocument",
    "ExportBlock",
    "ExportFile",
    "ExportOptions",
    "ExportTurn",
    "PdfBranding",
    "SessionFile",
    "build_chat_export",
    "list_session_files",
    "render_chat_pdf",
]
