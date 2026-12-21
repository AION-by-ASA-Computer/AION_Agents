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
6. Open the agent → **Ports** tab and connect the device under a name such as `front door`. An agent sees only the devices connected to it.
7. Give the agent the `devices` tool group.

People pair their **own** devices with the user API (`/v1/me/devices*`). A personal device is usable by its owner only. Administrators see that it exists and can revoke it, but cannot see its name, devices or captures.

## What an agent can do

| Tool | Does | Needs capability |
|---|---|---|
| `device_list` | Lists connected devices, online state, capabilities | none |
| `device_look` | Takes a photo and answers a question about it | `camera.snapshot` |
| `device_listen` | Records and transcribes | `mic.record` |
| `device_read` | Reads a sensor, position or status | `sensor.read`, `location.get`, `device.status` |
| `device_say` | Speaks or shows a message | `speaker.say`, `display.show` |
| `device_ask` | Shows a question and waits for the choice | `display.show` |
| `device_events` | History of detected events | none |
| `device_call` | Runs a manufacturer-specific function | that function |

`device_look` returns **text**, produced by a vision model, plus the path of the picture saved in the chat workspace (`derived/devices/`). The model is the one chosen in the device settings, otherwise the agent's own; it must accept images. `device_listen` uses the configured [speech to text](../mcp/speech-to-text.md).

In Plan Mode the tools that capture or act are blocked.

## Access rules

Every call checks, at that moment, all of the following. If one fails the call is refused.

| Check | Meaning |
|---|---|
| Feature enabled | Device settings, and no `AION_DEVICES_FORCE_DISABLE` |
| Port | The device is connected to this agent |
| Approval | Node and device approved, not revoked |
| User access | Owner of a personal device, or a `device` rule for a company one. Nobody by default |
| Capability | Granted at approval and still declared by the node |
| Consent | See below |

A person's own port wins over a company port with the same name. [Service accounts](../security/service-accounts.md) use company devices like every other chat feature.

## Consent

Capture tools (photo, clip, recording, position and manufacturer functions) follow the device's consent policy. A port can make it stricter, never looser.

| Policy | Behaviour | Default for |
|---|---|---|
| `station` | No question: the place is announced as monitored | company devices |
| `session` | The person confirms once per chat | |
| `ask` | The person confirms every time, on the device | personal devices |
| `never` | No capture | |

A schedule, automation or sub-agent turn has nobody to answer, so it can never satisfy `ask`. Only a message typed by a person counts as attended.

## Privacy and security

- Names, labels, event data and what a picture shows are **untrusted data**. They appear only in tool results, never in the system prompt.
- The [activity log](../security/audit-chain.md) records pairing, approval, revocation, ports, settings and each capture request (device, capability, agent, chat). It never stores pictures, recordings, transcripts, descriptions or device names, because the log cannot be erased.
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
| Device missing from `device_list` | No port on this agent, device not approved, or no rule for the user |
| `user_declined` in an automation | The device asks for consent and the turn is unattended |
