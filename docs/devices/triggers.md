---
title: Device triggers
sidebar_position: 6
description: Start an agent when a device notices something, what it may do then, and why it did not start.
---

A trigger is a rule of one person: **when** a device connected to an agent port notices something, **that agent** runs
the person's instructions and tells them. It points to the port, not to the device, so replacing a phone with a camera
does not change it. It runs as the person who created it, and every right is checked again on each run.

People need the chat features `devices` **and** `schedules`, the use of the agent, and a port they may use.

## What can start it

A rule lists one to six events (`events: [{kind, params}]`, each kind once): any of them starts it. `described` stands
alone, because it already chooses what it looks after.

| Id | Port | Starts when | Parameters |
|---|---|---|---|
| `motion_started`, `motion_ended` | camera | movement starts or ends | - |
| `person_entered`, `person_left` | camera | a person appears or is gone | `min_confidence` |
| `person_stays` | camera | a person is still there after some minutes | `minutes` |
| `object_detected` | camera | a model sees one of the objects | `labels`, `model`, `min_confidence` |
| `pose`, `gesture` | camera | a posture or a gesture | `states`, `labels` |
| `described` | camera | after motion or a person, a vision model says the described thing is there | `text`, `after` |
| `speech_started`, `sound_detected` | microphone | speech or a sound | `labels` |
| `sensor_threshold` | sensor | a reading crosses a threshold | `sensor`, `state` |
| `button` | input | a button is pressed (no port offers it yet) | `gesture` |
| `device_offline`, `device_online` | any | the node is away for some minutes, or comes back | `minutes` |

The catalogue (`GET /v1/me/device-triggers/catalogue?agent=&port=`) gives each one an availability for that port:
`ready`, `needs_approval`, `needs_station`, `needs_vision_model`, `needs_node`, `needs_node_model` or `not_supported`, with a reason
and the action that would fix it. On one's own device, creating the rule can allow the event it needs, after the person
says so (`grant_events`). On a company device only an admin allows events.

A phone reports what a node recognises only while its page is open in station mode. Once seen, those events stay
selectable while the phone is away (`resting: true`); before that they say `needs_station`.

Detectors run on the device or its node. AION receives facts such as "a person arrived", never video. `pose`,
`sound_detected` and `described` are **not a certified alarm or rescue system**.

## Phones through an AION Node

A phone runs no recognition model. Without a node it connects straight to AION for photos, watching, talking, voice
and motion; person, object, pose and gesture triggers say `needs_node`.

With a node, phones connect through it: the node looks at the pictures the phone sends while a rule needs them, and
adds what it recognises. The phone keeps its own key, owner, consent and pairing.

1. Pair and approve a company node, and turn on its phone access (see the node's documentation).
2. Set `AION_NODE_RELAY_ADDR=host:port` for the reverse proxy, which then serves `/node/*` (it may be another machine;
   keep the connection to it on a trusted network).
3. In Admin → Devices choose it under "Phones connect through".

`POST /v1/devices/session` answers a phone with `nodePath`: `/node` while that node is connected, else `null`. When the
setting changes, or the node arrives, phones are disconnected (`4503`) and ask again. The node proves itself with its
own ticket in `X-ADL-Relay-Ticket`; without a valid proof from the chosen node, what only a model can report
(`detects`, person, object, pose and gesture events) is ignored. Pictures sent to the node never reach AION, except the
one of an event a rule wants to check.

## Picture check

`described`, and the optional `check_text` of any camera rule, take **one** photo and ask the vision model a yes/no
question. The picture that came with the event is used when there is one, so a person who has already left is still
there to see. The device must allow photos without asking (station consent), because nobody is there to answer. Only a `yes`
starts `described`. An optional check stops the run on `no` and lets it run, saying so, when the model cannot tell. The photo expires like every capture and is never sent by
Telegram or email.

**Keep looking** (`keep_looking`) repeats the question while the movement or the person is still there: one second after
an unclear answer, otherwise every 3 seconds in the first minute, every 10 until five minutes, then every 30, within 300
checks an hour per rule. Only a `yes` starts the agent. While the scene lasts, the rule may start again after each
minimum interval. Repeated looks share one history row, with their number.

With "after movement", `described` needs a movement that lasts about a second and a half on a phone. For something quicker,
such as an object that falls and lies still, use `object_detected` with a model that knows it: one changed picture is enough
for the node to look.

## Interval and speed

`cooldown_sec` (5 seconds to 24 hours, default 60) is the minimum time between one start and the next. What happens
meanwhile is joined to the next start. It is a plain time: whether to repeat a warning is the agent's decision,
following the instructions. For that, each run tells the agent how long ago it last started, what it answered, how long
somebody has been in view, and whether the view was empty in between. AION does not recognise who a person is.

`reasoning` (`off`, `low`, `medium`, `high`, or empty for the agent's own level) sets how much the agent thinks before
it answers. `off` suits spoken warnings.

## Creating with AI

`POST /v1/me/automations/draft` turns a sentence into a draft of an event or time automation, or changes the one passed
in `current`. It saves nothing: chat-ui opens the draft on its summary, and the person saves it.

Agents can do the same in a chat with the built-in MCP server `automations` (`type: in_process`, tools
`automation_options`, `save_event_automation` and `manage_event_automation`). Add it to the agent like any other server.
It works with the rights of the person in the chat, and it changes something only while that person is there:
scheduled, triggered and API turns get `needs_person`. An event the device may not report yet is allowed only after the
person agrees. Time automations keep their own scheduling tools.

## What the agent may do

The turn **only observes**. The tools are cut in code, whatever the agent normally has: `device_list`, `device_look`,
`device_watch`, `device_read`, `device_events` and `memory_recall`, plus `device_say` when the owner ticks "may speak".
No MCP server, sub-agent, web access, code or file writing. Anybody can stand in front of a camera holding a written
instruction, so event values, sensor text and the vision answer reach the model as marked data, apart from the owner's
instructions. These turns feed no long-term memory and no skill.

A chat of a trigger is an ordinary chat: what you type there runs with the agent's usual tools, and the earlier device
data is still in its history.

## Delivery

The answer is always in a chat (`daily`: one chat per day, `new`, or `fixed`). If that chat is busy, a new one is used.
Telegram (linked account) and email (SMTP configured, address set) are optional; a failure is written in the run and
does not fail it.

## Why did it not start?

Every event that reaches an enabled rule leaves a row (`GET /v1/me/device-triggers/{id}/runs`):

| Outcome | Meaning |
|---|---|
| `running`, `ran`, `failed` | the turn started |
| `filtered` | parameters do not match, `waiting` / `person_left` for `person_stays`, or `own_action` |
| `out_of_hours` | outside the rule's days and hours |
| `cooldown` | too soon after the previous start (see the minimum interval) |
| `quota` | more than the rule's runs per hour (default 30, at most 120) or 300 for the organization |
| `merged` | arrived during a run: one following run covers them all |
| `stale` | older than 2 minutes, for example replayed after a reconnection |
| `check_no`, `check_failed` | the picture check said no, or could not tell |
| `denied` | the owner no longer has a right that the rule needs |

Rows are deleted with the events, after the retention period. Three hours in a row over the quota pause the rule.
Events within 10 seconds of an action of the rule's own turn on that device are ignored.

The event time is the device's, unless its clock differs from the server's by more than 30 seconds; an event that
arrives more than 2 minutes after its time is always old. After a restart, recent undecided events are handled once,
waits are rebuilt from the stored events (a repeated look is not: it begins again with the next event), and runs that were cut are marked `failed`.

## Admins

Admin → Devices lists who has which rule, on which agent and port, and how often it ran, without names, instructions or
answers. An admin can pause a rule; only an admin resumes it. The audit log records creating, changing, deleting and
pausing, never instructions, pictures or answers.

## API

| Method and path (`/v1/me/device-triggers`) | Does |
|---|---|
| `GET /ports` | agents you may use and their ports, your own and the company's, with the device behind each |
| `GET /catalogue` | kinds, parameters (JSON Schema) and availability |
| `GET`, `POST` | list, create |
| `GET`, `PATCH`, `DELETE /{id}` | read, change, delete |
| `POST /{id}/enable`, `/{id}/disable` | turn on or off |
| `POST /{id}/test` | run now with a sample event, marked as test (hours and cooldown do not apply) |
| `GET /{id}/runs` | what happened |

Admin: `GET /admin/device-triggers`, `POST /admin/device-triggers/{id}/pause` and `/resume` (area `devices`).
The engine lives in the API process, which runs with one worker.
