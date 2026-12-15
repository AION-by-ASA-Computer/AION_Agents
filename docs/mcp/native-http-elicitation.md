---
title: Approvals for remote MCP servers (direct HTTP)
sidebar_position: 6
description: Why AION talks directly over HTTP to Google Workspace MCP servers (Gmail, Drive, Calendar) instead of using the mcp-remote bridge, how the user approves sensitive actions from a card in the chat, and how to configure, switch off and troubleshoot it.
---

# Approvals for remote MCP servers (direct HTTP)

Some public MCP servers ask the **user** to approve an action before running it. Google
Workspace MCP servers (Gmail, Google Drive, Google Calendar) do this for reading emails,
sending messages, sharing files and similar actions. In AION the request appears in the chat
as a card:

> **Gmail asks for your permission**
> The agent wants to use `get_thread` on gmail.
> *(text written by Google: what will be read or sent)*
> **[Allow once]** **[Always allow this tool]** **[Don't allow]**

The agent waits for the answer and then continues. With **Always allow** Google remembers the
choice, so the card is not shown again for that tool.

AION still uses the **public server published by the vendor**: nothing is reimplemented. Only
the way AION connects to it changes.

## Why not the `mcp-remote` bridge

Remote servers are normally reached through the [`mcp-remote` bridge](./remote-bridge.md). The
approval uses an MCP feature called **form elicitation** (protocol `2026-07-28`, stateless
HTTP). The bridge does not declare it, so Google:

- hides email contents from `search_threads` (`omittedContent`, reason `DATA_PROTECTION_POLICY`);
- rejects `get_thread` and similar tools with JSON-RPC error `-32021` ("requires user
  confirmation, which this client does not support").

For connectors that need it, AION therefore calls the server **directly over HTTP**
(`src/mcp_native_http.py`) and declares form elicitation on every request.

## What changes and what does not

| | Unchanged | New |
|---|---|---|
| Admin setup | Same Hub page, same Client ID / Client secret, same callback URL | — |
| User setup | Same **My integrations → Connect** OAuth flow and tokens | — |
| Registry entry | Same `remote-bridge` entry (`args`, `--header`, `env`) | Read by the direct client instead of being passed to Node |
| Tools | Same tools, listed by the vendor's server | — |
| Chat | — | Approval card when the server asks |
| OAuth token | — | Re-read on every request, so an expired token is refreshed without restarting anything |

## Which connectors use it

A catalog connector uses the direct client when it has `transport: native_http` in
`config_std/mcp_connector_catalog.yaml` (copied into `config/` by `scripts/sync_config.py`).
Today: `gmail`, `google_drive`, `google_calendar`.

Existing installs switch automatically, because AION looks up the catalog row of the
registry entry (`aion_connector_id`). A registry entry can also opt in by itself with
`transport: native_http`.

## One question per tool and turn

The agent runs up to four tool calls in parallel, and Google asks one approval per call:
"summarise my last 5 emails" would otherwise show five cards for `get_thread`. AION asks once:

- parallel calls of the same tool in the same conversation share one card;
- the answer is reused for that tool for `AION_MCP_ELICITATION_REUSE_SEC` (default 120 s,
  about one turn), so the next calls are not asked again;
- **Always allow** is reused for the whole conversation (and Google remembers it too).

A timeout is never reused. The state is kept in the backend process (one worker).

Once answered, the card shrinks to a one-line notice, *Permission granted* or *Permission
denied*, in both the normal and the compact chat view. The timeline stores that notice (server,
tool, choice, never the message), so it is still there after a reload.

## Flow

```mermaid
sequenceDiagram
    participant LLM as Agent
    participant W as MCP worker (direct HTTP)
    participant G as Google MCP server
    participant R as Approval registry
    participant UI as chat-ui
    LLM->>W: call get_thread(threadId)
    W->>G: tools/call + _meta (elicitation.form)
    G-->>W: resultType input_required + requestState
    W->>R: store pending request
    R-->>UI: SSE mcp_elicitation (card)
    UI->>R: POST /v1/conversations/{id}/elicitations/{eid}
    R-->>W: user's choice
    W->>G: same tools/call + requestState + inputResponses
    G-->>W: result
    W-->>LLM: tool result
```

- `src/mcp_native_http.py`: JSON-RPC over HTTP (plain JSON or SSE answers), the approval loop
  (at most 3 rounds per call), one retry after HTTP 401. Every request also sends the routing
  headers `Mcp-Method` (and `Mcp-Name` = tool name for `tools/call`): without them Google answers
  `-32020 Header mismatch`.
- `src/mcp_manager.py`: `MCPStdioWorker._run_native_http` replaces the Node process for flagged
  servers. Calls run concurrently, so a call waiting for an approval does not block the others.
- `src/runtime/elicitation_wait_registry.py`: pending requests (Redis, or the in-process fallback
  in development), events on the chat stream, timeout.
- `src/api/v1/elicitation.py`: the answer endpoint. Only the owner of the conversation can answer,
  and only with one of the choices the server offered.
- chat-ui: `components/chat/ElicitationCard.tsx`, events in `lib/sse/reducer.ts`.

## Settings

| Variable | Default | Purpose |
|---|---|---|
| `AION_MCP_NATIVE_HTTP` | `1` | `0` puts every server back on the `mcp-remote` bridge (kill switch). |
| `AION_MCP_ELICITATION_REUSE_SEC` | `120` | How long an answer is reused for further calls of the same tool in the same conversation (`0` = ask every time). |
| `AION_MCP_ELICITATION_TIMEOUT_SEC` | `300` | How long a card waits. Then the request is cancelled: the server treats it as "Don't allow" and the agent receives an error. |
| `AION_MCP_NATIVE_HTTP_TIMEOUT_SEC` | `120` | HTTP timeout of one request (the wait for the user is not included). |
| `AION_MCP_ACCEPT_LANGUAGE` | empty | Optional `Accept-Language` sent to the server (language of the approval text). |

## Limits

- **Answer only while the turn runs.** The buttons exist while the turn is running; afterwards
  only the outcome notice remains. In channels without buttons (WhatsApp, Telegram, scheduled automations), nobody can answer: the request
  expires and the agent reports that approval is needed. Answering once with **Always allow**
  from the chat avoids the question in those channels.
- **Single-choice forms only.** Google sends one list of choices; any other form is declined
  rather than answered with a guess.
- **Redis.** Like plan approvals, pending requests are stored through `AION_REDIS_URL`. If Redis is
  configured but unreachable, the request is cancelled immediately.

## Troubleshooting

| Symptom | Cause |
|---|---|
| Still `DATA_PROTECTION_POLICY`, no card | The connector is not flagged `native_http` (check `config/mcp_connector_catalog.yaml` after an update: run `python scripts/sync_config.py --force`), or `AION_MCP_NATIVE_HTTP=0`. |
| Card appears, then "Request expired" | Nobody answered within `AION_MCP_ELICITATION_TIMEOUT_SEC`. |
| "Approval required … cannot show approval requests" | The call ran without a chat session (warm-up, automation, channel). |
| `-32021` | The request did not reach the server through the direct client; check the logs for `native_http`. |

Wire format reference: [Google Workspace MCP: user confirmations](https://developers.google.com/workspace/guides/mcp-elicitation).
