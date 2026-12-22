---
title: Devices
sidebar_position: 1
description: Connect cameras, microphones, speakers, screens and sensors to agents, and control who may use them.
---

# Devices

Devices let an agent see, hear, speak and read sensors in the physical world: "look at the door", "what does the thermometer say", "ask the operator to confirm". This page is for administrators who enable the feature and for developers who need its rules.

A **node** is a program that runs next to the hardware (a phone page, a small computer). It opens one outbound connection to AION, so nothing has to be exposed on the local network. The hardware behind a node appears as its **child devices**. The wire format is in [Device protocol](protocol.md).

```mermaid
flowchart LR
    C[Camera, mic, sensor] --- N[Node]
    N -->|outbound WebSocket| B[AION backend]
    B --> A[Agent tools device_*]
```

## Set it up

The feature is **off** until you enable it.

1. Admin panel → **Devices** → *Settings*: enable it. Set the **public API URL** if nodes reach the backend at a different address than `AION_PUBLIC_API_URL`. It must use `https` outside `localhost`.
2. Grant access: in **Users** → group or user rules, allow the `devices` authorisation (column *Chat*) to people who may use devices, and allow each company device in the **Devices** tab.
3. **Pair a company node**: the page shows a link that works once, for ten minutes. Open it on the node.
4. Type the six-digit number the node shows, then **approve** it. The number is never shown in AION, so approving needs a look at the device. Five wrong numbers revoke the node.
5. **Approve each device** and choose what it may do (capabilities), which events are collected and its consent policy. Until then agents cannot reach it.
6. Open the agent → **Devices** tab and say what it should be able to do (see [Ports](#ports)).

The Devices page also sets **which kinds people may connect** of their own (camera, microphone, speaker, screen by default). With none selected, personal devices are forbidden: no pairing, no connection, no use.

Personal devices are usable by their owner only. Administrators see that they exist and can revoke them, but cannot see their name, devices or captures.

## Ports

A **port** is one thing an agent can do with a physical device, under a name the agent uses (`front door`, `ears`). The administrator who designs the agent declares it:

| Field | Meaning |
|---|---|
| Kind | Camera, microphone, speaker, screen or sensor. Only a device of that kind can be connected |
| Connected by | **Company**: the administrator picks one device, the same for everyone. **User**: each person connects their own |
| Required | The agent needs it to work |
| Minimum consent | Makes the consent stricter than the device's own, never looser |
| Note | Shown to users (200 characters) |

An agent gets the `device_*` tools when it has at least one port, and none without. Nothing else has to be ticked. An agent sees only what is connected to its ports.

The server enforces the rules on every call, not only when connecting:

- A personal device can never take the place of a company one, and a company port cannot be connected by a user.
- Changing the kind or who connects a port removes the connections that no longer fit; deleting a port removes all of them.
- For a user port the administrator sees how many people connected a device, never who.

For a company port the tab offers **Add and pair** (the pairing link, the number to type and the permissions, without leaving the agent) and **Test**, which takes one photo, records 3 seconds, says a sentence or reads a value. A test follows the same consent rules as a chat and is logged the same way. Neither the test nor `device_listen` ever downloads a transcription model: when transcription is not set up they say so and record nothing.

The owner of a [private agent](../clients/private-profiles.md) declares its ports too; they are always connected by users.

### People's own devices

The user API lists the agents that accept a personal device (`GET /v1/me/devices/agents`) and connects a paired phone to one of them in a single step (`POST /v1/me/devices/{node}/connect`): the needed devices are approved with the least capability of their kind, consent *ask every time*, and connected. A device that was already approved is never given more than it had.

## Requirements

The Devices tab and the Devices page show what is missing before devices can work, with a button that fixes it:

| Check | Needed by | When missing |
|---|---|---|
| Feature enabled | everything | Turn on |
| Public address, and whether it answers | everything | Set it in the settings |
| A model that reads pictures | cameras | **Try it now** sends a small generated picture to the model; the outcome is kept until the model changes |
| Transcription engine and model | microphones | Download the model, with size and progress (the same as Settings → Audio). A missing Python library shows the command to run |

A port is **ready** when nothing is missing and, for a company port, its device is online. The server never installs libraries, and never tries the model just to show the page.

## What an agent can do

| Tool | Does | Needs capability |
|---|---|---|
| `device_list` | Lists the ports: connected devices with online state and capabilities, and the empty ones | none |
| `device_look` | Takes a photo and answers a question about it | `camera.snapshot` |
| `device_watch` | Watches for a few seconds and says what happens | `camera.burst` |
| `device_listen` | Records and transcribes | `mic.record` |
| `device_read` | Reads a sensor, position or status | `sensor.read`, `location.get`, `device.status` |
| `device_say` | Speaks or shows a message | `speaker.say`, `display.show` |
| `device_ask` | Shows a question and waits for the choice | `display.show` |
| `device_events` | History of detected events | none |
| `device_call` | Runs a manufacturer-specific function | that function |

`device_look` returns **text**, produced by a vision model, plus the path of the picture saved in the chat workspace (`derived/devices/`). The model is the one chosen in the device settings, otherwise the agent's own; it must accept images. `device_listen` uses the configured [speech to text](../mcp/speech-to-text.md).

### Which device, and which camera

Each tool's `device` argument lists only the ports of a fitting kind (listen: microphone; look: camera; ask: display; say: speaker or display), each with its name, whether it is a company device or the person's own, and the port's description. Nothing a device says about itself is in that list. With one fitting port the argument is optional; with none the tool is not offered. So write port descriptions that tell the devices apart.

A port reaches only the device connected to it. When a person connects a phone, AION proposes a device for each port and never puts one camera on two ports while another is free; if devices run out the port stays empty and says why. A camera port can say which camera it means (**Which camera**: front, back or no preference), which guides the proposal; names and descriptions are not read for this. The person can change the proposal, and can choose the same device twice on purpose.

When an agent has exactly **one** user camera port, the person can choose **both cameras** for it. Only then do the camera tools take `view: front | back`; without it the connected camera is used. A view that is not connected is an error that says how to turn it on; another camera is never used in its place. Connecting approves only the cameras actually used, and each keeps its own approval, capabilities and consent.

### Watching

`device_watch` takes about one picture a second (6 to 16, at most 768 px) for 2 to 15 seconds, 30 on a company camera, and sends them to the vision model in one request with their times. The pictures are saved together in one folder of the chat workspace and expire like any capture. The model is told to report what changes and not to guess what happened between two pictures.

- It needs a model that can compare several pictures. **Try it now** in the requirements tests that too; if nobody did, it is tested once before the first watch, and nothing is recorded when it fails.
- Watching is its own capability (`camera.burst`) with the same consent and unattended rules as a photo. A camera approved earlier does not get it by itself: allow it in the device's page. Newly connected phones get it with **Connect**.
- A camera whose node cannot do bursts watches with single photos, only under `station` consent (set on the device, or by a phone in station mode).
- A burst counts as one upload in the node's media rate limit.
- Some model servers accept only a few pictures in one request. When a request is refused, it is sent once more with 4 of the pictures, evenly spaced and including the first and last; that limit is remembered for an hour and the agent is told how many were compared (`frames_compared`). All pictures are still saved.

In Plan Mode the tools that capture or act are blocked.

## Spoken messages

`device_say`, the port test and [spoken answers](talk.md) read the text without formatting, links, code or
emoji. With a [voice server](../configuration/text-to-speech.md) set, a speaker that declares
`speaker.play` plays its sound, sentence by sentence; otherwise, or if the server fails, the device reads
the text with `speaker.say`. A speaker approved for `speaker.say` may also play sounds without a new
approval, since the effect on people nearby is the same.

## Access rules

Every call checks, at that moment, all of the following. If one fails the call is refused.

| Check | Meaning |
|---|---|
| Feature enabled | Device settings, and no `AION_DEVICES_FORCE_DISABLE` |
| Port | The agent has the port, and a device of its kind and side is connected |
| Approval | Node and device approved, not revoked |
| User access | Owner of a personal device, or a `device` rule for a company one. Nobody by default |
| Capability | Granted at approval and still declared by the node |
| Consent | See below |

[Service accounts](../security/service-accounts.md) use company devices like every other chat feature.

## Consent

Capture tools (photo, clip, recording, position and manufacturer functions) follow the device's consent policy. A port can make it stricter, never looser.

| Policy | Behaviour | Default for |
|---|---|---|
| `station` | No question: the place is announced as monitored | company devices |
| `session` | The person confirms once per chat | |
| `ask` | The person confirms every time, on the device | personal devices |
| `never` | No capture | |

A schedule, automation or sub-agent turn has nobody to answer, so it can never satisfy `ask`. Only a message typed by a person counts as attended.

### A phone in station mode

Choosing **Station** on a phone is the consent of the person holding it: while the phone's switch for a part is on, the server treats that camera or microphone's `ask` or `session` as `station`, unattended turns included. It ends with the next call once the switch is off, the phone returns to personal mode or Privacy is on. Limits:

- only personal devices can do this; a company device follows the administrator's policy;
- `never` still wins, and a stricter minimum on the port or choice on the connection still applies;
- no capability is granted and no new approval is needed.

The device views show the rule in force and where it comes from (`effective_consent`: `device`, `phone`, `port` or `binding`), and each capture record in the activity log carries it as `consent_source`.

## Privacy and security

- Names, labels, event data and what a picture shows are **untrusted data**. They appear only in tool results, never in the system prompt.
- The [activity log](../security/audit-chain.md) records pairing, approval, revocation, port definitions and connections, settings and each capture request (device, capability, agent, chat). It never stores pictures, recordings, transcripts, descriptions or device names, because the log cannot be erased.
- Pictures are re-encoded on upload, which removes EXIF and position data. Uploads are deleted after the configured retention (24 hours by default); the copy in a chat workspace follows the chat.
- **Revoking** a node closes its connection at once and removes its devices from every agent.
- Events are stored and can be read; they do not start anything on their own.

:::warning
You are responsible for informing people who may be photographed or recorded and for the legal basis to do it.
:::

## Operations

| Variable | Default | Meaning |
|---|---|---|
| `AION_DEVICES_FORCE_DISABLE` | off | Emergency switch: no pairing, sessions, connections or tools |
| `AION_DEVICES_MAX_CONNECTIONS` | `50` | Live node connections accepted |

Live connections are held in memory, so the backend must run with one worker (as it already does). After a restart nodes reconnect on their own. Outside the Docker image, start `uvicorn` with `--ws-max-size 262144 --ws-ping-interval 20 --ws-ping-timeout 40`.

A phone browser only gives access to camera and microphone on an `https` page, so testing with a phone needs a public or tunnelled `https` address.

## Troubleshooting

| Symptom | Cause |
|---|---|
| `invalid_signature` when a node connects | The public API URL differs from the address the node uses |
| `public_url_not_configured` | No public URL in the settings or environment |
| The agent has no device tools | It has no port |
| A device shows as not connected in `device_list` | Nothing connected to the port, device not approved, or no rule for the user |
| `user_declined` in an automation | The device asks for consent and the turn is unattended |
