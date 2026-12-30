"""Child process entry point for dataset parsing and ZIP extraction (plan §5).

Started by ``src.datasets.worker`` as::

    python -m src.datasets.parse_child --mode parse --src ... --out ... ...

It never touches the database. Pages are written to ``<out>/pages/pNNNN.md``
with a ``manifest.json``; ``extract_archive`` writes staged files under
``<out>/extracted`` and a manifest. Progress and the final outcome are JSON
lines on stdout (logs go to stderr), so a library printing to stdout cannot
break the parent's protocol (we redirect Python stdout to stderr while parsers
run).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

_REAL_STDOUT = sys.stdout


def _emit(payload: Dict[str, Any]) -> None:
    """Write one protocol JSON line to the real stdout and flush it."""
    _REAL_STDOUT.write(json.dumps(payload, ensure_ascii=False) + "\n")
    _REAL_STDOUT.flush()


def _write_manifest(out: Path, data: Dict[str, Any]) -> None:
    out.mkdir(parents=True, exist_ok=True)
    tmp = out / "manifest.json.tmp"
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(out / "manifest.json")


def _run_parse(args: argparse.Namespace) -> Dict[str, Any]:
    from src.datasets.parsers.base import dispatch

    out = Path(args.out)
    pages_dir = out / "pages"
    pages_dir.mkdir(parents=True, exist_ok=True)

    def progress(done: int, total: int) -> None:
        _emit({"event": "progress", "done": int(done), "total": int(total or 0)})

    started = time.monotonic()
    resume = bool(getattr(args, "resume", False))
    outcome = dispatch(
        Path(args.src),
        filename=args.filename,
        out_dir=out,
        language=args.language,
        max_pages=args.max_pages,
        progress=progress,
        resume=resume,
    )
    keep_pages = {
        int(page.page_no)
        for page in outcome.pages
        if page.status == "ok" and (page.text or "").strip()
    }
    # Write/overwrite page files. On a fresh parse remove every old page first
    # so deleted pages cannot linger; on resume (startup requeue) keep the
    # pages the parser skipped and only drop stale pages not in this outcome.
    for old in pages_dir.glob("p*.md"):
        try:
            num = int("".join(ch for ch in old.stem if ch.isdigit()) or "0")
        except ValueError:
            num = 0
        if not resume or num not in keep_pages:
            old.unlink(missing_ok=True)
    page_meta: List[Dict[str, Any]] = []
    for page in outcome.pages:
        if page.status == "ok" and (page.text or "").strip():
            target = pages_dir / f"p{int(page.page_no):04d}.md"
            # On resume a page already present is already the source of truth
            # returned by the parser: rewriting is idempotent.
            target.write_text(page.text, encoding="utf-8")
        page_meta.append(page.meta())
    manifest = {
        "parser": outcome.parser,
        "parser_version": outcome.parser_version,
        "status": outcome.status,
        "error_code": outcome.error_code,
        "error_message": outcome.error_message,
        "warning": outcome.warning,
        "stored_only": bool(outcome.stored_only),
        "normalized_pdf": bool(outcome.normalized_pdf),
        "page_count": len(outcome.pages),
        "pages_ok": outcome.pages_ok,
        "pages_failed": outcome.pages_failed,
        "pages": page_meta,
        "attachments": [
            {"name": a.name, "path": a.path, "mime": a.mime}
            for a in outcome.attachments
        ],
        "elapsed_sec": round(time.monotonic() - started, 3),
    }
    _write_manifest(out, manifest)
    return {
        "status": outcome.status,
        "parser": outcome.parser,
        "error_code": outcome.error_code,
        "error_message": outcome.error_message,
        "warning": outcome.warning,
        "page_count": len(outcome.pages),
        "pages_ok": outcome.pages_ok,
        "pages_failed": outcome.pages_failed,
        "stored_only": bool(outcome.stored_only),
        "attachment_count": len(outcome.attachments),
    }


def _run_archive(args: argparse.Namespace) -> Dict[str, Any]:
    from src.datasets.parsers.archive import extract_zip
    from src.datasets.parsers.base import ParseError

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    try:
        manifest = extract_zip(
            Path(args.src),
            out,
            max_files=args.archive_max_files,
            max_unpacked_mb=args.archive_max_unpacked_mb,
            max_file_mb=args.archive_max_file_mb,
        )
        _write_manifest(out, manifest)
        _emit(
            {
                "event": "progress",
                "done": int(manifest.get("extracted_count") or 0),
                "total": int(manifest.get("extracted_count") or 0),
            }
        )
        return {
            "status": "ready",
            "extracted_count": manifest.get("extracted_count", 0),
            "skipped_count": manifest.get("skipped_count", 0),
        }
    except ParseError as exc:
        return {
            "status": "failed",
            "error_code": exc.code,
            "error_message": exc.message[:500],
        }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="AION dataset parse child")
    parser.add_argument("--mode", choices=("parse", "extract_archive"), default="parse")
    parser.add_argument("--src", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--filename", default="")
    parser.add_argument("--language", default="it")
    parser.add_argument("--max-pages", type=int, default=3000)
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Keep pages already written in --out and skip them (restart resume)",
    )
    parser.add_argument("--archive-max-files", type=int, default=2000)
    parser.add_argument("--archive-max-unpacked-mb", type=int, default=2048)
    parser.add_argument("--archive-max-file-mb", type=int, default=200)
    args = parser.parse_args(argv)
    if not args.filename:
        args.filename = args.src.name
    # Keep stdout clean: parsers/libraries that print go to stderr instead.
    sys.stdout = sys.stderr
    try:
        if args.mode == "extract_archive":
            result = _run_archive(args)
        else:
            result = _run_parse(args)
    except Exception as exc:  # noqa: BLE001 - reported to the parent as failed
        result = {
            "status": "failed",
            "error_code": "parse_failed",
            "error_message": f"{type(exc).__name__}: {exc}"[:500],
        }
    _emit({"event": "result", **result})
    return 0


if __name__ == "__main__":
    sys.exit(main())
