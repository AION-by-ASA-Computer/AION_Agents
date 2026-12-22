---
title: Voice for spoken answers (text to speech)
sidebar_position: 8
description: Choose the voice that reads answers aloud, integrated in AION or on a server of your own.
---

# Voice for spoken answers (text to speech)

This page is for administrators. It sets the integrated voice. A speaker uses it when its port asks for
it; each port may also use the device's own voice (the default) or a remote one. See
[Speech engines](../devices/speech-engines.md).

In the admin panel open **Settings → Audio → From text to voice**:

| Choice | `AION_TTS_MODE` | What happens |
|---|---|---|
| **Voice server** | `remote` | AION sends the text to your speech service and the device plays the sound |
| **Integrated voice** | `local` | AION makes the sound itself, on the processor of its server. The text stays there |
| **Off** (default) | `off` | Phones and speakers read the text with their own voice. Chat messages have no **Listen** button |

`device`, the former name of `off`, is still accepted. Saving applies at once, without a restart.

## Integrated voice

It is [Kyutai Pocket TTS](https://github.com/kyutai-labs/pocket-tts), about 100 million parameters, running on CPU.

No model is included. Choose a language and press **Download**: the files are saved in
`<AION_DATA_DIR>/models/pocket-tts` and survive updates. They come from
[`kyutai/pocket-tts-without-voice-cloning`](https://huggingface.co/kyutai/pocket-tts-without-voice-cloning)
on Hugging Face, which needs no account; the server must be able to reach it for the download only.

| Language | Voice | Download |
|---|---|---|
| Italian | `giovanni` | 223 MB |
| English | `alba` | 226 MB |
| French | `estelle` | 227 MB |
| German | `juergen` | 225 MB |
| Spanish | `lola` | 225 MB |

`AION_TTS_LOCAL_MODEL` (`italian`, `english`, ...) is the language used when none is asked for. A request in
another downloaded language uses that language.

**Licences.** The library is MIT. The model and voice files are licensed
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/): keep the attribution "Pocket TTS by Kyutai" if you
redistribute them or their output where the licence asks for it. Kyutai forbids using the model to imitate
people without their consent or to deceive. AION offers only the voices above; some other voices of the
catalogue are non-commercial and are never downloaded. The source recording of the German voice has no licence
statement of its own: it is covered by the CC BY 4.0 licence of the files Kyutai publishes.

**Installation.** The library is optional (`requirements-tts.txt`). The Docker image includes it with the CPU
build of PyTorch (about 150 to 200 MB to download, several hundred MB once installed, x86_64 and arm64);
`--build-arg TTS_LOCAL=0` leaves it out. Outside Docker:

```bash
pip install torch --index-url https://download.pytorch.org/whl/cpu
```

```bash
pip install -r requirements-tts.txt
```

(On macOS and Windows the first command is not needed.)

Sentences are made one at a time, with a short queue. The integrated voice ignores the voice, speed and style
fields below, which belong to a voice server.

## Listen button in chat

With the integrated voice or a voice server, chat messages of the agent can be read aloud:

| Request | Answer |
|---|---|
| `GET /v1/speech` | `{"available": true}` |
| `POST /v1/speech/messages/{message_id}` | `{"pieces": n}` |
| `GET /v1/speech/messages/{message_id}/{i}` | The sound of piece `i`, from 0 (WAV or MP3, `Cache-Control: private, no-store`) |

Only the owner of the chat can ask, by message id: there is no way to send free text. Reasoning, code blocks,
tables and links are not read, and at most 6000 characters of an answer. Per person and minute: 20 messages
started, 120 pieces.

## Voice server

The service must offer the OpenAI-compatible `POST {base}/audio/speech` and return WAV (16-bit PCM) or MP3.
AION names no default service. A gateway may offer transcription and not speech: the test then says that the
service has no voice engine.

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

**Try the voice** plays
a sentence in your browser with the values in the form, saved or not.

The same values are available to automation at `GET` and `PUT /admin/tts/settings`; `POST /admin/tts/test`
returns the sound.
`GET /admin/tts/local-models` lists the integrated models with size and licence, and
`POST /admin/tts/local-models/{name}/download` downloads one.

## When the voice server fails

The device's own voice says what is left, without repeating what was already heard. The Devices page shows
a warning in **Requirements** until a sentence succeeds or the settings are saved, and the company port
**Test** says which voice was used. The service log records the reason, never the text.

With a voice server, the text of an answer leaves AION only towards the address you set.
