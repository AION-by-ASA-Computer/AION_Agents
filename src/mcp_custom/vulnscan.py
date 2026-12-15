"""Known-vulnerability check of the Python packages installed for a custom MCP server.

Run by the verification step (``verify.run_verification``) **before** the
dependencies are installed: pip first resolves the complete tree without
installing anything (``pip install --dry-run --report``, transitive dependencies
included, exact versions), this module checks that list against the OSV database
(https://osv.dev, which aggregates the PyPI advisories, GitHub Security Advisories,
CVE ids and the OpenSSF list of malicious packages) and only then the install
runs, pinned to the versions that were checked. When an already built dependency
folder is reused, the packages installed there are checked instead
(``installed_packages``).

Malicious packages (OSV ids ``MAL-...``) are not blocked: like vulnerabilities they
require the admin's acceptance (the customer decides, the responsibility is theirs),
and they are flagged as ``MALICIOUS`` at the top of the list.

The result is stored in the upload state (``StagedUpload.build["vulnerabilities"]``)
and drives the install rule in ``install.start_install``: when vulnerabilities are
found, or the check could not be completed, nothing is installed until the admin
explicitly accepts the risk (disclaimer checkbox in admin-ui, Install button); the
acceptance is audited at that moment and later copied into the registry entry.

Only the package names and versions leave the server (never code or data).
The check runs on the backend, not in the jail: the backend already has outbound
access (LLM, OAuth providers) and honours the corporate proxy/CA settings.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from datetime import datetime, timezone
from email.parser import HeaderParser
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("aion.mcp_custom.vulnscan")

# Outcome of a scan. "vulnerable" and "unknown" require the admin's acceptance.
STATUS_CLEAN = "clean"
STATUS_VULNERABLE = "vulnerable"
STATUS_UNKNOWN = "unknown"  # the database could not be queried (offline, error)
STATUS_NO_PACKAGES = (
    "no_packages"  # nothing installed: the package declares no dependencies
)

# Statuses for which the install needs an explicit risk acceptance.
ACCEPTANCE_REQUIRED = frozenset({STATUS_VULNERABLE, STATUS_UNKNOWN})

# Version of the disclaimer text shown in admin-ui (admin_hub.custom_upload.vuln_disclaimer
# in the locales). Recorded with every acceptance: bump it whenever the text changes,
# so an acceptance can always be tied to the exact wording the admin saw.
DISCLAIMER_VERSION = "custom-mcp-vuln-disclaimer-v2"

# Bounds that keep a pathological dependency tree from flooding the UI/audit log.
MAX_PACKAGES = 500
MAX_VULNERABILITIES = 200
# Parallel detail lookups against the OSV API.
_DETAIL_CONCURRENCY = 8


def osv_base_url() -> str:
    """OSV API root (``AION_CUSTOM_MCP_OSV_URL``, default the public https://api.osv.dev).

    Overridable for companies that mirror OSV internally.
    """
    return (os.environ.get("AION_CUSTOM_MCP_OSV_URL") or "https://api.osv.dev").rstrip(
        "/"
    )


def osv_timeout_seconds() -> float:
    """Timeout of each OSV request (``AION_CUSTOM_MCP_OSV_TIMEOUT``, default 20s)."""
    try:
        return max(1.0, float(os.environ.get("AION_CUSTOM_MCP_OSV_TIMEOUT") or 20))
    except ValueError:
        return 20.0


def requires_acceptance(result: Optional[Dict[str, Any]]) -> bool:
    """True when activating needs the admin's explicit risk acceptance.

    A missing result (uploads verified by an older AION) counts as "unknown": the
    packages were never checked, so the risk is the admin's to accept.
    """
    if not result:
        return True
    return result.get("status") in ACCEPTANCE_REQUIRED


def _normalize(name: str) -> str:
    """PEP 503 normalised project name (``Foo_Bar`` -> ``foo-bar``)."""
    return re.sub(r"[-_.]+", "-", name).lower()


def resolved_packages(report_path: Path) -> List[Tuple[str, str]]:
    """(name, version) of every distribution pip would install, from its ``--report`` JSON.

    The report of ``pip install --dry-run --report`` lists the whole resolved tree
    (direct and transitive dependencies) with the metadata of each distribution.
    Raises ``ValueError`` when the file is missing or malformed.
    """
    try:
        data = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"pip resolution report unreadable: {exc}") from exc
    found: Dict[str, Tuple[str, str]] = {}
    for item in data.get("install") or []:
        meta = item.get("metadata") or {}
        name, version = meta.get("name"), meta.get("version")
        if name and version:
            found[_normalize(str(name))] = (str(name).strip(), str(version).strip())
    return [found[k] for k in sorted(found)][:MAX_PACKAGES]


def pinned_constraints(report_path: Path) -> List[str]:
    """``name==version`` lines that pin the install to the resolved (checked) tree.

    Distributions referenced by a direct URL are skipped: pip constraints only
    accept named versions, and a URL already designates one exact file.
    """
    data = json.loads(report_path.read_text(encoding="utf-8"))
    lines = []
    for item in data.get("install") or []:
        meta = item.get("metadata") or {}
        if item.get("is_direct") or not meta.get("name") or not meta.get("version"):
            continue
        lines.append(f"{meta['name']}=={meta['version']}")
    return sorted(set(lines))


def installed_packages(deps_dir: Optional[Path]) -> List[Tuple[str, str]]:
    """(name, version) of every distribution installed in ``deps_dir``.

    Read from the ``*.dist-info/METADATA`` files pip writes with ``--target``: this
    is the full resolved tree, transitive dependencies included. Sorted and
    de-duplicated; empty when the folder is missing.
    """
    if deps_dir is None or not deps_dir.is_dir():
        return []
    found: Dict[str, Tuple[str, str]] = {}
    for meta in sorted(deps_dir.glob("*.dist-info/METADATA")):
        try:
            headers = HeaderParser().parsestr(
                meta.read_text(encoding="utf-8", errors="replace")
            )
        except OSError:
            continue
        name, version = headers.get("Name"), headers.get("Version")
        if name and version:
            found[_normalize(name)] = (name.strip(), version.strip())
    return [found[k] for k in sorted(found)][:MAX_PACKAGES]


def _is_malicious(vuln_id: str, record: Dict[str, Any]) -> bool:
    """True for a package published to attack (OpenSSF malicious-packages, ids ``MAL-``)."""
    return any(
        str(n).startswith("MAL-") for n in [vuln_id, *(record.get("aliases") or [])]
    )


def _severity(vuln: Dict[str, Any]) -> str:
    """Severity label of an OSV record: MALICIOUS, LOW/MODERATE/HIGH/CRITICAL, or UNKNOWN.

    GitHub advisories carry it in ``database_specific.severity``; other sources only
    publish a CVSS vector, which is not converted here (shown as UNKNOWN, the id
    links to the full record).
    """
    if _is_malicious(str(vuln.get("id") or ""), vuln):
        return "MALICIOUS"
    label = str((vuln.get("database_specific") or {}).get("severity") or "").upper()
    return (
        label
        if label in ("LOW", "MODERATE", "MEDIUM", "HIGH", "CRITICAL")
        else "UNKNOWN"
    )


def _fixed_versions(vuln: Dict[str, Any], package: str) -> List[str]:
    """Versions that fix ``vuln`` for ``package`` (from the OSV ``affected`` ranges)."""
    out: List[str] = []
    for affected in vuln.get("affected") or []:
        pkg = affected.get("package") or {}
        if _normalize(str(pkg.get("name") or "")) != _normalize(package):
            continue
        for rng in affected.get("ranges") or []:
            for event in rng.get("events") or []:
                fixed = event.get("fixed")
                if fixed and fixed not in out:
                    out.append(str(fixed))
    return out


async def _query_osv(packages: List[Tuple[str, str]]) -> List[Dict[str, Any]]:
    """Query OSV for the given packages; returns one finding per (package, vulnerability).

    Side effect: HTTPS requests to ``osv_base_url()`` (names and versions only).
    Raises on network/HTTP errors (the caller turns them into status "unknown").
    """
    import httpx

    base = osv_base_url()
    timeout = osv_timeout_seconds()
    async with httpx.AsyncClient(timeout=timeout) as client:
        # 1. Which vulnerability ids affect each exact version (one batch request).
        res = await client.post(
            f"{base}/v1/querybatch",
            json={
                "queries": [
                    {"package": {"name": name, "ecosystem": "PyPI"}, "version": version}
                    for name, version in packages
                ]
            },
        )
        res.raise_for_status()
        results = res.json().get("results") or []
        pairs: List[Tuple[str, str, str]] = []  # (package, version, vuln id)
        for (name, version), result in zip(packages, results):
            for vuln in (result or {}).get("vulns") or []:
                if vuln.get("id"):
                    pairs.append((name, version, str(vuln["id"])))
        pairs = pairs[:MAX_VULNERABILITIES]

        # 2. Details of each distinct id (summary, CVE aliases, severity, fixes).
        semaphore = asyncio.Semaphore(_DETAIL_CONCURRENCY)

        async def detail(vuln_id: str) -> Dict[str, Any]:
            async with semaphore:
                r = await client.get(f"{base}/v1/vulns/{vuln_id}")
                r.raise_for_status()
                return r.json()

        ids = sorted({vid for _, _, vid in pairs})
        records = dict(zip(ids, await asyncio.gather(*(detail(i) for i in ids))))

    # The same flaw is often published twice (a GitHub "GHSA-" record and a PyPI
    # "PYSEC-" record that alias each other): keep one finding per flaw and package,
    # preferring the GHSA record (it carries the severity label).
    pairs.sort(key=lambda p: (not p[2].startswith("GHSA-"), p[2]))
    seen: set = set()
    findings = []
    for name, version, vid in pairs:
        rec = records.get(vid) or {}
        names = {vid, *[a for a in rec.get("aliases") or [] if isinstance(a, str)]}
        key = _normalize(name)
        if any((key, n) in seen for n in names):
            continue
        seen.update((key, n) for n in names)
        findings.append(
            {
                "id": vid,
                "package": name,
                "version": version,
                "summary": str(rec.get("summary") or rec.get("details") or "")[:300],
                "aliases": [a for a in rec.get("aliases") or [] if isinstance(a, str)][
                    :10
                ],
                "severity": _severity(rec),
                "malicious": _is_malicious(vid, rec),
                "fixed": _fixed_versions(rec, name),
                "url": f"https://osv.dev/vulnerability/{vid}",
            }
        )
    return findings


async def scan_installed(deps_dir: Optional[Path]) -> Dict[str, Any]:
    """Check the packages already installed in ``deps_dir`` (reused folder) against OSV."""
    return await scan_packages(installed_packages(deps_dir))


async def scan_packages(packages: List[Tuple[str, str]]) -> Dict[str, Any]:
    """Check the given (name, version) list against OSV.

    Never raises: any failure (no network, OSV error) is reported as status
    ``unknown`` with the reason, so the verification itself still completes.
    Returns ``{status, scanned_at, source, packages, vulnerabilities, error}``.
    """
    result: Dict[str, Any] = {
        "status": STATUS_NO_PACKAGES,
        "scanned_at": datetime.now(timezone.utc).isoformat(),
        "source": osv_base_url(),
        "packages": [{"name": n, "version": v} for n, v in packages],
        "vulnerabilities": [],
        "error": None,
    }
    if not packages:
        return result
    try:
        findings = await _query_osv(packages)
    except Exception as exc:  # noqa: BLE001 - any failure means "not checked"
        logger.warning("Vulnerability check of custom MCP dependencies failed: %s", exc)
        result.update(status=STATUS_UNKNOWN, error=f"{type(exc).__name__}: {exc}"[:300])
        return result
    result.update(
        status=STATUS_VULNERABLE if findings else STATUS_CLEAN,
        vulnerabilities=findings,
    )
    return result


def summary(result: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Short form stored in the registry and the audit log (no long texts)."""
    result = result or {}
    return {
        "status": result.get("status") or STATUS_UNKNOWN,
        "scanned_at": result.get("scanned_at"),
        "packages": len(result.get("packages") or []),
        "ids": sorted({v["id"] for v in result.get("vulnerabilities") or []}),
        "malicious": sorted(
            {
                f"{v['package']}=={v['version']}"
                for v in result.get("vulnerabilities") or []
                if v.get("malicious")
            }
        ),
        "affected": sorted(
            {
                f"{v['package']}=={v['version']}"
                for v in result.get("vulnerabilities") or []
            }
        ),
    }
