---
title: Device protocol
sidebar_position: 2
description: The wire contract (ADL 1.0 draft) between a node and the AION backend.
---

# Device protocol

This reference is for developers who write a node. The protocol is called ADL (AION Device Link). A node is an [MCP](../integrations/mcp.md) **server** and AION is the **client**, over a WebSocket that the node opens. It uses stateless MCP `2026-07-28` JSON-RPC with the MCP Events extension in push mode.

## HTTP endpoints

The API base is never part of a pairing link, and a node must ignore one found there. A node uses `<link origin>/api` unless its installer gives another address, and refuses a pair response whose `apiBase` has a different origin. `apiBase` is the configured public URL, with its path prefix and no trailing slash.

A browser node on another origin must be listed in [`AION_CORS_ORIGINS`](../configuration/environment.md). `429` and `503` answers carry `Retry-After`.

JSON bodies are camelCase. Errors are `{"detail":{"code","message"}}`. Only node credentials work here; user tokens and API keys do not.

| Endpoint | Request | Response |
|---|---|---|
| `POST /v1/devices/pair` | `code`, `publicKey` (P-256 JWK), `nodeName`, `manifest` | `nodeId`, `status`, `confirmationCode`, `apiBase` |
| `POST /v1/devices/session/challenge` | `nodeId` | `nonce`, `expiresInSec` (60) |
| `POST /v1/devices/session` | `nodeId`, `nonce`, `signature` | `ticket`, `expiresInSec` (600) |
| `POST /v1/devices/media` | raw body; headers below | `mediaId`, `expiresAt` |
| `GET /v1/devices/media/{mediaId}` | node ticket | the sound for `speaker.play`, only for the node it was made for, for a few minutes |

The pairing link is `https://host/devices/pair#code=…`. A node stays pending until a person approves it by typing the `confirmationCode` the node shows. Only the pair response carries that number: AION never returns it to the approver, and five wrong attempts revoke the pending node. This follows contract draft 1.0-draft.5.

**Signature:** ECDSA P-256 / SHA-256 over the UTF-8 bytes `adl.v1\n<nodeId>\n<host>\n<nonce>`, sent as raw `r||s` in base64url without padding. `host` is the lowercase authority of the API base, with the port only if it is not the default.

**Media:** `Authorization: Bearer <ticket>`, `Content-Type`, `X-ADL-SHA256` (hex), `X-ADL-Target` (child id). Allowed: JPEG, PNG, WebP (5 MB), WAV, Ogg, WebM, MP4 (25 MB).

| Code | Status | Meaning |
|---|---|---|
| `invalid_pairing_code` | 400 | Unknown, expired or used code |
| `invalid_public_key`, `invalid_manifest` | 422 | Rejected pairing data |
| `unknown_node` / `pending_approval` / `revoked` | 404 / 409 / 410 | Node state |
| `invalid_nonce`, `invalid_signature`, `invalid_ticket` | 401 | Authentication |
| `unknown_target` / `target_not_approved` | 404 / 403 | `X-ADL-Target` |
| `media_too_large` / `media_type_not_allowed` / `hash_mismatch` | 413 / 415 / 400 | Upload checks |
| `request_cancelled` | 409 | The call this capture belongs to was cancelled; discard it |
| `rate_limited` | 429 | Slow down |
| `devices_disabled` | 503 | Feature off; retry with backoff |

## WebSocket

`GET /v1/devices/connect` with `Sec-WebSocket-Protocol: adl.v1, adl.ticket.<ticket>`; the server selects `adl.v1`. Text frames carry one JSON-RPC message of at most 256 KiB, binary frames at most 64 KiB.

When a call is given up (the person pressed Stop, the client went away, a job was cancelled or the call timed out) the server sends `notifications/cancelled` with its `requestId`. The node stops the capture, closes an open consent prompt and sends no result or upload.

| Close code | Meaning |
|---|---|
| `1009`, or `4009` from a browser node | Frame too large |
| `4401` | Bad or expired ticket |
| `4403` | Revoked |
| `4409` | Replaced by a newer connection: do not reconnect automatically |
| `4429` | Too many messages or connections |
| `4503` | Feature off |

After connecting, the server sends `server/discover`, `tools/list`, `events/list` and one `events/stream` per subscribed event. `events/stream` is long-lived: no response is sent while it is open. A node that ends one sends `notifications/events/terminated` and then the response; a refused subscription is answered at once with an error. When devices or tools change, the node sends `notifications/com.aion-asa/device_changed`.

### Phones through AION Node

`POST /v1/devices/session` answers `nodePath`: `"/node"` moves the phone's base to
that path on the same origin, with the same key; `null` moves it back to its direct
base. The phone reads it at every session, moves to `/node` only after signing in
there, and asks the direct address when `/node` does not answer (network error,
`404`, `502`, `503`, `504`). Only the value `/node` is followed. After a failure of
`/node`, sign-in or WebSocket, the phone leaves it alone for one minute, doubling
up to fifteen.

On the `/node` path only, while the phone may send, the camera it watches with
declares `"com.aion-asa/frames": {"maxWidth": 640, "maxFps": 5}`. The relay opens
pictures with `com.aion-asa/frames.open {target, fps, maxWidth}`, answered with a
`streamId`, and ends them with `com.aion-asa/frames.close {target, streamId}`.
Each picture is a binary frame: the 16-byte header of audio frames, type `3`, the
stream id, a sequence from 0, milliseconds since the stream opened, then one
JPEG, at most 256 KiB in all. A phone that stops by itself sends the notification
`com.aion-asa/frames.closed {streamId}`. The relay also asks
`com.aion-asa/media.ticket` for the phone's ticket, to upload the picture that
caused an event. A phone connected directly refuses both with `permission_denied`.

## Manifest

`server/discover` returns `capabilities.extensions["com.aion-asa/device"]`:

```json
{
  "adlVersion": "1.0",
  "revision": 1,
  "class": "node",
  "platform": "linux",
  "software": { "name": "example-node", "version": "0.1.0" },
  "limits": { "maxConcurrentCalls": 4 },
  "children": [
    {
      "id": "cam-1", "class": "camera", "label": "Front door",
      "bus": "usb", "stableId": "serial", "state": "online", "indicator": "none", "facing": "back",
      "capabilities": { "camera.snapshot": {} },
      "events": ["vision.person_entered"]
    }
  ]
}
```

A camera or microphone of a personal node may declare `"unattended": true`: whoever is at the device allows captures without a question until it is withdrawn. Only the literal `true` counts, and it is ignored for company nodes. To set or withdraw it, send a manifest with or without the field (`notifications/com.aion-asa/device_changed`): no reconnection or new approval is needed. The server then sends `granted` where it would have sent `ask`; the node still asks unless its own mode and switch allow otherwise.

A camera of a phone may declare `facing`: `front` (towards the person holding it) or `back`. For nodes paired before it, the child ids `camera-front` and `camera-back` are read the same way.

## Tools and events

`camera.burst` takes `seconds` and `count` (2 to 16) and `maxWidth`, uploads that many pictures spread over the time, first at 0 and last at the end, and answers `{frames: [{mediaId, offsetMs}], seconds, capturedAt, partial?}`. One consent covers the burst, and the person can stop it: with at least two pictures the answer has `partial: true`, with fewer it is an error. After `notifications/cancelled` nothing more is uploaded. A camera result may carry `warning: "picture_black"`.

A node refuses a call to a camera or microphone the person switched off with `unknown_target`, and the agent is told in words.

Every tool call and subscription names a child with `target`. Every tool call carries `_meta["com.aion-asa/consent"]`, `granted` or `ask`; with `ask` the node must ask the person on the device, and it treats a missing value as `ask`. `actuator.set` is reserved and never called. Refusals are JSON-RPC errors with `data.adlCode` (`permission_denied`, `user_declined`, `capability_busy`, `not_in_foreground`, `privacy_mode`, `low_battery`, …).

Events arrive as `notifications/events/event` with `eventId`, `name`, `timestamp`, `cursor`, `data.target` and the subscription id in `_meta`. They must be transitions, not repeated states. Duplicates (same node, target, name and `eventId`) are ignored. AION saves the `cursor` of `active`, `heartbeat` and event notifications and sends it with the next subscription, so buffered events are replayed; a `null` cursor starts from now.

Binary audio frames are not consumed yet, and `audio.open` is not called.

## Fields for triggers (draft.10)

- A child may declare `detects`: up to 8 models, `{"model", "title", "kind": "object"|"pose"|"gesture"|"sound",
  "labels", "custom"}`, at most 200 labels matching `[a-z0-9_]{1,40}`. Titles are untrusted text. Invalid entries are
  ignored. `available: [{"kind", "reason": "model_not_installed"}]` says what a model would add.
- `events/stream` of `vision.object_detected` carries `labels` and, when all rules agree, `model`: the union of what the
  [triggers](triggers.md) on that device ask. Without such a rule the event is not subscribed. Changed arguments close
  the stream and open it again from the saved cursor.
- Events read by triggers: `vision.motion` `{state}`, `vision.person_entered`/`_left` `{count, confidence}`,
  `vision.object_detected` `{label, confidence, model}`, `vision.pose` `{state, phase}`, `vision.gesture` `{label}`,
  `audio.sound_detected` `{label}`, `sensor.threshold` `{sensor, state}`, `input.button` `{gesture}`.
