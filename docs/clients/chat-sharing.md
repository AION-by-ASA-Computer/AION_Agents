---
title: Shared chats and collaboration
sidebar_position: 7
description: Share project chats with all project members with live collaboration, and create a read-only public link.
---

# Shared chats and collaboration

Chats inside a [project](./projects.md) stay private to their owner by default.
The owner can make a chat **visible to every participant of the project**:
they then see the same transcript, receive updates in real time and can send
new turns in it. The owner can also create a **public read-only link** to read
the chat outside the platform.

## Visibility in the project

Open the **Condividi** / **Share** button in the chat header (owner only):

- **Privata**: only the owner can open the chat (the historical behaviour).
- **Condivisa nel progetto**: every current and future member of the chat's
  project can read the chat and collaborate live. Removing a member,
  revoking the `projects` chat feature or making the chat private cuts access
  immediately, including open live streams.

The project owner and admins choose the **default visibility for new chats**
in the project settings (`projects.default_chat_visibility`, default
`private`). The default applies only to chats created afterwards; existing
chats are not changed.

Shared chats are listed in the **Chat condivise** section of the project page
and in the project section of the sidebar. Side threads and sub-agent
transcripts stay private to their creator; personal folders remain personal.

### Roles

| Action | Owner | Project member | Public link |
|---|---|---|---|
| Read the transcript and live updates | Yes | Yes | Yes |
| Send a new turn | Yes | Yes (if the agent profile is allowed) | No |
| Stop a turn | Yes | only their own turn | No |
| Approve MCP cards / plans | only the turn they started | only the turn they started | No |
| Change title, profile, visibility, link | Yes | No | No |
| Delete chat / messages, fork, edit, rate | Yes | No | No |
| Download/generate session files | Yes | Yes | No |

Each turn runs with the identity of the user who sent it (personal memory,
credentials and SQL QueryMemory are per user, as in their private chats); the
session folder of the shared chat is the shared workspace of that chat. The
project memory remains shared. Only one turn can run at a time: sending while
another participant is generating answers `409 turn_in_progress` and the UI
shows who is replying. Message authors are shown in the transcript.

## Realtime updates

Every open chat follows the authenticated SSE stream
`GET /v1/conversations/{id}/events?after=<event_id>`. Events are published
from `src/runtime/conversation_events.py`:

- `turn_started`, `chunk`, `turn_finished`/`turn_error`/`turn_stopped` (live
  tokens and tool timeline of a turn);
- `message_created/updated/deleted/rated`, `conversation_updated`,
  `fork_created`, `share_link_changed`;
- `presence` (who is viewing the chat) and `access_revoked`.

The stream re-checks access while open (within ~2 seconds) and closes when
the member loses access. A bounded in-process ring buffer replays recent
events after a reconnect; if the gap was lost the server sends `resync` and
the client reloads the snapshot. The backend must run with `--workers 1`
(the existing deployment constraint): the hub and turn registry are
in-process.

## Public read-only link

The owner can create a link (`POST /chat-ui/conversations/{id}/share-link`)
shown as `/share/<token>` in chat-ui:

- no login required; read-only snapshot + live SSE
  (`/v1/public/shares/<token>` and `/v1/public/shares/<token>/events`);
- token = `<random-id>.<HMAC-SHA256(id)>` signed with
  `AION_SHARE_LINK_SECRET` (fallback derived from `AION_CHAT_AUTH_SECRET`);
  only the random id is stored in `conversation_share_links`, no token is
  logged or stored;
- optional expiry (1..365 days) and immediate revocation or rotation
  (`DELETE` revokes; `POST` rotates);
- the public payload contains only visible `user`/`assistant` messages and
  safe streaming text: never reasoning, tool steps, files, internal/plan
  messages, author ids/emails or metadata;
- `Cache-Control: no-store`, `X-Robots-Tag: noindex`,
  `Referrer-Policy: no-referrer`, rate limiting per IP+token;
- `include_files` exists in the schema but is always false in this release.

A public link exposes the whole transcript, including messages written by
collaborators; the dialog warns the owner before creating it. It is
independent from project visibility and remains until revoked/expired by the
owner.

## Data model

Migration `c0h1a2t3s065` adds:

- `conversations.visibility` (`private`|`project`), `shared_at`,
  `shared_by_user_id`, `revision` (monotonic state counter);
- `messages.author_user_id` (backfilled to the conversation owner for
  existing user messages);
- `projects.default_chat_visibility`;
- `conversation_share_links` (`id`, `conversation_id`, `tenant_id`,
  `created_by_user_id`, timestamps, `expires_at`, `revoked_at`,
  `include_files`).

Access decisions live in `src/access/conversations.py`; API routes for
visibility/links and the public endpoints in `src/api/chat_sharing.py`; the
authenticated event stream in `src/api/conversation_events.py`. Purge
(`src/runtime/conversation_purge.py`) removes share links and in-memory
realtime state with the conversation.
