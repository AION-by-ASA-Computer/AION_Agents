---
title: Speech engines of microphones and speakers
sidebar_position: 4
description: How each agent port chooses who turns speech into text and text into voice, and where recordings go.
---

# Speech engines of microphones and speakers

Every microphone and speaker [port](overview.md#ports) of an agent has a speech
engine. You set it in **Agents → the agent → Devices**, when you add the port or
when you edit it. Two agents may use the same phone with different engines.

| Microphone | Speaker | What happens |
|---|---|---|
| **Integrated STT** (default) | **Integrated TTS** | The engine set in **Settings → Audio**. Disabled in the form until it is set up there. |
| **Device STT** | **Device TTS** (default) | The device recognises the speech, or speaks, by itself. Only text travels. |
| **Remote STT** | **Remote TTS** | A speech service on an OpenAI-compatible endpoint, whose fields open in the form. |

For a company port, **Device** is offered only if the connected device can do
it. For a port each person connects, it works if their device supports it.

**Try** runs the values in the form, saved or not: a speaker says a sentence,
a microphone records one and shows what was understood. Nothing is kept.

## Who can set it

Changing an engine needs both the **Devices** and the **Agents** permission for
that agent. People cannot set it: their own private agents offer the integrated
and device engines only, and never an address or a key.

## A voice for each agent

A speaker port set to the integrated voice may name one of its
[voices](../configuration/text-to-speech.md#voices), so two agents can sound different; otherwise it uses the one
in Settings. Saving or trying it downloads the voice file if needed. People can pick only voices already on the
server.

## The remote service

Address, access key, model, language and time limit; for a speaker also voice
and speed. The key is saved encrypted and never shown again. Changing the
address removes the saved key, and choosing another engine removes the whole
service. Deleting the port deletes its settings.

## Where a recording goes

A recording is sent only to the port's engine. If that engine fails, the person
gets an error: AION does not try another one.

## Speakers

A speaker that can play sound gets the answer from the integrated or remote
voice, sentence by sentence. If that fails, the device says the rest with its
own voice, which sends the text nowhere new. A speaker that can only play
sound, and has no voice of its own, uses the integrated voice. See
[The server voice](talk.md#the-server-voice).

## The device's own recognition

The device listens and answers with text (`mic.transcribe`). No recording
reaches AION. The same consent and permission checks as for a recording apply,
and the text is treated as untrusted input.

On a phone this is the browser's speech recognition, which may send the voice to
the browser's maker (for example Apple or Google). The form says so next to the
choice.

## For developers

- A port carries `speech`: `{mode: "integrated"|"device"|"remote", base_url, model,
  voice, speed, language, timeout, has_key}`, `null` for other kinds. Writing takes
  the same fields plus `api_key` (absent keeps it, `""` removes it); leaving
  `speech` out keeps the choice. With `mode: "integrated"` a speaker may send `voice`. User-facing APIs return
  `{mode}` only.
- `POST /admin/devices/ports/{agent}/speech-test` with `{kind, port?, speech,
  text?, audio?}` (`audio`: base64, at most 15 seconds) tries the values. With a
  port name and no `api_key`, the saved key is used only if the address is
  unchanged.
- `mic.transcribe {seconds, language?}` answers `{text, seconds, capturedAt, language?}`.
  A device approved for `mic.record` may be asked to transcribe if it declares both.
- `GET /v1/devices/talk` says `transcription` for each agent: `server` (upload
  the recording and send `mediaId`) or `device` (send `text`, at most 4000
  characters). Sending the other one answers `409 speech_engine_changed` with the
  current `transcription`: reload and ask the person to repeat.
- A microphone set to the device engine that does not declare `mic.transcribe`
  answers `409 speech_engine_unsupported`. No recording is sent to the server instead.

See [Talk to an agent](talk.md) and the [node API](protocol.md).
