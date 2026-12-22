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

No model is included. Choose a language and size and press **Download**: the files are saved in
`<AION_DATA_DIR>/models/pocket-tts` and survive updates. They come from
[`kyutai/pocket-tts-without-voice-cloning`](https://huggingface.co/kyutai/pocket-tts-without-voice-cloning)
on Hugging Face, which needs no account; the server must be able to reach it for downloads only.

| Language | Fast | High quality | Default voice |
|---|---|---|---|
| Italian | `italian`, about 225 MB | `italian_24l`, about 690 MB | `giovanni` |
| English | `english`, about 225 MB | `english_24l`, about 1.3 GB | `alba` |
| French | `french`, about 225 MB | `french_24l`, about 700 MB | `estelle` |
| German | `german`, about 225 MB | `german_24l`, about 700 MB | `juergen` |
| Spanish | `spanish`, about 225 MB | `spanish_24l`, about 690 MB | `lola` |

The high quality models sound better and are slower: choose one only if the server is fast enough. After
**Try the voice** the page shows how many seconds of sound the server makes per second; below 1, answers are
heard with pauses.

`AION_TTS_LOCAL_MODEL` is the model used when no language is asked for. A request in another language uses a
downloaded model of that language, of the same size if there is one.

### Voices

Any voice below works with any model; a voice of another language may have an accent. `AION_TTS_LOCAL_VOICE`
sets it (empty: the model's default), and a speaker port with the integrated voice may name its own. A voice
file (4 to 8 MB with a fast model, 15 to 31 MB with a high quality one) is downloaded when an administrator
tries or saves it, once for each model. The chosen voice is used for the language of the configured model;
other languages keep their default voice. Private agents can pick only voices already on the server.

| Voice | Language | Recording | Licence |
|---|---|---|---|
| `alba` | English | Alba MacKenna | CC BY 4.0 |
| `anna`, `azelma`, `charles`, `eponine`, `eve`, `fantine`, `george`, `jane`, `mary`, `michael`, `paul`, `vera` | English | [VCTK corpus](https://datashare.ed.ac.uk/handle/10283/3443), University of Edinburgh (cleaned by ai-coustics) | CC BY 4.0 |
| `javert`, `marius` | English | Kyutai voice donations | CC0 |
| `bill_boerst`, `caro_davy`, `peter_yearsley`, `stuart_bell` | English | [Voice-Zero](https://github.com/OwenTyme/voice-zero), from LibriVox | CC0 |
| `estelle` | French | Kyutai's own recording | CC0 |
| `giovanni` | Italian | Mozilla Common Voice | CC0 |
| `lola` | Spanish | Mozilla Common Voice | CC0 |
| `juergen` | German | Published by Kyutai, origin not stated | CC BY 4.0 (the published files) |

#### AION's Italian voices

Five voices are synthetic: designed from a written description with Qwen3-TTS VoiceDesign (Apache 2.0) and
converted to Pocket TTS voices. They imitate no real person. They work with `italian` and `italian_24l` only.

| Voice | Who it sounds like | Licence |
|---|---|---|
| Giulia (`aion_giulia`) | woman, about 30, warm and friendly | Apache 2.0 / CC BY 4.0 |
| Elena (`aion_elena`) | woman, about 45, professional and reassuring | Apache 2.0 / CC BY 4.0 |
| Sofia (`aion_sofia`) | woman, about 23, lively | Apache 2.0 / CC BY 4.0 |
| Marco (`aion_marco`) | man, about 35, warm and natural | Apache 2.0 / CC BY 4.0 |
| Lorenzo (`aion_lorenzo`) | man, about 50, deep, a narrator | Apache 2.0 / CC BY 4.0 |

Their files are not in Kyutai's repository and no place to download them from is set yet. Each appears in the
menus only when its file is on the server, at
`<AION_DATA_DIR>/models/pocket-tts/<model>/languages/<model>/embeddings/<voice>.safetensors`, for example
`.../italian_24l/languages/italian_24l/embeddings/aion_giulia.safetensors`. A saved voice whose file is missing
is replaced by the model's default voice.

The menus list the voices of the model's language first, then the foreign ones.

Origins and licences of the other voices are those of
[`kyutai/tts-voices`](https://huggingface.co/kyutai/tts-voices) and of the library's voice list.

**Licences.** The library is MIT. The model files are licensed
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/): keep the attribution "Pocket TTS by Kyutai", and
credit the recording of a CC BY 4.0 voice, if you redistribute them or their output where the licence asks for
it. Kyutai forbids using the model to imitate people without their consent or to deceive. Voices whose source
forbids commercial use (`cosette`, `jean`) or is not documented are never offered or downloaded.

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

Sentences are made one at a time, with a short queue. Changing voice does not reload the model. The integrated
voice ignores the voice, speed and style fields below, which belong to a voice server.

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
`GET /admin/tts/local-models` lists the integrated models and voices with size and licence, and
`POST /admin/tts/local-models/{name}/download` downloads one.

## When the voice server fails

The device's own voice says what is left, without repeating what was already heard. The Devices page shows
a warning in **Requirements** until a sentence succeeds or the settings are saved, and the company port
**Test** says which voice was used. The service log records the reason, never the text.

With a voice server, the text of an answer leaves AION only towards the address you set.
