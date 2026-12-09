---
sidebar_position: 3
title: Projects and long-term memory
description: How project notes (shared by the members of a project) and personal saved SQL queries (per user and database) form the structured long-term memory.
---

# Long-Term Memory (LTM) and Projects

A **Project** in AION is a shared workspace ([Projects](../clients/projects.md)): members open chats inside it, and what the agent learns about the project's work in those chats is kept as **project notes** shared by the members. Validated SQL queries are a separate, **personal** memory: they belong to the user who saved them and to the database they ran on, in classic and project chats alike. This document describes how the structured **Long-Term Memory (LTM)** works for data-oriented profiles, how it relates to projects, and how data is stored and extracted using **Mnemos**. It is for developers and administrators working with data-oriented profiles.

---

## Architecture and Components

Structured long-term memory consists of two independent layers:

```mermaid
flowchart TD
    subgraph "AION Unified DB (SQLite - data/aion.db)"
        Users[users] -->|1 to N, per database_key| Cache[cached_sql_queries]
        Proj[projects] -->|1 to N| Notes[ltm_notes: scope=project]
        Users -->|1 to N| UNotes[ltm_notes: scope=user]
    end

    Chat["Project chat (conversations.project_id)"] -->|project slug| Notes
    Chat -->|chat user| UNotes
    Chat -->|chat user + profile databases| Cache
```

### 1. SQL QueryMemory (SQL Templates)
Saved in `data/aion.db` in `cached_sql_queries` table, one owner per row (`user_scope_key`, `owner_user_id`) and one `database_key` (`<mcp server>:<host[:port]>/<database>`, NULL when unknown).
- Stores validated SQL SELECT templates (intent $\rightarrow$ parameterized SQL).
- Search and list are limited to the caller's own queries on the databases the active profile reaches.
- Injected into the turn context on cache hits via `src/runtime/query_memory_hooks.py`.
- Managed via tools: `sql_memory_search`, `sql_memory_save`, `sql_memory_update`, `sql_memory_delete`, `sql_memory_list_saved`.
- Details: [STM, LTM and QueryMemory](./stm-ltm-and-query.md#querymemory-sql--postgres-select-cache).

### 2. Mnemos Notes (Knowledge & Navigation)
Saved in `data/aion.db` in `ltm_notes` table. In a **project chat**, lessons about the project's work use `scope_type='project'` (key: project slug) and are shared by the members; facts about the person use `scope_type='user'`. In a **classic chat** there is no project memory: notes are personal (`user`) or `global`.
- Stores concise domain knowledge, JOIN paths, conventions, and pitfalls.
- Each note records its `author` and `source_profile`.
- Recalled via hybrid FTS5 + embedding search using `memory_recall`.
- Created via `memory_note` (in-turn) or automatic post-turn extraction (`ltm_note_extraction`).
- Details: [Mnemos](./mnemos.md#which-memory-a-chat-uses).

---

## Memory Life Cycle (Workflow)

### 1. Pre-Turn (Context Injection)
At the beginning of each turn:
1. **Mnemos Wake-up**: Loads relevant user notes, plus the project notes in a project chat, into context.
2. **QueryMemory Search**: Checks the user's cached SQL templates (databases of the active profile) matching the user prompt.
3. If cached SQL is found, it is injected as `QueryMemory — server cache` with execution guardrails.

### 2. In-Turn (Exploration & Persistence)
1. The agent searches existing knowledge (`sql_memory_search` + `memory_recall`).
2. Explores metadata (`list_tables`, `execute_sql`).
3. When a reusable path or convention is verified:
   - Saves parameterized SQL with `sql_memory_save`.
   - Saves concise lessons with `memory_note` (`scope="project"` in a project chat for the project's work; `scope="user"` otherwise).

### 3. Post-Turn (Automatic Extraction)
When `AION_LTM_EXTRACT=1`, the background extractor analyzes the turn:
1. Evaluates if new durable knowledge was created.
2. Persists notes via `mnemos_orchestrator.apply_extraction()` when importance $\ge$ `AION_LTM_MIN_IMPORTANCE`.

---

## Environment Variables

- `AION_LTM_EXTRACT`: Enables automatic post-turn extraction (`1` or `0`).
- `AION_LTM_MIN_IMPORTANCE`: Minimum importance level to save information (default: `2`).
- `AION_MNEMOS_NATIVE_TOOLS`: Enables native Mnemos tools `memory_recall`, `memory_note`, `memory_forget` (`1` or `0`).
- `AION_SQL_QM_AUTO_LEARN`: Cache auto-saving of successful SELECTs (default: `0`).

### Related Documents
- [Mnemos Architecture](./mnemos.md)
- [STM, LTM, and QueryMemory](./stm-ltm-and-query.md)
- [Chat history and FTS search](./chat-history-and-fts.md)
- [Environment variables](../configuration/environment.md)
