---
title: Speech engines of microphones and speakers
sidebar_position: 4
description: How each microphone or speaker chooses who turns its speech into text, and where recordings go.
---

# Speech engines of microphones and speakers

Every microphone uses one engine to turn speech into text, and every speaker one
to turn text into a voice. You choose it when you approve the device, and you
can change it later.

| Choice | What happens |
|---|---|
| **AION default** (preselected) | The engine set in **Settings → Audio**. Changes there apply to the device too. |
| **Another engine** | One row of the catalogue. |
| **The device's own** | The device recognises the speech, or speaks, by itself. Only text travels. Offered only if the device can do it. |

## The catalogue

**Settings → Audio → Other engines** lists the engines besides the default. You
can also add one from the device dialogs. Each has a name, a server address, an
access key (saved encrypted, never shown again), a model and a time limit.

Tick **People may choose it** to offer an engine to people for their own
devices. They see its name only and can never enter an address or a key.

**Try** records a sentence in your browser, sends it to that engine only, and
shows what it understood. The recording is not kept.

## Speakers

A speaker that can play sound gets the answer from its engine, sentence by
sentence. If the engine fails, the device says the rest with its own voice,
which sends the text nowhere new. See
[The server voice](talk.md#the-server-voice).

## Where a recording goes

A recording is sent only to the chosen engine. If that engine fails, the person
gets an error: AION does not try another one.

An engine that is deleted, switched off or no longer offered to people is
replaced by the default, and the device page says so. The same happens when the
administrator forbids phone recognition: the saved choice is kept, and device
views give `effective` (`{source, name}`, `source` being `server`, `service` or
`device`; `null` when nothing would work) next to `speech_engine`.

## The device's own recognition

The device listens and answers with text (`mic.transcribe`). No recording
reaches AION. The same consent and permission checks as for a recording apply,
and the text is treated as untrusted input.

On a phone this is the browser's speech recognition, which may send the voice to
the browser's maker (for example Apple or Google). Untick **Phones may
recognise speech themselves** on the Devices page to forbid it for people's own
devices.

## For node developers

- `mic.transcribe {seconds, language?}` answers `{text, seconds, capturedAt, language?}`.
  A device approved for `mic.record` may be asked to transcribe if it declares both.
- `GET /v1/devices/talk` says `transcription` for the node's microphone: `server`
  (upload the recording and send `mediaId`) or `device` (send `text`, at most 4000
  characters). Sending the other one answers `409 speech_engine_changed` with the
  current `transcription`: reload and ask the person to repeat.
- A microphone set to its own engine that no longer declares `mic.transcribe`
  answers `409 speech_engine_unsupported`. No recording is sent to the server instead.
- `POST /v1/me/devices/speech-engines/test?kind=stt|tts&engine=default|<id>` tries
  an engine. `stt`: the recording is the raw body, the answer `{ok, text}`. `tts`:
  empty body, the answer is the sound; `409 speech_engine_on_device` when the
  default is the device's own voice.

See [Talk to an agent](talk.md) and the [node API](protocol.md).
