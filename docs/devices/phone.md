---
title: Phone as a device
sidebar_position: 1
description: Turn a phone browser into a camera, microphone, speaker and screen that AION agents can use.
---

# Phone as a device

A phone can act as the senses of an agent: take a photo, record audio, say a
sentence, show a question, or stay in one place and report when somebody
appears. It is a web page of chat-ui, so there is nothing to install. This page
is for people who set it up and for developers who test it.

The page speaks AION Device Link (ADL): the phone is an MCP server and the
backend its client. The phone opens the only connection (outbound WebSocket).

:::note
The page needs the backend device endpoints (`/v1/devices/*`). Without them,
use the mock gateway described below.
:::

## Connect a phone to an agent

In the chat of an agent that has something for your phone, or on the **Devices**
page under *Agents that can use your phone*, choose **Connect your phone**:

1. A phone you paired before is offered first: one tap connects it.
2. Otherwise scan the QR code. The link says what the agent needs, so those
   switches are already on when the pairing page opens (the phone still asks for
   camera and microphone access, and you can switch anything off).
3. Type the six-digit number shown on the phone. The needed parts are approved,
   asking on the phone before every photo or recording, and connected.

If the server cannot serve something yet (for example speech recognition is not
set up), the page says so. Per-part permissions and manual connections are under
**Advanced**. On a personal agent you choose what of your devices it can use in
its **Devices** tab.

## Watching for a few seconds

`camera.burst` sends several photos spread evenly over some seconds (at most
15 s and 16 pictures), so that an agent can tell what changes. One question
covers the whole observation and names the camera and the duration. While it
lasts the phone shows the live picture, the time left and a Stop button.

- Stop on the phone, leaving the page or losing the camera: what was seen is
  sent and marked `partial` (at least two pictures, else an error).
- Stop in chat, privacy pause or a lost connection: nothing more is uploaded.

An already approved camera must be allowed to watch once, from the agent's card
on the Devices page.

## Photos

Which device each part of an agent uses is chosen on the Devices page: the agent's
card lists them with a proposal already filled in (never the same camera twice
while another is free), changeable at any time. The phone page does not hold
this choice. An agent with a single camera part can also be given **both cameras**
and decides itself which one to use.

With both cameras switched on, an agent can use either. A phone runs one camera
at a time, so in Station mode a photo from the other camera pauses watching for
a moment; watching resumes however the capture ends.

The phone takes the picture once the camera has settled (about 0.7 s after it
opens; at once when it is already open). While the picture is uniformly black it
keeps waiting, for at most 2 s. A picture still black then is sent anyway, with
`"warning": "picture_black"` in the result and a sentence saying that the lens
may be covered or the place dark.

A camera or microphone request the browser never answers is given up after a
time limit, or at once on Stop, so the phone does not stay busy.

## Talk to the agent

Once the phone's microphone is connected to an agent, `/device` shows a large
button: hold it while you speak and let go to send, or tap once to start and once
to send. With a keyboard or a screen reader, activate it to start and again to
send. The answer is read aloud and shown as text; **Stop** cancels it. With more
than one agent, choose which one first.

- Pressing the button is your consent for that recording. The privacy pause
  stops it, and so does leaving the page.
- Questions of up to 60 seconds. The recording is used to write down your words
  and then deleted; the conversation appears in your chat list.
- On iPhone the voice starts only after you have touched the button. If the phone
  cannot speak, the answer is still on screen.

## The voice

When the server has a voice configured, the phone plays the sound it sends, one
sentence after the other, and keeps none of it. If a sound fails, the phone's own
voice says the rest. Otherwise the phone speaks by itself, with the best voice
installed for the page's language. Stop, a new question and the privacy pause silence it at once.

A web page cannot tell whether the phone is silenced: if you hear nothing, check
silent mode and the volume.

## Who turns your voice into text

A microphone can use the server's transcription or the browser's own speech
recognition. With the browser's, the phone sends only the words and no recording
is stored; **the browser may send your voice to its maker**. The same consent,
indicator and privacy pause apply.

Which one is used, and which voice a speaker has, is set for each agent by an
administrator. There is nothing to choose here or on your computer. With more
than one agent, `/device` follows the one you pick.

The phone offers it only after seeing it start: switching the microphone on tries
it for an instant and drops it at once. Some browsers and embedded views have the
function but never start it; then it is not offered.

## Pair a phone without an agent

1. Open the pairing link (a QR code pointing to
   `https://<host>/devices/pair#code=…`) with the phone camera.
2. Choose a name and what agents may use. The browser asks for camera and
   microphone access when you switch them on.
3. The phone shows a six-digit number. Type it in AION, on the screen where you
   added the device, then approve. The approval screen never shows the number.
   The phone opens `/device`.
4. Tap **Start**.

Neither page needs a chat login, and neither uses your session: the phone has its
own key, generated on the device. The private key cannot be exported. **Forget
this phone** deletes it.

## Modes

| Mode | What happens |
|---|---|
| **Personal** | Every photo and recording asks on the phone first. No detection. |
| **Station** | The screen stays on, the camera is previewed, and movement is reported. Pictures are taken without asking, unless switched off; see below. |

**Privacy pause** is always at the bottom of the screen. It interrupts captures
in progress, releases the camera, stops speech and refuses new requests until
you resume. It survives a reload.

The phone works only while the page is open and in front. When it is hidden,
locked, or the camera stops delivering frames, the affected devices are reported
as `offline` or `error`.

### Without asking

Choosing Station is the consent of the person holding the phone. The station
panel has one switch per part: **Take pictures without asking** (both cameras, on)
and **Listen without asking** (off). The switch is sent to the server with the
phone's parts and withdrawn at once in Personal mode, with the privacy pause or
when switched off. A prompt is skipped only when the phone's switch says so and
the server says consent is granted: an agent's requirement or your own stricter
setting still asks, and *Never* still blocks. A banner shows every picture being
taken. A phone that was already a station asks as before until Start is tapped
under the notice.

The device card on your computer says which rule applies and why.

## What stays on the phone

The phone runs no recognition model. In Station mode it compares small pictures
to notice movement, and reports only that. Only a requested photo or recording,
or the snapshot of a subscribed event, is uploaded to AION.

Recognising people, objects, postures or gestures needs AION Node. Without it,
photos, watching, talking, voice and movement work as before.

## Phones that go through AION Node

When an administrator sets phones to use AION Node, the phone moves by itself to
`/node` on the same address it was paired with. It keeps its key and pairing, and
goes back to a direct connection if the Node path is withdrawn.

On that path, and only there, AION Node may ask for camera pictures while the
phone is a station and not paused: JPEG up to 640 px wide, one a second when
nothing moves and up to five when something does, never queued. The page says
**AION Node is analysing the video** for as long as it lasts, with **Stop** next
to it. Stop holds until **Resume** is tapped or Station mode is chosen again.

## HTTPS is required

Browsers give camera, microphone and cryptographic keys only to **HTTPS pages or
`localhost`**. Opening `http://192.168.x.y:8003` from a phone shows an
explanation instead of the device page. In production the Docker stack already
serves HTTPS through Caddy.

## Test without a backend

```bash
cd chat-ui
pnpm mock:devices
```

```bash
cd chat-ui
pnpm dev
```

The mock listens on port 8001, checks signatures and media hashes, prints a
pairing link and reads commands (`approve`, `snapshot`, `record 3`, `say hello`,
`show Question?|Yes|No`, `stream`, `revoke`). It also answers the talk button with a fixed
transcript and reply. Run `pnpm test` for the automated
tests; they use fake devices.

## Test from a phone on your network

### Android, over USB

With USB debugging enabled, forward both ports so the phone sees them as
`localhost`, which needs no certificate:

```bash
adb reverse tcp:8003 tcp:8003
```

```bash
adb reverse tcp:8001 tcp:8001
```

Then open the pairing link (`http://localhost:8003/…`) in Chrome on the phone.

### iPhone or Android, over Wi-Fi

Put chat-ui and the API behind one HTTPS origin. With
[Caddy](https://caddyserver.com/) on the development machine, replacing
`192.168.1.20` with its address, save this as `Caddyfile.lan`:

```text
{
	default_sni 192.168.1.20
}

https://192.168.1.20 {
	tls internal
	handle_path /api/* {
		reverse_proxy localhost:8001
	}
	handle {
		reverse_proxy localhost:8003
	}
}
```

```bash
caddy run --config Caddyfile.lan
```

```bash
cd chat-ui && NEXT_PUBLIC_AION_API_URL=/api pnpm build && pnpm start -p 8003
```

```bash
cd chat-ui && PUBLIC_API_URL=https://192.168.1.20/api CHAT_URL=https://192.168.1.20 pnpm mock:devices
```

The phone must trust Caddy's local root certificate (`caddy trust` covers the
development machine only). Copy `pki/authorities/local/root.crt` from the Caddy
data directory to the phone and install it; on iOS also enable it under
**Settings → General → About → Certificate Trust Settings**. Remove it when you
have finished.

With a real backend, its configured public URL must match the address the phone
uses, because the phone signs that host name.

## Browser limits

- **Keep the screen on**: station mode uses the Screen Wake Lock API. Where it is
  missing, turn off auto-lock.
- **One camera at a time**: in station mode the other camera is reported
  `offline`.
- **Speech** uses the browser's Web Speech voices; where absent, no speaker is
  offered.
- **Recordings** are sent as 16 kHz mono WAV.
