#!/usr/bin/env python3
"""Customer-facing release notes of AION Agents (see releases/README.md).

Used by CI only, standard library only so it runs without installing the project:

- ``check``     on pull requests: fragments are well formed and feat/fix PRs have one;
- ``assemble``  on the release-please PR: fragments -> releases/X.Y.Z.md (+ .en.md);
- ``send``      after the release: send both files to the AION Control Plane, which
                creates a DRAFT news item (nothing is published automatically).
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RELEASES = ROOT / "releases"

# Change types, in the order they appear under "All changes"
CHANGE_TYPES = ("added", "changed", "fixed", "security")
# Entries that shape the release instead of listing a change
META_TYPES = ("title", "summary", "upgrade")
# Conventional Commit types whose effect a customer can notice
NEEDS_NOTE = re.compile(r"^(feat|fix|perf|revert)(\([^)]*\))?!?:|^\w+(\([^)]*\))?!:")

WORDS = {
    "it": {
        "highlights": "Novità",
        "upgrade": "Aggiornamento",
        "changes": "Tutte le modifiche",
        "added": "Aggiunto",
        "changed": "Modificato",
        "fixed": "Corretto",
        "security": "Sicurezza",
    },
    "en": {
        "highlights": "Highlights",
        "upgrade": "Upgrading",
        "changes": "All changes",
        "added": "Added",
        "changed": "Changed",
        "fixed": "Fixed",
        "security": "Security",
    },
}


def parse_fragment(text: str, name: str) -> list[dict[str, str]]:
    """Parse one fragment file into entries; raise ValueError naming the file."""
    entries = []
    for block in re.split(r"^---\s*$", text, flags=re.MULTILINE):
        entry: dict[str, str] = {}
        for line in block.strip().splitlines():
            key, sep, value = line.partition(":")
            if not sep or key.strip() not in ("type", "highlight", "it", "en"):
                raise ValueError(f"{name}: unexpected line: {line!r}")
            entry[key.strip()] = value.strip()
        if not entry:
            continue
        if entry.get("type") not in CHANGE_TYPES + META_TYPES:
            raise ValueError(f"{name}: type must be one of {CHANGE_TYPES + META_TYPES}")
        if not entry.get("it") or not entry.get("en"):
            raise ValueError(f"{name}: both 'it' and 'en' are required")
        entries.append(entry)
    if not entries:
        raise ValueError(f"{name}: empty fragment")
    return entries


def load_fragments(folder: Path) -> list[dict[str, str]]:
    """All entries of releases/next/, in file-name order (stable output)."""
    return [
        entry
        for path in sorted(folder.glob("*.md"))
        for entry in parse_fragment(path.read_text(encoding="utf-8"), path.name)
    ]


def render(entries: list[dict[str, str]], version: str, date: str, lang: str) -> str:
    """One release file in one language, in the layout the portal and the CP read."""
    words = WORDS[lang]
    of_type = {
        kind: [e[lang] for e in entries if e["type"] == kind]
        for kind in CHANGE_TYPES + META_TYPES
    }
    # Announcement: the highlighted lines, else what is new, else every change
    highlights = (
        [
            e[lang]
            for e in entries
            if e["type"] in CHANGE_TYPES and e.get("highlight") == "true"
        ]
        or of_type["added"]
        or [e[lang] for e in entries if e["type"] in CHANGE_TYPES]
    )

    def bullets(lines: list[str]) -> str:
        return "\n".join(f"- {line}" for line in lines)

    title = f" · {of_type['title'][0]}" if of_type["title"] else ""
    parts = [f"---\ndate: {date}\n---", f"# AION Agents {version}{title}"]
    if of_type["summary"]:
        parts.append(" ".join(of_type["summary"]))
    if highlights:
        parts.append(f"## {words['highlights']}\n\n{bullets(highlights)}")
    if of_type["upgrade"]:
        parts.append(f"## {words['upgrade']}\n\n{bullets(of_type['upgrade'])}")
    changes = [
        f"### {words[k]}\n\n{bullets(of_type[k])}" for k in CHANGE_TYPES if of_type[k]
    ]
    if changes:
        parts.append("\n\n".join([f"## {words['changes']}", *changes]))
    return "\n\n".join(parts) + "\n"


def assemble(version: str, date: str, releases: Path = RELEASES) -> bool:
    """Write the two release files and delete the fragments. False if there are none."""
    entries = load_fragments(releases / "next")
    if not entries:
        return False
    for lang, suffix in (("it", ".md"), ("en", ".en.md")):
        (releases / f"{version}{suffix}").write_text(
            render(entries, version, date, lang), encoding="utf-8"
        )
    for path in (releases / "next").glob("*.md"):
        path.unlink()
    return True


def check(
    title: str, changed: list[str], labels: list[str], releases: Path = RELEASES
) -> str:
    """Return the reason the pull request fails, or an empty string."""
    try:
        load_fragments(releases / "next")
    except ValueError as exc:
        return str(exc)
    if "skip-changelog" in labels or not NEEDS_NOTE.match(title):
        return ""
    if any(f.startswith("releases/next/") and f.endswith(".md") for f in changed):
        return ""
    return (
        "This PR changes something users can notice: add a file in releases/next/ "
        "(see releases/README.md) or the 'skip-changelog' label."
    )


def send(version: str, releases: Path = RELEASES) -> int:
    """POST the release files to the Control Plane (draft news). Returns an exit code."""
    italian = releases / f"{version}.md"
    english = releases / f"{version}.en.md"
    token = os.environ.get("NEWS_CI_TOKEN", "")
    if not italian.is_file():
        print(f"No releases/{version}.md: no news draft to create.")
        return 0
    if not token:
        print("::warning::NEWS_CI_TOKEN is not set: the news draft was not created.")
        return 0
    text = italian.read_text(encoding="utf-8")
    date = re.search(r"^date:\s*(\d{4}-\d{2}-\d{2})", text, re.MULTILINE)
    payload = {
        "product": "agents",
        "file_name": italian.name,
        "markdown": text,
        "markdown_en": english.read_text(encoding="utf-8") if english.is_file() else "",
        "date": date.group(1) if date else None,
    }
    base = os.environ.get("NEWS_CP_URL", "https://control.aion-asa.com")
    request = urllib.request.Request(
        f"{base}/v1/ci/news/release-file",
        data=json.dumps(payload).encode(),
        # Cloudflare, in front of the Control Plane, refuses urllib's default
        # client name (HTTP 403, "error code: 1010"): send our own.
        headers={
            "Content-Type": "application/json",
            "User-Agent": "aion-release-notes/1.0",
            "X-Aion-Ci-Key": token,
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310 - fixed https URL
            print("Control Plane:", response.read().decode())
    except urllib.error.HTTPError as exc:
        print(f"::error::Control Plane answered HTTP {exc.code}: {exc.read()[:300]!r}")
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    checking = sub.add_parser("check", help="validate fragments on a pull request")
    checking.add_argument(
        "--changed-files", type=Path, required=True, help="one path per line"
    )
    assembling = sub.add_parser("assemble", help="fragments -> releases/X.Y.Z(.en).md")
    assembling.add_argument("version")
    assembling.add_argument("--date", default=datetime.date.today().isoformat())
    sending = sub.add_parser("send", help="send a release to the Control Plane")
    sending.add_argument("version")
    args = parser.parse_args(argv)

    if args.command == "check":
        # title and labels come from the environment: never interpolate them into a shell line
        error = check(
            os.environ.get("PR_TITLE", ""),
            args.changed_files.read_text(encoding="utf-8").split(),
            json.loads(os.environ.get("PR_LABELS") or "[]"),
        )
        if error:
            print(f"::error::{error}")
            return 1
        return 0
    if args.command == "assemble":
        if not assemble(args.version, args.date):
            print("releases/next/ is empty: nothing to assemble.")
        return 0
    return send(args.version)


if __name__ == "__main__":
    sys.exit(main())
