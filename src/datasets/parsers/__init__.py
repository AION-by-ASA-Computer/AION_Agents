"""File parsers used by ``src.datasets.parse_child`` (plan §9).

One module per family; ``base.dispatch`` detects the real type from magic
bytes (never from the extension alone) and routes to the right parser.
"""

from src.datasets.parsers.base import (
    ParsedPage,
    ParseOutcome,
    ParseError,
    detect_kind,
    dispatch,
)

__all__ = ["ParsedPage", "ParseOutcome", "ParseError", "detect_kind", "dispatch"]
