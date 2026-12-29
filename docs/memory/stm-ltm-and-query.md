---
sidebar_position: 1
title: Memory systems overview
description: The three kinds of memory in AION (STM, LTM, QueryMemory), what each is for and how they work together.
---

# Memory: STM, LTM and QueryMemory

An AI agent needs to remember different things for different amounts of time: the last few messages of the current chat, durable facts about the user or a project, and proven queries it can reuse. AION keeps these in three separate systems: **STM** (short-term memory, the recent conversation), **LTM** (long-term memory, facts kept across conversations) and **QueryMemory** (a cache of validated PromQL and SQL queries). This page explains **why** they are separate, what each one stores and how they interact during a turn. Read it first if you are new to the memory subsystem; the pages linked below go into the details.

:::info Mnemos (LTM v2)
Standard profiles use **Mnemos** — an in-process LTM backend on `data/aion.db` with hybrid FTS (full-text search) + embedding recall, bi-temporal notes, and a nightly dream cycle. See [Mnemos Long-Term Memory](./mnemos.md) and the [architectural hardening report](./mnemos-hardening.md). The former external MemPalace MCP (Model Context Protocol) server has been removed; database navigation knowledge is now stored as Mnemos project notes.
:::

## Why three separate memory systems?

The system implements **three memory levels** with distinct responsibilities:

```mermaid
flowchart LR
    subgraph Memory Systems
        STM[STM\nSQLite] --> LTM[LTM\nMnemos]
        STM --> QM[QueryMemory\nPromQL Cache\nSQLite Embeddings]
    end

    User[User] --> STM
    STM -->|Real-time| Pipeline[Agent Pipeline]
    LTM -->|Async retrieval| Pipeline
    QM -->|PromQL Agent only| Pipeline
```

### STM (short-term memory)

**File:** `src/api/history.py` (and `src/data/history_bridge.py` for unified DB)  
**Database:** `data/aion.db` (SQLite, default with `AION_UNIFIED_DB=1` via `messages` and `messages_fts` tables) or `data/chat_memory.db` (legacy / fallback if `AION_UNIFIED_DB=0`)

**Responsibilities:**
- Store messages of the current conversation
- Provide immediate context for each agent turn
- Support FTS5 (full-text search) searches over the stored messages

**Why STM:**
- **Fast:** SQLite in-memory or WAL mode, O(1) queries for retrieve
- **Temporary:** Periodically cleaned, no long-term persistence needed
- **Order-preserving:** Maintains chronological order of messages
- **Lightweight:** Raw text only, no JSON parsing

**Trade-off:** STM sacrifices long-term persistence to achieve maximum speed. STM messages are periodically compressed/deleted (compaction and extraction into LTM before pruning).

:::info See also
For a complete description of how compaction works (pre-turn, mid-turn, manual trigger, DB verification), see **[Context Compaction](./context-compaction.md)**.
:::

#### Role of `UnifiedHistoryBridge`
When the environment variable `AION_UNIFIED_DB=1` (active by default), the history of the current conversation (Short-Term Memory) is not stored in isolated SQLite files, but is funneled into the main relational database `data/aion.db` (tables `conversations`, `messages`, `steps`, `attachments`) via the `src/data/history_bridge.py` module.

This "Bridge" component is instantiated by the global manager `ChatHistoryManager` (`src/api/history.py`) and is actively used by:
- **`src/agent_pipeline.py`**: at the beginning of the turn to read the historical session messages (`get_window`) and during/at the end of the turn to record user/assistant messages (`add_message`/`upsert_message_content`) and individual steps executed by tools (`add_step`).
- **`src/memory/stm_consolidator.py`**: to periodically retrieve messages not yet promoted to LTM (`fetch_unpromoted_rows`) and mark them as promoted (`mark_promoted`) after semantic extraction.

### LTM (long-term memory)

**File:** `src/memory/ltm_orchestrator.py`  
**Backend:** Mnemos, in-process (`src/memory/mnemos/`), see [Mnemos Long-Term Memory](./mnemos.md)  
**Extraction:** `src/memory/llm_extract.py`  
**Consolidation:** `src/memory/stm_consolidator.py` and `src/memory/context_compressor.py`

**SSE keepalives:** the backend sends SSE (Server-Sent Events) keepalives during long tools
(`AION_SSE_KEEPALIVE_SEC`). The former Chroma/MemPalace embedding warmup
(`AION_MEMPALACE_WARMUP`, `scripts/warmup_chroma_embeddings.py`) no longer applies:
Mnemos embeddings are described in [Mnemos Long-Term Memory](./mnemos.md).

**Responsibilities:**
- Store semantic information extracted from turns
- Provide relevant context from past conversations
- Structured JSON extraction via LLM

**Why LTM:**
- **Semantic:** Structured and meaningful information, not just raw text
- **Persistent:** Important information saved permanently
- **Extracted by LLM:** Another LLM analyzes the messages and extracts structured data
- **On-demand:** Retrieved only when necessary to avoid latency

**Trade-off:** LTM sacrifices speed to achieve semantic persistence. LTM retrieval is slower because:
1. It requires LLM extraction (can take seconds)
2. JSON parsing of the extraction output
3. It is not necessary for every turn, only for relevant context

### QueryMemory — PromQL Cache

**File:** `src/query_memory.py`  
**Database:** `cached_queries` table in `data/aion.db` (SQLite) with `embedding` column (bytes)  
**Embeddings:** External HTTP service (configurable endpoint)

> ⚠️ **QueryMemory is NOT a generic memory.** It is exclusively a cache of validated PromQL queries
> (associations: `user_request (NL) → promql_query`). Do not use it to search for conversations or user facts.

**Responsibilities:**
- Store already verified Prometheus/PromQL queries associated with the natural language request
- Allow the PromQL Assistant to reuse complex queries avoiding syntax errors
- Cosine similarity comparison on embeddings (exact, semantic, or keyword fallback match)

**Why QueryMemory (PromQL Cache):**
- **High precision**: cosine similarity on embeddings guarantees coherent semantic matches
- **Reduces errors**: reusing verified queries drastically decreases PromQL syntax errors
- **Cross-session**: the cache persists permanently across sessions and users of the same namespace
- **Asynchronous**: embeddings are calculated in background after each successful query

**Trade-off:** QueryMemory sacrifices generality for domain-specific precision. Optimized
exclusively for the Prometheus/PromQL domain. Average latency of 100–300ms for embedding calculation.

**MCP tools.** AION no longer ships the Prometheus server, so the `query_memory` server offers these
tools only where a server with `prometheus` in its name is still registered
(`config_std/plugins/sql_query_memory/servers/query_memory/promql.py`):
| Tool | Scope |
|------|-------|
| `search_known_query` | Search for similar PromQL queries before generating a new one |
| `save_successful_query` | Save a verified PromQL query in the cache |
| `mark_query_as_successful` | Increment the success counter of a query in the cache |
| `update_memory_entry` | Update an existing PromQL entry in the cache |
| `delete_memory_entry` | Permanently delete a PromQL entry from the cache |

### QueryMemory SQL — Postgres SELECT Cache

**Package:** `src/memory/sql_query_memory/`  
**Database:** `cached_sql_queries` and `tenant_query_memory_settings` tables in `data/aion.db`  
**Separation:** **no modification** to the PromQL table `cached_queries` nor to the tools `search_known_query` / `save_successful_query`.

**Responsibilities:**
- Store validated **NL question → SQL SELECT** pairs. Saved queries are **personal**: they belong to the user who saved them and to the database they ran on, and are used the same way in classic and project chats
- Hybrid search: normalized request, NL/SQL embedding, SQL fingerprint, keyword fallback
- Filter search and list to the databases the active profile reaches; dedup per (owner, database, fingerprint)

**Owner and database of a query.** Each row of `cached_sql_queries` stores the owner (`user_scope_key` = sanitized chat identifier, `owner_user_id` = `users.id`) and a `database_key` of the form `<mcp server>:<host[:port]>/<database>`. The SQL text does not say where it ran, so the key is derived from the environment the SQL MCP server is started with **for that user** (registry env + personal credentials): a database URL, or `*_HOST` / `*_SERVER` plus `*_DATABASE` / `*_DB`. It never contains user names or passwords. `NULL` means "unknown database" (rows saved before this change): such rows are visible with every profile until saved again. Search and list keep only the keys returned by `profile_database_keys` for the active profile's MCP servers, plus the `NULL` ones. Code: `src/memory/sql_query_memory/database_key.py`, `service.py`; unique constraint `uq_cached_sql_owner_db_fp` (tenant, `user_scope_key`, `database_key`, `sql_fingerprint`).

**Why user + database and not project:** the database a query ran on is what decides whether it can be reused. With this key the same profile connected to two different databases (for example, two users with different personal credentials) keeps the queries apart, while two profiles that reach the same database see the same (personal) queries. In a project chat the agent searches the personal queries of the person asking; lessons useful to every member (JOIN paths, conventions, pitfalls) become Mnemos project notes instead.

**Migration `t8q9w0o048_personal_sql_queries`:** the old shared queries of a memory project (`user_scope_key = __shared__`) were copied to every member and the owner of that project (skipping duplicates by fingerprint), then deleted; every row lost its `project_id` (now nullable); `database_key` stays NULL on old rows. There is no project or drawer selection any more, in chat-ui, cron jobs or the API.

**Tools for SQL QueryMemory:**
There are two sets of tools. Both are in the *SQL query memory* plugin. An agent with only its server has the four simple ones of `query_memory`: search before writing a query, save the one that worked, list, delete. An agent dedicated to a database has the *SQL query memory* plugin, with the **native tools** and a search at every question; the duplicates of the server are then hidden. Users edit and verify their queries in the chat-ui panel.

| MCP Tool | Native Tool | Type / Use |
|----------|-------------|------------|
| `search_known_sql` | `sql_memory_search` | Search the user's validated SQL queries (databases of the active profile) before generating a new one |
| `save_successful_sql` | `sql_memory_save` | Save a working SQL SELECT for the user. The native tool tags it with the database of the last successful execution of the turn; the MCP tool tags it only when the agent reaches exactly one database, otherwise the database stays unknown |
| `list_saved_sql` | `sql_memory_list_saved` | List the user's saved SQL queries |
| - | `sql_memory_update` | Update request, SQL query, or verification status of one of the user's entries |
| `delete_sql_memory_entry` | `sql_memory_delete` | Delete one of the user's saved SQL queries |

No tool takes a project argument. `sql_memory_list_projects` and the MCP `list_sql_projects` were removed.

**Pipeline:** `pre_turn` (inject suggestions) and `post_tool` (optional auto-learn) hooks in `src/runtime/query_memory_hooks.py`.  
**API:** `GET /v1/query-memory/queries?profile=&q=&verified_only=&limit=` returns the caller's own queries (`profile` filters by the databases of that profile); `PATCH` / `DELETE /v1/query-memory/queries/{id}` and `POST .../{id}/use` act only on the caller's own rows (`404` otherwise). Admin: `GET /admin/query-memory/queries?owner=&q=&limit=` lists the queries of every user with their owner (super-admin debug), and `POST .../{id}/verify` / `DELETE .../{id}` act on any row. The legacy `/v1/query-memory/projects*` routes stay until projects phase 6.  
**Agents:** any agent connected to a database, with the *SQL query memory* plugin (native group `sql_query_memory`) and the skill `datasource_memory_protocol`.

Variables: `AION_SQL_QM_*` in `.env.example`.

### Database navigation — two layers {#mempalace-erp-navigation--two-layers-same-project}

For SQL metadata profiles (Postgres/MySQL), database knowledge lives in two independent layers:

| Layer | Tools | Stores |
|-------|-------|--------|
| SQL QueryMemory | `sql_memory_search`, `sql_memory_save`, … | Validated SELECT templates, personal per user and database (`cached_sql_queries`) |
| Mnemos LTM | `memory_recall`, `memory_note` | Navigation lessons: JOIN paths, entry points, pitfalls, conventions. In a project chat, lessons about the project's work go to `scope=project` (shared by the members); in a classic chat, and for facts about the person, `scope=user` |

The project of a turn is the chat's workspace project (`conversations.project_id`), never a value chosen by the client; classic chats have no project memory. See [Mnemos: which memory a chat uses](./mnemos.md#which-memory-a-chat-uses).

The agent protocol is defined in the `datasource_memory_protocol` skill: search QueryMemory first, recall Mnemos navigation notes, run and verify the SQL, then save the SELECT in QueryMemory and the lesson with `memory_note` (without duplicating the SQL text in Mnemos).

<details>
<summary>Legacy design: MemPalace navigation wings (removed)</summary>

:::warning
MemPalace and the files below (`db_navigation_mempalace_hooks.py`, `navigation_memory_service.py`, the `scripts/*mempalace*` helpers) have been removed from the code base. This text is kept only as historical reference for installations migrating from MemPalace; see `scripts/migration/migrate_mempalace_to_mnemos_env.py`.
:::

For SQL metadata profiles (Postgres/MySQL), **SQL QueryMemory** and **MemPalace** share the same **project slug** (UI drawer / `sql_query_project`):

| Project slug (unlimited) | MemPalace wing | Content |
|---------------------------|----------------|-----------|
| `{slug}` from chat-ui / admin | `wing_proj_{slug}` | DB navigation for that project |

The legacy SQL projects behind this section (`sql_query_project`, `display_name`, the shared `default` project) were removed in projects phase 6: saved SQL queries are personal, and projects are the shared workspaces of [Projects](../clients/projects.md).

Stable business facts → **KG** + `wing_aion_system` / `wing_user_*`, not in `wing_proj_*` of other projects.

**Migration:** the old `scripts/migrate_alibr_project_memory.py` helper was removed with the legacy projects (phase 6).

| Layer | Storage | Content |
|-------|---------|-----------|
| SQL QueryMemory | `cached_sql_queries` by owner and database | Validated SELECT |
| MemPalace navigation | `wing_proj_{slug}` | JOINs, entry points, pitfalls |

**Room** in the project wing: `entry_points`, `join_paths`, `pitfalls`, `heuristics`, `limitations`, `discoveries`.

**Pipeline:** `src/runtime/query_memory_hooks.py` and `db_navigation_mempalace_hooks.py` hooks — `pre_turn` inject (complete SQL + skip MemPalace if SQL cache); **no** `post_tool` auto-save by default (`AION_SQL_QM_AUTO_LEARN=0`, `AION_MEMPALACE_NAV_AUTO_LEARN=0`). SQL/nav persistence only via agent tools or post-turn LTM on explicit request.

**Automatic saving (OpenClaw / MemPalace hooks parity):**

| MemPalace Hook (Claude Code) | AION |
|------------------------------|------|
| `mempal_save_hook` (Stop, ~every N messages) | `ltm_orchestrator.extract_and_persist` **after** each assistant response (`AION_LTM_EXTRACT=1`, prompt `ltm_note_extraction`) |
| `mempal_precompact_hook` (PreCompact) | `ltm_orchestrator.precompact_flush` before STM compression |
| `mempalace wake-up` | `wake_up` at start of turn (context header) |
| Chat agent tool | `mempalace_kg_add` / `mempalace_add_drawer` when the user asks "remember" or after a verified lesson — **no regex catcher** server-side |

LTM extraction uses the `ACTIVE_SQL_QUERY_PROJECT` context when present. Server validation in `_apply_persist`: minimum importance (`AION_LTM_MIN_IMPORTANCE`), allowed rooms on `wing_proj_*`.

**Palace per tenant:** `data/mempalace/{tenant_id}/` (override `AION_MEMPALACE_PALACE_PATH` → `MEMPALACE_PALACE_PATH` in the `mempalace` MCP subprocess).

**Audit:** `python scripts/audit_mempalace_project.py --project aion_am --list-wings --dedupe-hint` — flags generic drawers; uses `prune-legacy` API or `navigation_memory_service.prune_legacy_wings` for `alibr` wings and not `wing_proj_*`.

**One-shot bootstrap:** `python scripts/bootstrap_db_navigation_mempalace.py --project default` (option `--dry-run`) imports `db_navigation_map.md` into the wing.

**Skill:** `datasource_memory_protocol` (SQL + navigation), `mempalace_protocol` (wings/LTM for generic profiles), the prompt `ltm_note_extraction` (internal). The `db_navigation_map` skill remains a read-only seed in git (bootstrap ops, not on the metadata profile).

Variables: `AION_MEMPALACE_NAV_*`, `AION_LTM_MIN_IMPORTANCE`, `AION_AGENT_MIN_REASONING_CHARS_WITHOUT_TOOL` in `.env.example`.

```mermaid
flowchart LR
    UI[ProjectSelector slug] --> API[chat API]
    API --> QM[SQL QueryMemory]
    API --> MP[MemPalace wing_proj_slug]
    PG[toolbox-postgres] --> QM
    PG --> MP
```

</details>

---

## Cognitive routing — which system to use?

> This section is addressed to both developers and the LLM model to avoid confusion between systems.

| Question / Request | Correct system | Tool |
|---------------------|-----------------|------|
| "What did we say yesterday?" | Not available to agents: the user reopens the chat from the sidebar | - |
| "Remember my preference X?" / "remember it" (fact) | LTM post-turn + in-turn tool | `memory_note` (agent, `scope=user`); `extract_and_persist` after the turn |
| "How do I connect table A and B?" (Postgres) | Mnemos notes (project notes in a project chat) | `memory_recall` |
| "What is the SELECT for X?" (Postgres) | SQL QueryMemory | `sql_memory_search` |
| "What is the PromQL query for X?" | QueryMemory (PromQL Cache) | `search_known_query` |
| "Save this working PromQL query" | QueryMemory (PromQL Cache) | `save_successful_query` |
| "Save this working SELECT" | SQL QueryMemory | `sql_memory_save` |

## Data flow between the three systems

```mermaid
sequenceDiagram
    participant User as User
    participant API as FastAPI
    participant STM as STM (SQLite)
    participant LTM as LTM (Mnemos)
    participant QM as QueryMemory
    participant LLM as LLM

    User->>API: User message
    API->>STM: Save user message
    API->>LTM: Retrieve LTM context (async)
    API->>LLM: Send message + context
    LLM-->>API: Assistant response
    API->>STM: Save assistant message
    API-->>User: Send response (SSE)
    
    Note over API: After sending response
    
    API->>LTM: Extract LTM (async task)
    API->>QM: Update embeddings (async task)
    LTM->>LTM: Save structured information
    QM->>QM: Insert embedding into DB
```

### Step-by-step

1. **User sends message**
   - Message saved in STM immediately
   - LTM context retrieved for additional context

2. **Agent generates response**
   - Uses STM + LTM context to generate response
   - Response sent to the user (SSE streaming)

3. **Post-turn (async)**
   - LTM extraction: Analyzes the turn, extracts structured information
   - QueryMemory update: Calculates embedding, inserts into the DB

**Important:** Steps 3 are asynchronous and **do not block** the response to the user.

---

## When to use each system

### STM (Short-Term Memory)

**Use STM when:**
- You want recent messages from the current conversation
- You need speed (query < 1ms)
- Chronological order is important
- You want FTS search for keywords

**Do not use STM when:**
- You are looking for information from past conversations
- You need structured information
- You want semantic search

### LTM (Long-Term Memory)

**Use LTM when:**
- You want extracted semantic information
- You need long-term persistence
- You want context from past conversations
- Speed is not critical (seconds OK)

**Do not use LTM when:**
- You need real-time responses
- You want raw unstructured information
- Latency must be < 100ms

### QueryMemory (PromQL Cache)

**Use QueryMemory when:**
- You are about to generate a new Prometheus/PromQL query and want to check if a similar already tested one exists
- You want to save a complex PromQL query to reuse it in the future
- You work with Prometheus metrics and want to avoid syntax errors

**Do NOT use QueryMemory when:**
- You are looking for user facts or preferences → use `memory_recall` (LTM)
- You are looking for anything other than a Prometheus/PromQL query

---

## Architectural trade-offs

### Why not a single database?

A single SQLite database cannot satisfy all requirements:

| Requirement | STM | LTM | QueryMemory | Solution |
|-------------|-----|-----|-------------|----------|
| Speed (< 1ms) | ✅ | ❌ | ❌ | STM |
| Long-term persistence | ❌ | ✅ | ✅ | LTM/QM |
| Semantic structure | ❌ | ✅ | ✅ | LTM/QM |
| Chronological order | ✅ | ❌ | ❌ | STM |
| Semantic search | ❌ | ❌ | ✅ | QueryMemory |

**Decision:** Three separate systems, each optimized for a subset of requirements.

### Why the STM/LTM separation?

**Problem:** If STM and LTM were the same system:

1. **LTM would be slower:** LLM extraction would add seconds of latency to each message
2. **STM would be heavier:** Semantic persistence would increase memory/disk usage
3. **Impossible trade-off:** STM wants speed, LTM wants persistence. Two opposing goals.

**Solution:** Separation allows STM to be fast (no LLM extraction) and LTM to be rich (semantic extraction) without compromise.

### Why a separate QueryMemory?

**Problem:** If QueryMemory were integrated into STM:

1. **Embeddings would increase space:** Each message would have an embedding (several KB)
2. **Semantic search would be slow:** Real-time embedding calculation is expensive
3. **Not cross-session:** STM is for the current conversation, QueryMemory for all sessions

**Solution:** Separate QueryMemory allows:
- Embeddings calculated in the background
- Semantic search without affecting STM
- Cross-session queries

---

## Critical configuration variables

| Variable | Default | Purpose | Trade-off |
|-----------|---------|---------|-----------|
| `AION_UNIFIED_DB` | `1` | Enables the use of the unified database `data/aion.db` for messages/sessions instead of scattered SQLite files | Recommended active; disabling it uses separate history files per session |
| `AION_STM_MAX_TURNS` | `10` | STM messages per turn | More turns = richer context = more tokens = more latency |
| `AION_STM_TOKEN_BUDGET` | `null` | STM token budget | Set a limit to control costs |
| `AION_STM_CONSOLIDATE_EVERY` | `10` | Consolidation every N turns | More consolidation = more cleanup but more overhead |
| `AION_STM_PRUNE_KEEP` | `50` | Messages to keep after prune | Fewer messages = less space but less context |
| `AION_CONTEXT_COMPRESS_ENABLED` | `1` | Enables automatic Claude-style context compression (compaction) if the token budget is exceeded | Requires a synchronous LLM call to compact the context before the turn |
| `AION_LTM_RETRIEVAL` | `1` | Enables LTM retrieval | Disable = faster but less context |
| `AION_LTM_SEARCH_LIMIT` | `5` | Number of LTM results | More results = more context but more tokens |
| `AION_LTM_MIN_IMPORTANCE` | `2` | Minimum importance (1-5) to save an extracted note in LTM | Higher = saves only very important facts and avoids memory clutter |
| `AION_SQL_QM_ENABLED` | `1` | Master switch to enable SQL QueryMemory | Completely disables the SQL query cache system |
| `AION_SQL_QM_AUTO_LEARN` | `0` | Auto-saving of successful PostgreSQL SELECTs in cache (post-tool hook) | Disabled by default to avoid cache pollution; explicit use of tools by the agent is recommended |
| `AION_SQL_QM_DEFAULT_PROJECT`, `AION_SQL_QM_CURRENT_PROJECT`, `AION_SQL_QM_PROJECT_SCOPE_ENFORCE` | — | **Removed, ignored** since projects phase 4: saved SQL queries are personal (per user and database) and the project of a turn comes only from the chat's workspace project | Delete them from `.env` |
| `AION_MEMPALACE_NAV_*` | — | **Legacy, no longer read.** Former MemPalace navigation switches (`_ENABLED`, `_PRE_TURN_INJECT`, `_AUTO_LEARN`) | Removed with MemPalace; navigation lessons now go to Mnemos |

---

## When to enable/disable each system

### STM

**Always active** - it is required for basic agent operation.

**To disable (not recommended):** If you want to reduce disk usage in test deployments.

### LTM

**Enable when:**
- You want the agent to "remember" important information from past conversations
- Response time can be slightly slower (+1-2s for retrieval)

**Disable when:**
- You want maximum speed for each turn
- You do not need semantic persistence
- Test deployments without long-term memory

### QueryMemory (PromQL Cache)

**Enable when:**
- You work with Prometheus/Grafana and want the agent to reuse already verified PromQL queries
- You want to reduce syntax errors in metric queries

**Disable when:**
- You do not use Prometheus/PromQL in your deployment
- You want to reduce space usage (the `cached_queries` table with embeddings occupies space proportional to the number of saved queries)

---

## Source files

| File | Role |
|------|------|
| `src/api/history.py` | STM operations, FTS queries |
| `src/data/history_bridge.py` | Bridge for STM on unified database (`aion.db`) |
| `src/memory/ltm_orchestrator.py` | LTM orchestration, extraction |
| `src/memory/llm_extract.py` | LLM-based extraction via HTTP |
| `src/memory/stm_consolidator.py` | STM cleanup and consolidation |
| `src/memory/context_compressor.py` | Claude-style context compaction/summarization |
| `src/query_memory.py` | QueryMemory PromQL operations |
| `src/memory/sql_query_memory/` | QueryMemory SQL (Postgres) |
| `src/runtime/sql_query_memory_tools.py` | Native in-process tools for SQL QueryMemory |
| `config_std/plugins/sql_query_memory/servers/query_memory/server.py` | MCP server for SQL QueryMemory (`promql.py`: PromQL cache of older installations) |
| `src/runtime/query_memory_hooks.py` | Pre-turn and post-tool hooks for SQL QueryMemory |
| `src/memory/mnemos/` | Mnemos LTM backend (notes, recall, dream cycle) |
| `src/runtime/mnemos_tools.py` | Native `memory_recall` / `memory_note` / `memory_forget` tools |
| `src/api/v1/query_memory.py` | User REST for personal SQL queries (plus legacy project routes) |
| `src/memory/sql_query_memory/database_key.py` | `database_key` of a SQL MCP server for a user; databases reachable by a profile |
| `src/api/admin_query_memory.py` | Admin REST scope and settings |

## Related skills

- `prompts/ltm_note_extraction.md` of the plugin AION Mnemos - Schema for LTM extraction (not a skill)
- `memory_protocol.md` - Protocol for using Mnemos LTM
- `sql_query_memory_protocol.md` - SQL QueryMemory protocol (Postgres)
- `datasource_memory_protocol.md` - Two-layer protocol for SQL QueryMemory and Mnemos navigation notes

---

## Related documents

- [Agent Pipeline Flow](../api-and-runtime/agent-pipeline.md)
- [History and FTS](./chat-history-and-fts.md)
- [Environment variables](../configuration/environment.md)
