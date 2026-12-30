---
sidebar_position: 2
title: Mnemos long-term memory
description: How AION remembers facts across conversations — notes, recall, scopes and the nightly dream cycle.
---

# Mnemos (LTM v2)

Mnemos is AION's long-term memory (LTM): the place where the agent keeps short, durable facts — a user's preferences, a project's conventions, lessons learned — so it can use them in later conversations. Each fact is stored as a small "note" scoped to a user, a project or the whole tenant, and is recalled with a mix of keyword search (FTS, full-text search) and semantic search (embeddings). This page explains the concepts, the agent tools and the configuration; it is for developers and administrators who want to understand or tune what the agent remembers.

AION Mnemos replaces the external MemPalace MCP server with an **in-process** long-term memory backend on the unified SQLite database (`data/aion.db`).

For the full architectural hardening report (phases 0–4, benchmark scores, trade-offs), see [Mnemos Architectural Hardening](./mnemos-hardening.md).

## Concepts

| Concept | Description |
|---------|-------------|
| **Note** | Single-line durable fact (≤500 chars), append-only per scope (`seq` assigned server-side) |
| **Digest** | LLM-compressed summary over a block of notes (hierarchical) |
| **Scope** | `(tenant_id, scope_type, scope_key)` — `user`, `project`, or `global` |
| **Project** | A shared workspace ([Projects](../clients/projects.md)); its notes use scope `project`, keyed by the project slug. Saved SQL queries are personal and not tied to projects |
| **Author** | `author` (chat identifier of the user whose turn or request wrote the note) and `source_profile` (agent profile of the turn); NULL on notes older than migration `u9r0x1p049` |

Notes support **supersede chains**, **confidence** (0–1), **valid_from / valid_to** (bi-temporal), and **source_message_id** (provenance from chat turns).

## Agent tools (native)

| Tool | Purpose |
|------|---------|
| `memory_recall` | Hybrid FTS + embedding search; `mode=current\|historical`; `scope=auto\|user\|project\|global` |
| `memory_note` | Explicit “remember now”; optional `supersede_hint` to link supersession |
| `memory_forget` | User-requested correction (soft supersede). In a project chat, only for the project owner |

`memory_wake` runs **server-side** at turn start (injected in user prefix).

### Who writes and who deletes notes

| | Personal memory (scope `user`) | Project memory (scope `project`) |
|---|---|---|
| Who sees it | The user only | Every member, only inside a chat of the project |
| Who writes it | The agent, and the user by hand | The agent on its own; by hand **only the project owner** |
| Who corrects a note | The user | Members |
| Who deletes a note | The user, by hand or through `memory_forget` | **Only the project owner**, by hand or through `memory_forget` |
| `memory_forget` for the agent | Yes, in classic chats | Only when the person chatting is the owner |

Super-admins and the anonymous single-user mode count as owners.
`memory_forget` acts only on notes of the current user or of the active
project; any other id answers `note_out_of_scope`.

### Which memory a chat uses

| Chat | Memory read | Where new notes go |
|---|---|---|
| Classic chat (no project) | Personal (`user`) + `global` | Personal. A note the extractor or the agent marks `scope=project` falls back to `user` |
| Project chat (`conversations.project_id`) | Project memory (shared by the members) + personal memory of the user who writes + `global` | Facts about the project's work → `project`; facts about the person → `user`; when in doubt `user` |

The project of a turn comes only from the chat's workspace project, never
from the client. The rule "project scope only for the project's work, the
person stays `user`" is written in the prompt `ltm_note_extraction` and in the skills
`memory_protocol`, `sql_query_memory_protocol` and
`datasource_memory_protocol`.

Notes are never written to the legacy project `default`: it was shared by
every user, so a note there would be visible to everybody. A project note
without a usable project stays personal.

### Per-profile gating

Everything above is tied to the `mnemos` entry in the profile's `native_tool_groups`
(admin-ui → Profiles → Tools → Built-in). A profile **without** `mnemos`:

- gets no `memory_recall` / `memory_note` / `memory_forget` tools;
- gets no wake-up injection of stored notes at turn start;
- is skipped by post-turn extraction, pre-compaction flush and STM batch promotion,
  so its conversations are not written to long-term memory.

Callers that run outside a profile (benchmarks, maintenance jobs) keep the
always-on behaviour.

## Recall pipeline

```mermaid
flowchart LR
    Q[Query] --> FTS[FTS BM25]
    Q --> EMB[Embedding cosine]
    Q --> ENT[Entity aliases]
    FTS --> RRF[RRF merge]
    EMB --> RRF
    ENT --> RRF
    RRF --> RANK[Recency + importance boost]
    RANK --> OUT[Top-N notes]
```

- **Cross-scope (`auto`):** user + active project (only in a project chat) (+ optional global) merged with global score normalization.
- **`as_of`:** project recall to a past datetime (filters `valid_to` and supersede chains).
- **Fallback:** if `AION_EMBEDDING_*` is unset or the service is down, recall uses FTS + ranking only.

## Dream cycle (nightly maintenance)

When `AION_MNEMOS_DREAM_ENABLED=1`, a background loop runs:

1. Compress pending digests
2. Resolve contradictory note pairs (embedding similarity + LLM)
3. Decay confidence on notes not recalled recently
4. Backfill missing embeddings
5. Snapshot quality metrics (active notes, never-recalled fraction)

Manual run: `python -m src.memory.mnemos.dream --tenant default`

## Environment

| Variable | Default | Purpose |
|----------|---------|---------|
| `AION_LTM_WAKE_MAX_ROWS` | `20` | Wake budget k |
| `AION_MNEMOS_RECALL_LIMIT` | `10` | Recall top-N |
| `AION_LTM_MIN_IMPORTANCE` | `2` | Post-turn extraction filter |
| `AION_MNEMOS_NATIVE_TOOLS` | `1` | Enable native memory tools |
| `AION_MNEMOS_EMBEDDING_RECALL` | `1` | Hybrid FTS + embedding RRF |
| `AION_MNEMOS_EMBED_ON_BULK` | `1` | Embed on bulk insert (set `0` for huge imports) |
| `AION_MNEMOS_RANK_HALF_LIFE_DAYS` | `90` | Recency decay in ranking |
| `AION_MNEMOS_DREAM_ENABLED` | `1` | Nightly dream cycle |
| `AION_MNEMOS_ENTITY_RECALL` | `0` | Optional entity alias RRF (see hardening doc) |

Full list: [Mnemos Architectural Hardening — Environment](./mnemos-hardening.md#environment-variables).

## REST (chat-ui)

Project memory routes live under `/v1/projects/{slug}/memory` and need the
`projects` chat feature plus project membership (`src.projects.service`
access rule; non-members get `404 project_not_found`). Code:
`src/api/v1/project_workspace_memory.py`; full table in
[Projects](../clients/projects.md#api).

- `GET /v1/projects/{slug}/memory` — counters and `can_edit`
- `GET /v1/projects/{slug}/memory/notes` (`status=active|all`, `category`) — list notes with `author`, `author_name`, `source_profile`
- `GET /v1/projects/{slug}/memory/notes/search?q=...` — hybrid recall
- `PATCH /v1/projects/{slug}/memory/notes/{id}` — correct a note (members; the new note supersedes the old one)
- `POST /v1/projects/{slug}/memory/notes`, `DELETE /v1/projects/{slug}/memory/notes/{id}?hard=` — project owner only (`403 project_memory_owner_only`)
- The legacy `/v1/project-memory/*?project=<slug>` routes were removed in projects phase 6.
- The personal memory (`/v1/user-memory/notes*`) is managed by its user.
- Admin: `/admin/ltm/*` — browse, compress, zoom (super-admin only)

Deleting a project also deletes its notes.

With `AION_CHAT_PASSWORD_AUTH=0` (dev only), authorization degrades because the identity is anonymous.

### Memory UI in chat-ui

chat-ui shows or hides its memory controls based on the active profile
(`GET /profiles`). The rules are in
`chat-ui/lib/memory/profile-capabilities.ts`.

Mnemos (notes) and query memory (saved SQL queries) are independent. Query
memory means the `sql_query_memory` native group or the `query_memory` /
`memory` MCP server.

The **Memoria** panel has no project selector. In a classic chat it shows
**Tu** (personal notes) and **Query SQL** (the user's saved queries for the
databases of the active profile, each with its database badge). In a project
chat it adds **Progetto** (selected by default: shared notes with author,
profile and date) and shows the project name in its header. The tabs below
appear only when the profile enables the matching memory.

| Profile configuration | What chat-ui shows |
|-----------------------|--------------------|
| Neither `mnemos` nor query memory | No memory UI: no **Memoria** dock tab and no **memorize** button. |
| Query memory only | The **Memoria** tab with **Query SQL** only, no Mnemos badge and no **memorize** button. |
| `mnemos` only | The panel with the personal notes (plus **Progetto** in a project chat), without **Query SQL**, plus the **memorize** button. |
| `mnemos` and query memory | The full panel and the **memorize** button. |
| `mnemos`, but `memory_protocol` not in `skills` | The memory stays enabled, with a warning in the panel that asks to add the skill. Globs such as `memory_*` count. Without the skill the agent rarely saves or recalls notes. |

The **memorize** button needs Mnemos because its instruction makes the agent
call `memory_note`. In a project chat it saves to the project memory when the
user is the project owner, otherwise to the personal memory; in a classic
chat it always saves to the personal memory.

## The AION Mnemos plugin

Everything about the memory is in the plugin **AION Mnemos** (`config_std/plugins/mnemos/`):

| Part | Purpose |
|------|---------|
| Native tools `mnemos` | `memory_recall`, `memory_note`, `memory_forget`, and the automatic extraction after each turn |
| Skill `memory_protocol` | Teaches the agent when to use them |
| `prompts/ltm_note_extraction.md` | Instructions of the post-turn extractor (`confidence`, `valid_from`, `supersedes_hint`) |
| `prompts/ltm_digest_compression.md` | Instructions of the digest job |

The two prompts are read only by the code (`src/memory/mnemos/prompts.py`): they are not skills,
so nobody has to assign them. Turn the plugin on for an agent to give it the memory. Until
version 2.3 these parts were in the plugin AION: agents keep them, and groups or users
with a rule on AION get the same rule on Mnemos (migration `m1n2e3m067`).

## Migrations

| Revision | Content |
|----------|---------|
| `r0s1t2u020` | Provenance + bi-temporal columns on `ltm_notes` |
| `s1t2u3v021` | Entity index tables (`ltm_entities`, `ltm_note_entities`) |
| `u9r0x1p049` | `ltm_notes.author` and `ltm_notes.source_profile` (older notes NULL) |
| `m1n2e3m067` | Access rules on the plugin `aion` copied to `mnemos` |

Run `alembic upgrade head` on production. Dev/tests can use `store.ensure_ltm_schema()` without Alembic.
