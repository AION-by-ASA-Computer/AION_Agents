"""ADL framing: size limits, text frames (JSON-RPC), binary frames and the
bytes a Node signs to open a session.

Used by ``gateway.py`` and ``pairing.py``; the test vectors of the protocol are
checked in ``src/test/test_devices_protocol.py``.
"""

from __future__ import annotations

import json
import struct
from dataclasses import dataclass
from typing import Any, Dict

# Larger frames are a protocol violation and close the socket with 1009.
MAX_TEXT_BYTES = 256 * 1024
MAX_BINARY_BYTES = 64 * 1024

SUBPROTOCOL = "adl.v1"
TICKET_SUBPROTOCOL_PREFIX = "adl.ticket."

# WebSocket close codes of the protocol.
CLOSE_TOO_BIG = 1009
CLOSE_BAD_TICKET = 4401
CLOSE_REVOKED = 4403
CLOSE_REPLACED = 4409
CLOSE_RATE_LIMITED = 4429
CLOSE_MAINTENANCE = 4503

# version, type, flags, streamId, sequence, milliseconds since stream start.
_HEADER = struct.Struct(">BBHIII")
BINARY_VERSION = 1


@dataclass(frozen=True)
class BinaryFrame:
    """One audio packet (type 1 Opus, 2 PCM16LE mono)."""

    type: int
    flags: int
    stream_id: int
    sequence: int
    timestamp_ms: int
    payload: bytes

    def encode(self) -> bytes:
        return (
            _HEADER.pack(
                BINARY_VERSION,
                self.type,
                self.flags,
                self.stream_id,
                self.sequence,
                self.timestamp_ms,
            )
            + self.payload
        )


def decode_binary(data: bytes) -> BinaryFrame | None:
    """Parse a binary frame; ``None`` (drop it) for unknown versions or short data."""
    if len(data) < _HEADER.size:
        return None
    version, kind, flags, stream_id, seq, ts = _HEADER.unpack_from(data)
    if version != BINARY_VERSION:
        return None
    return BinaryFrame(kind, flags, stream_id, seq, ts, data[_HEADER.size :])


def parse_message(text: str) -> Dict[str, Any] | None:
    """One JSON-RPC 2.0 object, or ``None`` for anything else (ignored)."""
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or data.get("jsonrpc") != "2.0":
        return None
    return data


def signing_input(node_id: str, host: str, nonce: str) -> bytes:
    """Bytes a Node signs for ``POST /v1/devices/session``.

    ``host`` comes from the gateway's configured public URL, never from the
    request, so a signature made for another server does not verify here.
    """
    return f"adl.v1\n{node_id}\n{host}\n{nonce}".encode("utf-8")
