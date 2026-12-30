"""EML and MSG email parser (plan §9).

Headers and body become pages of the parent document; attachments are saved
into the derived version folder and listed in the manifest so the worker turns
them into child documents in a subfolder (``<parent folder>/<mail stem>/``).
"""

from __future__ import annotations

import email
import email.policy
import re
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from src.datasets import errors as E
from src.datasets.parsers.base import (
    Attachment,
    ParseOutcome,
    ParsedPage,
    ParseError,
    split_parts,
)
from src.datasets.storage import display_name, sanitize_stored_name

PARSER_NAME = "email"
PARSER_VERSION = "1"
MAX_ATTACHMENTS = 200


def _safe_part_name(name: str, index: int) -> str:
    base = sanitize_stored_name(display_name(name or f"attachment_{index}"))
    return f"{index:03d}_{base}"


def _save_attachment(out_dir: Path, index: int, name: str, data: bytes) -> Attachment:
    folder = out_dir / "attachments"
    folder.mkdir(parents=True, exist_ok=True)
    fname = _safe_part_name(name, index)
    (folder / fname).write_bytes(data)
    rel = f"attachments/{fname}"
    mime = None
    try:
        import mimetypes

        mime = mimetypes.guess_type(name or fname)[0]
    except Exception:  # noqa: BLE001
        pass
    return Attachment(
        name=display_name(name or f"attachment_{index}"), path=rel, mime=mime
    )


def _strip_html(html: str) -> str:
    try:
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(html, "html.parser")
        for tag in soup(["script", "style"]):
            tag.decompose()
        return "\n".join(
            line.strip() for line in soup.get_text("\n").splitlines() if line.strip()
        )
    except Exception:  # noqa: BLE001
        return re.sub(r"<[^>]+>", " ", html)


def _parts_to_pages(
    subject: str, headers: str, body_parts: List[str]
) -> List[ParsedPage]:
    body = "\n\n".join(p for p in body_parts if p.strip())
    text = f"{headers}\n\n{body}".strip()
    parts = split_parts(text)
    return [
        ParsedPage(
            page_no=i + 1,
            text=part,
            kind="text",
            status="ok" if part.strip() else "empty",
            section=subject[:200] if subject else None,
        )
        for i, part in enumerate(parts)
    ]


def _parse_eml(path: Path, out_dir: Path) -> ParseOutcome:
    raw = path.read_bytes()
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    subject = str(msg.get("Subject") or "")
    headers = "\n".join(
        f"{h}: {msg.get(h)}"
        for h in ("From", "To", "Cc", "Date", "Subject")
        if msg.get(h)
    )
    bodies: List[str] = []
    attachments: List[Attachment] = []
    index = 0
    plain = msg.get_body(preferencelist=("plain",))
    html = msg.get_body(preferencelist=("html",))
    if plain is not None:
        try:
            bodies.append(plain.get_content())
        except Exception:  # noqa: BLE001
            bodies.append(str(plain.get_payload()))
    elif html is not None:
        try:
            bodies.append(_strip_html(html.get_content()))
        except Exception:  # noqa: BLE001
            bodies.append(_strip_html(str(html.get_payload())))
    for part in msg.walk():
        if part.is_multipart():
            continue
        disp = (part.get_content_disposition() or "").lower()
        filename = part.get_filename()
        if disp != "attachment" and not filename:
            continue
        if len(attachments) >= MAX_ATTACHMENTS:
            break
        data = part.get_payload(decode=True) or b""
        if not data:
            continue
        index += 1
        attachments.append(
            _save_attachment(out_dir, index, filename or part.get_content_type(), data)
        )
    pages = _parts_to_pages(subject, headers, bodies)
    return ParseOutcome(
        parser=PARSER_NAME,
        pages=pages,
        attachments=attachments,
        warning=(
            f"attachments_truncated: max {MAX_ATTACHMENTS}"
            if len(attachments) >= MAX_ATTACHMENTS
            else None
        ),
    )


def _parse_msg(path: Path, out_dir: Path) -> ParseOutcome:
    try:
        import extract_msg  # type: ignore
    except Exception as exc:  # noqa: BLE001
        raise ParseError(
            "msg_parser_unavailable",
            "python package extract-msg is required to parse .msg files",
        ) from exc
    try:
        msg = extract_msg.openMsg(str(path))
    except Exception as exc:  # noqa: BLE001
        raise ParseError(E.ERR_PARSE_FAILED, f"cannot open MSG: {exc}") from exc
    attachments: List[Attachment] = []
    try:
        subject = str(getattr(msg, "subject", "") or "")
        headers = "\n".join(
            f"{label}: {value}"
            for label, value in (
                ("From", getattr(msg, "sender", "")),
                ("To", getattr(msg, "to", "")),
                ("Cc", getattr(msg, "cc", "")),
                ("Date", getattr(msg, "date", "")),
                ("Subject", subject),
            )
            if value
        )
        body = str(getattr(msg, "body", "") or "")
        html_body = str(getattr(msg, "htmlBody", "") or "")
        if not body.strip() and html_body.strip():
            if isinstance(html_body, bytes):
                html_body = html_body.decode("utf-8", "replace")
            body = _strip_html(html_body)
        bodies = [body] if body.strip() else []
        for idx, att in enumerate(list(getattr(msg, "attachments", []) or []), start=1):
            if len(attachments) >= MAX_ATTACHMENTS:
                break
            data = getattr(att, "data", None)
            if isinstance(data, str):
                data = data.encode("utf-8", "replace")
            if not isinstance(data, (bytes, bytearray)) or not data:
                continue
            name = (
                getattr(att, "longFilename", None)
                or getattr(att, "shortFilename", None)
                or getattr(att, "name", None)
                or f"attachment_{idx}"
            )
            attachments.append(_save_attachment(out_dir, idx, str(name), bytes(data)))
    finally:
        try:
            msg.close()
        except Exception:  # noqa: BLE001
            pass
    pages = _parts_to_pages(subject, headers, bodies)
    return ParseOutcome(parser="msg", pages=pages, attachments=attachments)


def parse(
    path: Path,
    *,
    filename: str,
    out_dir: Optional[Path] = None,
    language: str = "it",
    max_pages: int = 3000,
    progress: Optional[Callable[[int, int], None]] = None,
    resume: bool = False,
) -> ParseOutcome:
    ext = Path(filename or path.name).suffix.lower()
    target_dir = out_dir or path.parent
    if ext == ".msg":
        outcome = _parse_msg(path, target_dir)
    else:
        outcome = _parse_eml(path, target_dir)
    if len(outcome.pages) > max(1, max_pages):
        dropped = len(outcome.pages) - max_pages
        outcome.pages = outcome.pages[:max_pages]
        note = f"page_limit: {dropped} part(s) not extracted"
        outcome.warning = f"{outcome.warning}; {note}" if outcome.warning else note
    if progress:
        for i in range(len(outcome.pages)):
            progress(i + 1, len(outcome.pages))
    return outcome
