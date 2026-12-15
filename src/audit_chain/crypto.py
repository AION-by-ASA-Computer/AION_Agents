"""Pure crypto of the tamper-evident audit chain (stdlib only, no AION imports).

Every audit event gets two values (see ``docs/security/audit-chain.md``):

- ``entry_hash = SHA256(canonical(event))``, where the canonical form also holds
  ``prev_hash`` (the previous event's ``entry_hash``). Changing, removing or
  reordering an event breaks every later hash: anyone can check this, no secret
  needed (the admin page "Verify" does it).
- ``signature = HMAC-SHA256(K[n-1], entry_hash)``, made with the chain key of
  the moment. After each event the key evolves, ``K[n] = SHA256(tag ‖ K[n-1])``,
  and the previous one is forgotten: whoever reads the server later holds only
  the current key and cannot re-sign past events (forward integrity, Schneier &
  Kelsey 1999). Whoever knows ``K0`` recomputes every key and checks every
  signature.

Pre-production choice: ``K0`` is kept on the server (``audit_chain_state``), so
the local verification also checks the signatures. The plan is to seal it with
AION's public key and drop the clear copy (``PLAN_audit_chain_and_mcp_risk.md``).

This module is also the independent verifier of the export bundle: it is copied
as ``verify_chain.py`` next to ``events.jsonl`` (``python verify_chain.py``), so it
must stay free of AION imports and use only the standard library.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import sys
from typing import Any, Dict, Iterable, Optional

# Version of the canonical form: bump it (and keep the old code path in
# ``canonical_bytes``) if the hashed fields ever change, never edit in place.
CHAIN_VERSION = 1

# ``prev_hash`` of the first event of the chain.
GENESIS_HASH = "0" * 64

# Domain separation of the key evolution: the evolved key is never equal to a
# plain SHA-256 of something an attacker could compute for another purpose.
_EVOLVE_TAG = b"aion-audit-chain/evolve/v1"

# Fields of an event covered by ``entry_hash`` (order is irrelevant: keys are sorted).
HASHED_FIELDS = (
    "seq",
    "prev_hash",
    "chain_version",
    "occurred_at",
    "tenant_id",
    "actor",
    "actor_user_id",
    "actor_roles",
    "client_ip",
    "user_agent",
    "operation",
    "resource_type",
    "resource_id",
    "payload",
    "trace_id",
)


def canonical_bytes(event: Dict[str, Any]) -> bytes:
    """Deterministic serialization of the hashed fields of ``event``.

    JSON with sorted keys, no whitespace, UTF-8 (non-ASCII kept as is). Missing
    fields count as ``null``. ``payload`` must be the decoded JSON value (dict,
    list, ...) or ``None``, never the stored string, so that the hash does not
    depend on how the database re-encodes it.
    """
    doc = {name: event.get(name) for name in HASHED_FIELDS}
    return json.dumps(
        doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def entry_hash(event: Dict[str, Any]) -> str:
    """SHA-256 (hex) of the canonical form; ``event["prev_hash"]`` links it to the chain."""
    return hashlib.sha256(canonical_bytes(event)).hexdigest()


def sign(key: bytes, entry_hash_hex: str) -> str:
    """HMAC-SHA256 (hex) of an entry hash with the chain key of the moment.

    HMAC rather than ``SHA256(key ‖ data)``, which is open to length extension.
    """
    return hmac.new(key, entry_hash_hex.encode("ascii"), hashlib.sha256).hexdigest()


def evolve(key: bytes) -> bytes:
    """Next chain key. One-way: the previous key cannot be derived from the result."""
    return hashlib.sha256(_EVOLVE_TAG + key).digest()


def key_at(k0: bytes, index: int) -> bytes:
    """Key ``K[index]`` derived from ``K0`` (``index`` evolutions). Used by verifiers."""
    key = k0
    for _ in range(index):
        key = evolve(key)
    return key


def signatures_equal(a: str, b: str) -> bool:
    """Constant-time comparison of two hex signatures."""
    return hmac.compare_digest(a.encode("ascii"), b.encode("ascii"))


def _broken(
    checked: int, seq: Optional[int], reason: str, detail: str
) -> Dict[str, Any]:
    """Result of a verification that found the first broken point."""
    return {
        "ok": False,
        "checked": checked,
        "first_broken_seq": seq,
        "reason": reason,
        "detail": detail,
    }


def verify_events(
    events: Iterable[Dict[str, Any]],
    *,
    k0: Optional[bytes] = None,
    head_seq: Optional[int] = None,
    head_hash: Optional[str] = None,
    current_key: Optional[str] = None,
) -> Dict[str, Any]:
    """Check a chain, events in ``seq`` order; stops at the first broken point.

    Each event carries the hashed fields plus ``entry_hash``, ``signature`` and
    ``key_index``. Checks, in order: no gap in ``seq`` (``missing_seq``),
    ``prev_hash`` equal to the previous ``entry_hash`` (``prev_mismatch``), the
    recomputed hash (``hash_mismatch``), the key index (``key_index_mismatch``),
    and, when ``k0`` is given, every signature (``signature_mismatch``). With the
    head of the chain (``head_seq``/``head_hash``) it also catches removed tail
    events (``head_mismatch``); with ``current_key`` a rewritten key
    (``key_mismatch``). Without ``k0`` only the hashes are checked: anyone with
    root on the server could have recomputed them (see the module docstring).
    """
    expected = 1
    prev = GENESIS_HASH
    key = k0
    checked = 0
    for ev in events:
        seq = ev.get("seq")
        if seq != expected:
            return _broken(
                checked,
                expected,
                "missing_seq",
                f"expected event {expected}, found {seq}",
            )
        if ev.get("prev_hash") != prev:
            return _broken(
                checked,
                seq,
                "prev_mismatch",
                "the link to the previous event does not match",
            )
        if entry_hash(ev) != ev.get("entry_hash"):
            return _broken(
                checked, seq, "hash_mismatch", "the content of the event was changed"
            )
        if ev.get("key_index") != seq - 1:
            return _broken(
                checked,
                seq,
                "key_index_mismatch",
                "the event was signed with the wrong key",
            )
        if key is not None:
            if not signatures_equal(
                sign(key, ev["entry_hash"]), str(ev.get("signature") or "")
            ):
                return _broken(
                    checked,
                    seq,
                    "signature_mismatch",
                    "the signature does not match the chain key",
                )
            key = evolve(key)
        prev = ev["entry_hash"]
        expected += 1
        checked += 1
    if head_seq is not None and (
        checked != head_seq or prev != (head_hash or GENESIS_HASH)
    ):
        return _broken(
            checked,
            checked + 1 if checked < head_seq else head_seq,
            "head_mismatch",
            f"the chain head says {head_seq} events, {checked} found",
        )
    if current_key is not None and key is not None and key.hex() != current_key:
        return _broken(
            checked,
            None,
            "key_mismatch",
            "the current chain key does not derive from K0",
        )
    return {
        "ok": True,
        "checked": checked,
        "first_broken_seq": None,
        "reason": None,
        "detail": None,
        "signatures_checked": key is not None,
    }


def main(argv: Optional[list] = None) -> int:
    """CLI of the export bundle: ``python verify_chain.py [--k0 HEX]``.

    Reads ``events.jsonl`` (one event per line, ``seq`` order) and ``head.json``
    from the current folder, prints the result as JSON, exits 0 when intact.
    """
    parser = argparse.ArgumentParser(description="Verify an exported AION audit chain.")
    parser.add_argument("--events", default="events.jsonl")
    parser.add_argument("--head", default="head.json")
    parser.add_argument("--k0", help="genesis key (hex) to check the signatures too")
    args = parser.parse_args(argv)
    with open(args.head, encoding="utf-8") as f:
        head = json.load(f)

    def _events():
        with open(args.events, encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    yield json.loads(line)

    result = verify_events(
        _events(),
        k0=bytes.fromhex(args.k0) if args.k0 else None,
        head_seq=head.get("head_seq"),
        head_hash=head.get("head_hash"),
    )
    print(json.dumps(result, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
