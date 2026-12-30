"""Audio/video transcription when STT is configured (plan Q7).

If no STT service/model is configured the file is ``stored_only``. When STT
is available the transcript becomes a single ``transcript`` page (timestamped
chunks are not exposed as separate pages in v1).
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Callable, Optional

from src.datasets.parsers.base import ParseOutcome, ParsedPage

PARSER_NAME = "audio"
PARSER_VERSION = "1"


def _stt_configured() -> bool:
    try:
        from src.tools.audio_transcribe import (
            find_local_model,
            is_remote_stt_enabled,
            local_model_name,
        )

        if is_remote_stt_enabled():
            return True
        return find_local_model(local_model_name()) is not None
    except Exception:  # noqa: BLE001
        return False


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
    if not _stt_configured():
        return ParseOutcome(
            parser=PARSER_NAME,
            stored_only=True,
            status="stored_only",
            warning="stt_not_configured",
        )
    try:
        from src.tools.audio_transcribe import (
            build_engine_from_env,
            resolve_language,
            transcribe_audio_to_text,
        )

        engine = build_engine_from_env()
        res = asyncio.run(
            transcribe_audio_to_text(
                path,
                engine=engine,
                language=resolve_language("") or language,
            )
        )
    except Exception as exc:  # noqa: BLE001
        return ParseOutcome(
            parser=PARSER_NAME,
            status="failed",
            error_code="stt_failed",
            error_message=str(exc)[:500],
        )
    if not res.get("ok"):
        if res.get("error") in ("empty", "not_a_file", "too_long"):
            return ParseOutcome(
                parser=PARSER_NAME,
                stored_only=(res.get("error") in ("empty",)),
                status="stored_only" if res.get("error") == "empty" else "failed",
                warning="stt_empty" if res.get("error") == "empty" else None,
                error_code=None if res.get("error") == "empty" else "stt_failed",
                error_message=(res.get("message") or "")[:500] or None,
            )
        return ParseOutcome(
            parser=PARSER_NAME,
            status="failed",
            error_code="stt_failed",
            error_message=(res.get("message") or res.get("error") or "")[:500],
        )
    text = (res.get("text") or "").strip()
    if progress:
        progress(1, 1)
    return ParseOutcome(
        parser=PARSER_NAME,
        pages=[
            ParsedPage(
                page_no=1,
                text=text,
                kind="transcript",
                status="ok" if text else "empty",
                section=Path(filename or path.name).name[:200],
            )
        ],
        warning=(
            f"duration_sec: {res.get('duration_sec')}"
            if res.get("duration_sec")
            else None
        ),
    )
