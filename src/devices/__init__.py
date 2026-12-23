"""Device gateway: the physical senses of AION agents.

A *Node* (phone page, AION Node daemon) runs next to devices and opens one
outbound WebSocket to this backend; the Node is an MCP server and the backend is
the MCP client (protocol: ADL, ``docs/devices/protocol.md``). This package owns
pairing, the registry, the live connections, media and consent. Agents reach
devices only through the native tool group ``devices``
(``src/runtime/native_tools/device_tools.py``). The backend runs with one
worker, so no inference or audio/video decoding happens here beyond re-encoding
single pictures.
"""
