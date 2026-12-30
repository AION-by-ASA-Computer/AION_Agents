"""Entries of Claude's public marketplace AION does not offer because of their licence.

Same list as AION Desktop (``src-tauri/src/plugins/excluded.rs``), reviewed on
2026-12-24 at commit ``c9308d8`` of the catalog: keep the two in sync. Only the
official catalog is filtered: a marketplace or a link added by the admin is the
admin's own choice.
"""

from __future__ import annotations

from typing import Dict, Optional

EXCLUDED: Dict[str, str] = {
    # The licence rules out use from AION.
    "claude-security": "proprietary, only with Anthropic products",
    "sonarqube": "SSAL-1.0, not with AI technology outside the program",
    "zocks-advisor": "modified Apache-2.0, commercial use needs written consent",
    # Limits a commercial product should not pass on to its users unseen.
    "remember": "community licence, no commercial redistribution",
    "sentry-cli": "FSL-1.1, no competing use",
    "pigment": "Pigment Skills License, no competing use",
    "databricks": "Databricks License, only with Databricks services",
    "mergify": "proprietary, only with the Mergify service",
    "unity": "Unity Companion License, only for Unity projects",
    "zyte-web-data": "proprietary EULA",
    "semgrep": "proprietary, all rights reserved",
    "legalzoom": "proprietary",
    # Strong copyleft.
    "postiz": "AGPL-3.0",
    "build-with-wordpress": "GPL-2.0",
    # No licence: all rights reserved by default.
    "browser-use": "no licence",
    "circleback": "no licence",
    "clay": "no licence",
    "figma": "no licence",
    "learn-with-coursera": "no licence",
    "prisma": "no licence",
    "servicenow-sdk": "no licence",
    "sonatype-guide": "no licence",
    "vanguard-advisor-tools": "no licence",
    # Repository not reachable at the review.
    "sumup": "licence not verifiable",
    "vibe-prospecting": "licence not verifiable",
}


def is_excluded(name: str, renames: Dict[str, Optional[str]]) -> bool:
    """True if ``name`` is excluded, also under the new name of a rename."""
    return name in EXCLUDED or any(renames.get(old) == name for old in EXCLUDED)
