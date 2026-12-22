---
title: Talk to the agent from a paired phone
sidebar_position: 5
description: Endpoints a personal node uses to send a spoken request and read the answer.
---

# Talk to the agent from a paired phone

A person holds a button on their paired phone, speaks, and hears the answer. The phone (a personal
node) uploads the recording, asks for a turn and polls until it ends. The turn runs
as the owner of the node, in a normal conversation that appears in the owner's sidebar.

## Authentication

The same node ticket as media upload (`Authorization: Bearer adlt_...`). Chat logins and API keys are
refused. A ticket lives ten minutes: on `401 invalid_ticket` the node opens a new session and goes on;
a turn belongs to the node, not to the ticket.

## What a node needs

- Devices enabled, and the node personal and approved.
- The owner has the chat feature `devices` and may use the agent.
- A microphone of **this** node, with `mic.record` granted, connected by the owner to a microphone
  [port](overview.md#ports) of the agent that each person connects themselves. Personal microphones must
  be among the kinds people may connect.
- A [speech engine](speech-engines.md) that is ready now, as set on that agent's microphone port. A
  request never starts a model download.

All of it is checked when the turn starts and again every second while it runs: revoking the node,
removing a permission, changing or removing the port, or forbidding personal microphones stops the turn.

## Endpoints

| Method and path | Body | Answer |
|---|---|---|
| `GET /v1/devices/talk` | | `{available, reason?, agents: [{slug, name, available, transcription, reason?}]}` |
| `POST /v1/devices/talk` | `{agent, mediaId or text, conversationId?}` | `202 {turnId, conversationId}` |
| `GET /v1/devices/talk/{turnId}` | | `{state, transcript?, text?, error?: {code}, speech?, speechState?, speechRest?}` |
| `POST /v1/devices/talk/{turnId}/stop` | | same as `GET` |

Each agent says what to send: `text` when its `transcription` is `device` (the phone recognised the
speech itself), `mediaId` when it is `server`. An agent's `reason` is `transcription_unavailable` or
`speech_engine_unsupported`. The top-level `available` is false only when talking does not work at all
(`reason` `disabled`, or that of the agents). See [Speech engines](speech-engines.md).

`mediaId` is an audio recording (`audio/wav`, `audio/ogg` or `audio/webm`, at most 60 seconds) this node
uploaded for that microphone. The upload carries the header `X-ADL-Purpose: talk`, which the node sets on
spoken requests only. Such a recording can be used by this endpoint alone, and is accepted even right
after a stopped turn; without the header, an upload that may be the late capture of a stopped call is
refused with `409 request_cancelled`. It is used once and deleted after transcription. The language is the remote engine's, otherwise `AION_STT_LANGUAGE` (default `it`; `auto` detects it, which is unreliable on short recordings).

`state` is `transcribing`, `running`, `done` or `error`. Poll about once a second. A finished turn can be
read for ten minutes; turns are kept in memory and do not survive a restart.

`conversationId` continues a conversation only if this node started it, for the same owner and agent.
Otherwise the answer carries a new one. A new conversation is created once the recording has been
transcribed, so a failed recording leaves none behind.

One turn at a time per node.

## The server voice

When the agent has a speaker port connected to this node that can play sound (`speaker.play`), and its
[engine](speech-engines.md) is a remote voice, or the integrated one while a
[voice server](../configuration/text-to-speech.md) is set, the finished turn also carries:

| Field | Meaning |
|---|---|
| `speech` | `[{seq, mediaPath, text}]`, appended to as sentences are made. `seq` starts at 0 without gaps; `text` is the cleaned sentence, for the phone's voice if that sound cannot be played |
| `speechState` | `pending`, `done` or `failed`. Keep polling while `pending`; it ends within three minutes (`failed` beyond that). After a backend restart the turn is gone (`404 turn_not_found`): stop polling |
| `speechRest` | Only with `failed`: what follows the last item, for the phone's own voice |

`state` and `text` are unchanged. Without these fields the phone speaks `text` itself. Stopping the turn or
starting a new one ends the sounds (`done`, no rest, no new items). The spoken text is cleaned of
formatting, links, code and emoji and cut at 1000 characters.

A `mediaPath` is relative to the API base and is fetched with the node ticket
(`GET /v1/devices/media/{mediaId}`, `audio/wav` or `audio/mpeg`). Only that node can read it, for a few
minutes; anything else answers `404 media_not_found`. The sounds are held in memory and never stored.

## Codes

Refused requests (`{"detail": {"code", "message"}}`):

| Status | Code |
|---|---|
| 401 | `invalid_ticket` |
| 403 | `personal_device_required`, `personal_devices_disabled`, `feature_not_allowed`, `agent_not_available` |
| 404 | `media_not_found`, `turn_not_found` |
| 409 | `capability_busy`, `speech_engine_changed`, `speech_engine_unsupported` |
| 415 | `media_type_not_allowed` |
| 429 | `rate_limited` |
| 503 | `devices_disabled`, `transcription_unavailable` |

Turns that end in `error`: `no_speech`, `recording_too_long`, `transcription_failed`, `turn_failed`,
`stopped`, `timeout` (ten minutes), `interrupted` (backend shutting down), or one of the refusal codes
above if a right was removed while the turn ran.

## How the turn behaves

- The message source is `device_voice`. The stored user message is the transcript; the model is also
  told that it was spoken, may contain recognition errors, and that the answer is read aloud.
- The person is present at the phone, so capture that asks for consent is possible on **devices of that
  node only**. Devices of other nodes follow the rules of unattended turns.
- The turn never uses plan mode.
- A request for approval that only chat can show (for example a connector confirmation) cannot be
  answered from the phone; it is visible in the conversation in chat.

## Audit and privacy

Each turn writes one `device.talk` audit event with the node, agent, conversation and turn ids. Neither
the transcript nor the answer is written to the audit log or to the service log, and the recording is not
kept.
