#!/usr/bin/env python3
"""AION internal tool: open the sealed genesis key of an audit chain export and verify it.

For AION staff only, together with AION's audit private key (never shipped to a
customer). A customer's admin exports the activity log (admin-ui → Registro
attività → Esporta); the zip holds the events, the head and, in ``head.json``,
the genesis key ``K0`` sealed with AION's public key. This script:

1. loads AION's private key (OpenSSH format from ``ssh-keygen``, or PEM), asking
   for its passphrase;
2. opens the envelope (checks that it was sealed with this very key);
3. verifies the whole chain **with signatures**: an event changed or deleted and
   the chain recomputed by somebody without the old keys shows up as
   ``signature_mismatch``.

Usage (from the repository root)::

    python scripts/aion_audit_unseal.py aion-audit-chain-<date>.zip --private-key ~/keys/aion_audit_key

Exit code 0 = chain intact with valid signatures. ``--print-k0`` also prints
``K0`` (hex) for ``python verify_chain.py --k0 <hex>`` inside the export.
See docs/security/audit-chain.md.
"""

from __future__ import annotations

import argparse
import getpass
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.audit_chain import crypto, sealing  # noqa: E402


def main(argv=None) -> int:
    """Parse arguments, open the envelope, verify the chain, print the result as JSON."""
    parser = argparse.ArgumentParser(description="Open and verify an AION audit chain export.")
    parser.add_argument("export", type=Path, help="zip downloaded from Registro attività → Esporta")
    parser.add_argument("--private-key", type=Path, required=True, help="AION audit private key file")
    parser.add_argument("--print-k0", action="store_true", help="also print the genesis key (hex)")
    args = parser.parse_args(argv)

    with zipfile.ZipFile(args.export) as zf:
        head = json.loads(zf.read("head.json"))
        events = [json.loads(line) for line in zf.read("events.jsonl").decode("utf-8").splitlines() if line.strip()]

    envelope = head.get("genesis_sealed")
    if not envelope:
        print(json.dumps({"ok": False, "reason": "no_envelope", "detail": "the export has no sealed genesis key"}))
        return 2

    pem = args.private_key.read_bytes()
    passphrase = getpass.getpass("Passphrase of the AION audit key (empty if none): ").encode("utf-8") or None
    try:
        k0 = sealing.unseal(envelope, pem, passphrase)
    except sealing.SealingError as exc:
        print(json.dumps({"ok": False, "reason": "unseal_failed", "detail": str(exc)}))
        return 2

    result = crypto.verify_events(
        events,
        k0=k0,
        head_seq=head.get("head_seq"),
        head_hash=head.get("head_hash"),
    )
    result["key_id"] = envelope.get("key_id")
    result["head_seq"] = head.get("head_seq")
    result["exported_at"] = head.get("exported_at")
    if args.print_k0:
        result["k0"] = k0.hex()
    print(json.dumps(result, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
