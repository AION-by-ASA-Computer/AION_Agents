"""Sealed envelope of the audit chain's genesis key ``K0``.

Every installation generates its own random ``K0`` when its chain starts. ``K0``
is encrypted ("sealed") with AION's **public** key, shipped with the code in
``keys/aion_audit_key.pub``, and the clear copy is deleted: the server keeps only
the envelope, which nobody but the holder of AION's **private** key can open.
One AION key pair serves every installation; AION keeps no per-installation keys.
When a verification is needed (dispute, audit), AION opens the envelope found in
the chain export with ``scripts/aion_audit_unseal.py`` and checks every signature.

Key format: an OpenSSH RSA public key (``ssh-keygen -t rsa -b 4096``), at least
3072 bits. RSA because the envelope needs encryption: Ed25519 keys only sign.
Envelope: ``RSA-OAEP`` with SHA-256 (``K0`` is 32 bytes, well under the limit),
stored as JSON ``{"v", "alg", "key_id", "ct"}``. ``key_id`` is the key's SHA-256
fingerprint in the format printed by ``ssh-keygen -lf`` (``SHA256:...``), so a
key rotation keeps old envelopes attributable to the old key.

Without the key file (development checkouts before the key is added) the chain
keeps ``K0`` in clear and logs a warning; ``seal_pending_genesis`` in ``store``
seals it at the next start once the key is present.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger("aion.audit_chain.sealing")

# Public key shipped with the code (``src/`` is copied into the backend image).
PUBLIC_KEY_FILE = Path(__file__).resolve().parent / "keys" / "aion_audit_key.pub"

ENVELOPE_VERSION = 1
ENVELOPE_ALG = "RSA-OAEP-SHA256"
MIN_RSA_BITS = 3072


class SealingError(RuntimeError):
    """The public key is unusable or an envelope cannot be opened."""


def key_id_for(public_key_line: str) -> str:
    """``SHA256:<base64>`` fingerprint of an OpenSSH public key line (as ``ssh-keygen -lf``)."""
    parts = public_key_line.strip().split()
    if len(parts) < 2:
        raise SealingError("not an OpenSSH public key line")
    blob = base64.b64decode(parts[1])
    return "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode(
        "ascii"
    ).rstrip("=")


def _load_public(text: str):
    """Parse and check an OpenSSH RSA public key (>= ``MIN_RSA_BITS``)."""
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.hazmat.primitives.serialization import load_ssh_public_key

    try:
        key = load_ssh_public_key(text.strip().encode("ascii"))
    except Exception as exc:
        raise SealingError(f"invalid public key: {exc}") from exc
    if not isinstance(key, rsa.RSAPublicKey):
        raise SealingError(
            "the audit key must be RSA (ssh-keygen -t rsa -b 4096): Ed25519 keys cannot encrypt"
        )
    if key.key_size < MIN_RSA_BITS:
        raise SealingError(
            f"the audit key must have at least {MIN_RSA_BITS} bits, it has {key.key_size}"
        )
    return key


@lru_cache(maxsize=1)
def _shipped_key() -> Optional[Tuple[Any, str]]:
    """(public key, key_id) of the shipped key file, or None when the file is absent."""
    if not PUBLIC_KEY_FILE.is_file():
        return None
    text = PUBLIC_KEY_FILE.read_text(encoding="ascii")
    return _load_public(text), key_id_for(text)


def public_key() -> Optional[Tuple[Any, str]]:
    """AION's audit public key and its id, or None if not shipped (dev checkouts).

    A present but invalid file raises ``SealingError``: shipping a wrong key must
    not silently fall back to keeping ``K0`` in clear.
    """
    return _shipped_key()


def seal(k0: bytes, key: Optional[Tuple[Any, str]] = None) -> Dict[str, Any]:
    """Encrypt ``K0`` with AION's public key; returns the envelope dict."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding

    key = key or public_key()
    if key is None:
        raise SealingError("no AION audit public key shipped")
    pub, kid = key
    ct = pub.encrypt(
        k0,
        padding.OAEP(
            mgf=padding.MGF1(algorithm=hashes.SHA256()),
            algorithm=hashes.SHA256(),
            label=None,
        ),
    )
    return {
        "v": ENVELOPE_VERSION,
        "alg": ENVELOPE_ALG,
        "key_id": kid,
        "ct": base64.b64encode(ct).decode("ascii"),
    }


def envelope_json(envelope: Dict[str, Any]) -> str:
    """Stored form of an envelope (``audit_chain_state.genesis_sealed``)."""
    return json.dumps(envelope, sort_keys=True, separators=(",", ":"))


def unseal(
    envelope: Dict[str, Any], private_key_pem: bytes, passphrase: Optional[bytes]
) -> bytes:
    """Open an envelope with AION's private key (OpenSSH or PEM format); returns ``K0``.

    Used only by AION's internal tool (``scripts/aion_audit_unseal.py``); the
    private key never reaches a customer installation.
    """
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding, rsa

    if envelope.get("v") != ENVELOPE_VERSION or envelope.get("alg") != ENVELOPE_ALG:
        raise SealingError(
            f"unsupported envelope {envelope.get('v')}/{envelope.get('alg')}"
        )
    try:
        if private_key_pem.lstrip().startswith(b"-----BEGIN OPENSSH PRIVATE KEY-----"):
            priv = serialization.load_ssh_private_key(
                private_key_pem, password=passphrase
            )
        else:
            priv = serialization.load_pem_private_key(
                private_key_pem, password=passphrase
            )
    except Exception as exc:
        raise SealingError(
            f"cannot load the private key (wrong passphrase?): {exc}"
        ) from exc
    if not isinstance(priv, rsa.RSAPrivateKey):
        raise SealingError("the private key is not RSA")
    pub_line = (
        priv.public_key()
        .public_bytes(
            serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH
        )
        .decode("ascii")
    )
    if key_id_for(pub_line) != envelope.get("key_id"):
        raise SealingError(
            f"this private key ({key_id_for(pub_line)}) did not seal the envelope ({envelope.get('key_id')})"
        )
    try:
        return priv.decrypt(
            base64.b64decode(envelope["ct"]),
            padding.OAEP(
                mgf=padding.MGF1(algorithm=hashes.SHA256()),
                algorithm=hashes.SHA256(),
                label=None,
            ),
        )
    except Exception as exc:
        raise SealingError(f"the envelope cannot be opened: {exc}") from exc
