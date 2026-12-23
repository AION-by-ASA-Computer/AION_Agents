---
title: Voice for spoken answers (text to speech)
sidebar_position: 8
description: Choose the voice that reads answers aloud on phones and speakers, on a server of your own.
---

# Voice for spoken answers (text to speech)

This page is for administrators. It sets the integrated voice. A speaker uses it when its port asks for
it; each port may also use the device's own voice (the default) or a remote one. See
[Speech engines](../devices/speech-engines.md).

In the admin panel open **Settings → Audio → From text to voice**:

| Choice | What happens |
|---|---|
| **Voice of the device** (default) | The phone or speaker reads the text itself. Nothing to set up; the quality depends on the device |
| **Voice server** | AION sends the text to your speech service and the device plays the sound |

AION ships no speech model and names no default service. A voice server must offer the OpenAI-compatible
`POST {base}/audio/speech` and return WAV (16-bit PCM) or MP3. A gateway may offer transcription and
not speech: the test then says that the service has no voice engine.

## Fields

| Field | Variable | Notes |
|---|---|---|
| Service URL | `AION_TTS_BASE_URL` | Base address, for example `http://voice.internal:8005/v1` |
| API key | `AION_TTS_API_KEY` | Optional. Write-only: it is never shown again. Changing the address drops the saved key |
| Voice model | `AION_TTS_MODEL` | |
| Voice | `AION_TTS_VOICE` | Free text; suggestions appear if the service lists its voices at `GET {base}/audio/voices` |
| Speed | `AION_TTS_SPEED` | Sent only when set |
| Language | `AION_TTS_LANGUAGE` | Sent only when set |
| Style instructions | `AION_TTS_INSTRUCTIONS` | Sent only when set |
| Timeout (s) | `AION_TTS_TIMEOUT` | For one sentence, default 30 |

`AION_TTS_MODE` is `device` or `remote`. Saving applies at once, without a restart. **Try the voice** plays
a sentence in your browser with the values in the form, saved or not.

The same values are available to automation at `GET` and `PUT /admin/tts/settings`; `POST /admin/tts/test`
returns the sound.

## When the voice server fails

The device's own voice says what is left, without repeating what was already heard. The Devices page shows
a warning in **Requirements** until a sentence succeeds or the settings are saved, and the company port
**Test** says which voice was used. The service log records the reason, never the text.

The text of an answer leaves AION only towards the address you set.
