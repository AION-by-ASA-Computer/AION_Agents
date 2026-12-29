#!/usr/bin/env python3
"""Fail CI when a third-party skill with a proprietary licence is in config_std/.

The repository is public: such packages may only live in
``config_proprietary/skills/`` (gitignored). AION's own ``docx``, ``pdf``, ``pptx``
and ``xlsx`` skills have the same names, so the check looks at the texts.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MARKERS = (
    "© 2025 Anthropic, PBC. All rights reserved.",
    "license: Proprietary",
)


def find(folder: Path) -> list[Path]:
    """Licences and skills under ``folder`` that carry one of ``MARKERS``."""
    files = [*folder.rglob("LICENSE*"), *folder.rglob("SKILL.md")]
    return sorted(
        p
        for p in files
        if p.is_file()
        and any(m in p.read_text(encoding="utf-8", errors="replace") for m in MARKERS)
    )


def main() -> int:
    found = find(ROOT / "config_std")
    if found:
        print(
            "ERROR: skills with a proprietary licence in config_std/:", file=sys.stderr
        )
        for path in found:
            print(f"  - {path.relative_to(ROOT)}", file=sys.stderr)
        print("Move them to config_proprietary/skills/ (gitignored).", file=sys.stderr)
        return 1
    print("OK: config_std has no proprietary skills")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
