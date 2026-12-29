---
title: Projects
sidebar_position: 6
description: Shared workspaces in chat-ui where colleagues chat with common instructions, members and project memory.
---

# Projects

A **project** is a workspace shared with colleagues. The person who creates
it is its **owner**: they write the project instructions and invite other
users, as plain **members** or as **admins**. Admins help the owner run the
project: they have the same rights, except deleting the project and handing
it over. Every member opens their own chats inside the project. Those chats
follow the project instructions and share the project memory, while the
conversations themselves stay private to each member. This page explains how
projects work for users and how they are built, for developers.

## Project settings and members

Project settings are not a modal: clicking the gear in the project page
header (or the gear next to the project stamp in any project chat) opens the
right sidebar. Owner and admins find the **Impostazioni** panel there (name,
description, default visibility of new chats; the owner also has the danger
zone to delete the project) next to the **Membri** tab, so managing members
is one click away. Members without the permission see only the read-only tabs
and can leave the project from **Membri**.

Below the project chats the page shows a compact summary with the number of
chats, documents and members; the action next to each count opens the matching
right-panel tab (or focuses the composer for a new chat). Project settings
stay in the right sidebar, opened by the single settings button (managers
only).

## Shared chats and collaboration

Each chat of a project starts **private** (or with the project's configured
default visibility). Its owner can change it to **Condivisa nel progetto**
from the **Condividi** button in the chat header: every participant of the
project sees it in the **Chat condivise** section, receives live updates and
can send new turns in the same chat (one active turn at a time). The owner can
also create a **public read-only link** outside the platform. The project
owner/admins set the default visibility of new chats in the project settings.
See [Shared chats and collaboration](./chat-sharing.md) for permissions,
realtime events and the public-link security model.

## Who can use projects

Projects need the **Progetti** permission, in the **Chat** column of the
**Autorizzazioni** tab of the admin panel (see
[Groups and permissions](../security/groups-and-permissions.md)). The same
permission lets a user create projects and take part in the ones they are
invited to. Without it, chat-ui hides the **Progetti** button and the API
answers `403 feature_not_allowed`.

| Action | Owner | Admin | Member |
|---|---|---|---|
| See the project, its instructions and members | Yes | Yes | Yes |
| Open chats in the project | Yes | Yes | Yes |
| See other members' chats | only if shared (`visibility=project`) | only if shared | only if shared |
| Share own chat with the project / change visibility | Yes | Yes (own chats) | Yes (own chats) |
| Edit name, description, instructions and documents | Yes | Yes | No |
| Invite and remove members, make them admin or member | Yes | Yes | No |
| Leave the project | No (transfer it first) | Yes | Yes |
| Transfer the ownership, delete the project | Yes | No | No |

A project has one owner and any number of admins. The owner's role never
changes from the members list: transferring the ownership makes another user
the owner, and the previous owner stays as admin.

Only existing, active users who also hold the **Progetti** permission can be
invited. Service accounts cannot join a project.

## Using projects in chat-ui

1. Click **Progetti** in the sidebar, next to **Integrazioni**,
   **Automazioni** and **I miei agenti** (*My agents*).
2. Click **Nuovo progetto**, enter a name, a colour and an optional description. The
   address of the project (its *slug*) is derived from the name and never
   changes.
3. The project page has a right panel, like the one of a chat, with five
   tabs: **Documenti**, **Istruzioni**, **Memoria**, **Membri** and
   **Automazioni** (the last one only with the **Job pianificati**
   permission). It is open
   by default on wide screens; the panel button in the coloured header (or its **X**)
   shows and hides it.
4. In **Documenti**, drop files on the upload area or click it to choose
   them (owner and admins). The uploaded documents are listed below, with a spinner
   while they are being analysed. Every chat of the project can read them:
   see [Project documents](#project-documents).
5. In **Istruzioni**, read how the agent should answer in this project
   (tone, format, topics). The owner (or an admin) clicks **Modifica**: the editor opens
   full size, with a **Scrivi** tab (Markdown) and an **Anteprima** tab
   that shows it formatted (headings, lists, line breaks);
   `Ctrl+S` saves. Members only read. The instructions are the project's
   `SOUL.md`.
6. In **Membri**, the owner or an admin clicks **Invita**: search, tick one
   or more colleagues (or **Seleziona tutti**), choose the **Ruolo**
   (**Membro** or **Admin**) and click **Aggiungi**. Next to each member, the
   shield button makes them admin or member again, and the remove button
   takes them out of the project. Members can leave the project from the same
   tab.
7. In **Automazioni**, click **Nuova automazione** to schedule a recurring prompt that
   runs inside the project: see [Project automations](#project-automations).
8. Write in the box at the top of the project page and press Enter
   (Shift+Enter for a new line). It is the same composer as in a chat: you
   can pick the agent, attach files, change mode or dictate. A new project
   chat opens with your text and files as its first message; from there it is
   a normal chat. While the chat is being prepared (agent, tools), your
   message is already shown with a short status line.

The project list splits **I tuoi progetti** (you own them) from **Condivisi
con te**, most recently used first. Each coloured card shows who owns the project,
what it is about (its description, or the start of its instructions), your
chats, its documents and members, and the last activity; the latest project
of each group is a wider card. **Nuova chat** opens the project ready to type;
the **…** menu has the settings and, for the owner, the deletion. A search box
appears once there are many projects.

On the project page, **Le tue chat** shows your chats of the project with
your project folders, exactly like the **Progetti** section of the sidebar:
create, rename and delete folders, drag chats between folders (or use
**Cartella** in a chat's **⋯** menu), rename and delete chats. Changes made
on the page or in the sidebar show up in both. Inside a project chat, a small
stamp with the colour, initials and name of the project sits next to the chat title and links back to the
project page.

In the sidebar, the **Progetti** section shows your 3 most recently used
projects (the arrow opens the full list). Expand a project to see your chats
in it and your folders of that project; see
[Chat folders](./chat-folders.md#folders-inside-a-project). Project chats are
not listed in the **Chat** section. The **+** next to a project opens a new
chat in that project right away, like **Nuova conversazione** does for a
classic chat: the project name stays in the chat header and above the
composer.

## Project documents

Documents give context to every chat of the project: a contract, a
specification, a price list. Only the owner uploads and deletes them; every
member sees the list and can download the originals.

Inside a project chat, the **File** tab of the right panel shows the same
documents in a **File di progetto** section, under the session files. The
owner can upload from there too (drop files on the box or click **Carica**),
retry a failed extraction and delete a document (with the same confirmation
as on the project page).

After the upload, the text of the document is extracted in the background,
one document at a time. The row shows the progress (**Estrazione: 45 di
200…**), then the number of pages (PDF) or parts (other formats). The agent
can read a document only once its text is extracted.

Each extraction runs in a separate process
(`python -m src.projects.extraction`), so a large or broken file never slows
down or stops the chats. The process is stopped when:

- the owner deletes the document: nothing of it is kept;
- it runs longer than `AION_PROJECT_DOC_EXTRACT_TIMEOUT_SEC` (default 3600
  seconds): the document shows an error and can be retried;
- the API stops: the document stays in progress and its extraction starts
  again at the next start.

If the process fails, the row shows an error and the document can be
retried.

| Format | What is extracted |
|---|---|
| PDF | One text file per page. Scanned pages are read with OCR when an OCR service is configured (`AION_OCR_*`) |
| DOCX, DOC | Paragraphs and tables. `.doc` is converted with LibreOffice first |
| XLSX, XLS | One part per sheet, rows as tab-separated values. `.xls` is converted with LibreOffice first |
| PPTX | One part per slide |
| TXT, MD, CSV, JSON | The text itself |
| PNG, JPG | The text read by OCR (only with an OCR service) |

Long texts without pages are split into parts of about 8000 characters. A
warning on the row explains a partial result: only the first pages were
extracted (page limit), or some pages have no text. A failed extraction can
be retried with the arrow button, for example after OCR is configured.

Deleting a document removes the file and its text. From the next answer the
agent no longer sees it.

Files attached inside a chat stay in that chat: they are never added to the
project documents.

### Limits

The admin sets the limits per tenant (table `project_settings`) in the admin
panel, **Progetti → Impostazioni** (see [Administration](#administration)).
Lowering a limit never removes documents or members already there: only new
uploads and invitations are refused.

| Limit | Default | Error |
|---|---|---|
| Size of one document | 50 MB | `413 project_document_too_large` |
| Documents per project | 200 | `409 project_documents_limit` |
| Total space per project | 1 GB | `409 project_storage_limit` |
| Pages extracted per document | 1000 | Extraction stops, the row shows a warning |
| File types | pdf, docx, doc, xlsx, xls, csv, pptx, txt, md, json, png, jpg | `415 project_document_type_not_allowed` |
| Members per project | 100 | `409 project_members_limit` |
| Length of the instructions (`SOUL.md`) | 12000 characters | `422 project_soul_too_long` |

The same file (same content) cannot be uploaded twice in a project
(`409 project_document_duplicate`, with the name already used). A different
file with a name already in use gets a numbered name, for example
`Contratto (2).pdf`.

## Project memory

The **project memory** holds what the agent learns while working in the
project: conventions, decisions, where data lives, pitfalls. It is a set of
[Mnemos](../memory/mnemos.md) notes shared by every member and used only in
the chats of the project. Classic chats (outside any project) never read or
write it.

In a project chat the agent reads the project memory **and** the personal
memory of the member who is writing. When it saves something, it files facts
about the project's work in the project memory and facts about the person
(preferences, role, habits) in that person's personal memory; when in doubt,
personal. Each note records its **author** (the member whose turn or request
wrote it) and the **agent** that wrote it; notes written before this
change have neither.

| Action on project notes | Owner and admins | Member |
|---|---|---|
| Read and search | Yes | Yes |
| Correct a note (the corrected text replaces the old note) | Yes | Yes |
| Add a note by hand | Yes | No (`403 project_memory_owner_only`) |
| Delete a note | Yes | No (`403 project_memory_owner_only`) |
| Ask the agent to forget a note (`memory_forget`) | Yes | No |

Super-admins count as owners. The agent writes project notes on its own in
the chats of every member.

Saved SQL queries are **not** part of the project: they are personal, per
user and per database, in every chat (see
[SQL QueryMemory](../memory/stm-ltm-and-query.md#querymemory-sql--postgres-select-cache)).

### Memory in chat-ui

- **Memory side panel** of a project chat: the **Progetto** tab (selected by
  default) lists the shared notes with author, agent and date; members can
  correct them, only the owner adds or deletes them. **Tu** shows the
  member's personal notes and **Query SQL** their personal saved queries for
  the active agent. Every view starts with the project's monogram and
  name (a link to the project page) and says whether the open area is shared
  with the members or only yours.
- **Project page**: the **Memoria** tab of the right panel lists all the
  shared notes, with the same rights (members correct, the owner adds and
  deletes).
- **Memorize** button on a message: in a project chat it saves to the
  project memory when you are the owner, otherwise to your personal memory.

Deleting the project deletes its memory.

## Project automations

An automation (scheduled job) runs a prompt on a schedule. There are two
kinds, kept apart:

| Kind | Where you manage it | What a run uses |
|---|---|---|
| Personal | **Automazioni** in the sidebar | Your personal memory and SQL queries; runs are classic chats |
| Project | **Automazioni** tab of the project panel | The project's instructions, documents and memory, plus your SQL queries; runs are your chats of the project |

Both kinds are **private**: only the person who created an automation sees and
manages it, and it runs as that person (agent, credentials, permissions).
The sidebar page lists only personal automations; the project tab lists only
your automations of that project.

- **Who can create one in a project**: a member with both the **Progetti** and
  the **Job pianificati** permissions. **Progetti** alone is not enough.
- **From a chat**: asking the agent to schedule something in a project chat
  creates a project automation; in a classic chat it creates a personal one.
- **Runs**: each run is a chat of the project (in
  `data/projects/<slug>/sessions/`), listed in **Le tue chat** on the project
  page with a calendar icon (hover it for the automation's name). Like the
  scheduled chats outside projects, they are not listed in the sidebar. The automation decides whether every run
  continues the same chat or opens a new one.
- **Automatic pause**: if you leave the project, are removed, or lose the
  **Progetti** or **Job pianificati** permission, your automations of the
  project are paused. The card says why, and the run history shows a
  *skipped* run. You can resume them only once you have the access back.
- **Deleting the project** deletes every automation of the project.
- The limit of automations per user (`AION_CRON_MAX_JOBS_PER_USER`) counts
  personal and project automations together.

## Project settings

The owner and the admins change name, description and colour from the gear button
(**Impostazioni del progetto**). Deleting a project, in the danger zone of the
same dialog (shown to the owner only), deletes its instructions, documents, memory and the chats of every member,
after typing the project name. This cannot be undone.

## Administration

The admin page **Progetti** (admin permission `projects`, see
[Admin UI](./admin-ui.md)) supervises every project of the tenant, whatever
its members: owner, members, documents, storage, chats and last activity. From
the detail an admin renames a project, adds members (as member or project
admin), changes their role or removes them, transfers the ownership, deletes notes of the project memory (hard delete, moderation) and
deletes the whole project. The **Impostazioni** tab holds the
[limits](#limits).

Projects are optional: nobody joins a project automatically, and a new user
starts with no project. Projects are not available on Telegram.

## How it works

### Data

| What | Where |
|---|---|
| Project | `projects` table (`owner_user_id`, immutable `slug`) |
| Members | `project_members` table (`users.id`, role `owner` / `admin` / `member`; no migration, the column is free text) |
| Chats | `conversations.project_id`, set when the chat is created and never changed |
| Instructions | `data/projects/<slug>/context/SOUL.md` |
| Documents | `project_documents` table; files in `data/projects/<slug>/context/docs/`, text in `context/derived/docs/<doc>/pages/pNNNN.txt` |
| Chat files | `data/projects/<slug>/sessions/<chat id>/` |
| Automations | `scheduled_jobs.project_id` (NULL = personal), `scheduled_jobs.pause_reason`; rules in `src/projects/automations.py` |

The single entry point is `src/projects/`: `service.py` holds projects,
members and the access rule, and `workspace.py` holds `SOUL.md`, the prompt
section and the per-turn check, and `documents.py` holds the documents
(limits, files, background extraction, prompt list), and `extraction.py`
is the process that extracts the text. Session folders are explained in
[Session isolation](../security/session-isolation.md).

### Upgrading from the legacy projects

Before phase 6, projects were the "drawers" of the SQL QueryMemory, and every
user joined the shared `default` project automatically. The migration
`w1t2z3r051` (run by the normal upgrade, idempotent) converts them:

- the `default` project is deleted: its chats become classic chats (session
  folders moved to `data/sessions/`). The slug `default` stays reserved;
- memory notes are never lost. Notes of a legacy project that is kept stay
  under the same `project:<slug>` scope, so they are the memory of the
  migrated project as they are. Notes of `default` (written from ordinary
  chats, which all ran in that project) and of project scopes with no
  project any more are moved by the next revision `x2u3a4s052` to the
  **personal memory** of the user whose chat produced them. Notes with no
  source chat left stay in place as `archived` (kept, not read);
- the members and owners of the other legacy projects join the group
  **Progetti (migrazione)**, created with the **Progetti** chat permission,
  so they keep opening their projects (super-admins and service accounts
  excepted). Admins can later move them to their own groups and delete it;
- each legacy project gets its folder `data/projects/<slug>/` and, when it
  had a description, an initial `SOUL.md` written from it;
- the legacy schema is dropped: `projects.display_name`, `datasource_key`,
  `profile_slug`, `scope_mode`, the table `sql_query_project_members`,
  `cached_sql_queries.project_id`, `scheduled_jobs.sql_query_project` and
  the Telegram `project_slug` columns;
- the legacy APIs `/v1/query-memory/projects*`,
  `/admin/query-memory/projects*` and `/v1/project-memory/*` are removed:
  use `/v1/projects*` and `/admin/projects*`.

### Access rule

A user can enter a project when they are a super-admin, or when they hold the
**Progetti** permission **and** are the owner or a member. The rule is checked
on every request and on **every chat turn**: removing a member or revoking the
permission blocks the next turn of their project chats.

### What the agent receives

In a project chat the system prompt gets, right after the agent's own
instructions (its profile):

- the project name, and a note that the project context is readable (never
  writable) with the sandbox read tools under `project/` (`project/SOUL.md`,
  `project/docs/`, `project/derived/`);
- the project instructions (`SOUL.md`), delimited as text written by the
  project owner. They guide tone and format and never override the system
  rules;
- the list of project documents, delimited as data: name, original path
  (`project/docs/...`), state, number of pages and the folder of the
  extracted text (`project/derived/docs/<doc>/pages/`), plus how to search
  one document with `sandbox_grep_content` (`relative_root="project"`,
  `glob_filter="docs/<doc>/pages/*.txt"`). The file name of a hit is the page
  to cite.

The agent reads documents with the tools of the `session_sandbox` MCP server.
An agent without it sees the list but cannot open the documents (accepted
limit, decision D5).

The hash of this section is part of the agent cache key, so an edit of the
instructions, a new document or a document whose text is now ready applies
from the next turn of every member.

The project of the chat also selects the project memory: the backend uses
the project of `conversations.project_id` (primed with
`prime_session_root`); a client cannot pick it per message (the old
`sql_query_project` body field was removed in phase 6 and is ignored if an
old client still sends it). Outside a project chat there is no project
memory, only the personal and global one.

Side threads and sub-agents started from a project chat belong to the same
project.

## API

All routes are under `/v1/projects` and need the `projects` chat feature.
A project the caller cannot enter answers `404` (`project_not_found`). An
action for the managers (owner and admins) attempted by a member answers
`403 project_owner_only` (`403 project_memory_owner_only` for the memory
routes); deleting or transferring the project as an admin answers
`403 project_owner_required`. In the table, **owner** means the owner and the
project admins unless it says **owner only**.

| Method and path | Who | What |
|---|---|---|
| `GET /v1/projects` | user | Projects the caller owns or belongs to, with `last_activity_at` (the caller's latest chat in the project, or the project's update) |
| `POST /v1/projects` | user | Create (`name`, `description`, optional `color`); the caller becomes owner |
| `GET /v1/projects/{slug}` | member | Detail with the caller's `role` (`owner`, `admin`, `member`), `can_manage` and `can_own` (may delete / transfer) |
| `PATCH /v1/projects/{slug}` | owner | Change `name`, `description`, `color`, `default_chat_visibility` |
| `DELETE /v1/projects/{slug}` | owner only | Delete the project and everything it owns |
| `GET` / `PUT /v1/projects/{slug}/soul` | member reads, owner writes | Instructions (`422 project_soul_too_long` over the limit) |
| `GET /v1/projects/{slug}/documents` | member | Documents with state, plus `usage` and `limits` |
| `POST /v1/projects/{slug}/documents` | owner | Upload one file (multipart `file`); answers `status: processing` |
| `GET /v1/projects/{slug}/documents/{id}/download` | member | The original file |
| `POST /v1/projects/{slug}/documents/{id}/retry` | owner | Extract the text again (`409 project_document_processing` while running) |
| `DELETE /v1/projects/{slug}/documents/{id}` | owner | Delete the file and its text |
| `GET /v1/projects/{slug}/members` | member | Members |
| `GET /v1/projects/{slug}/invitable-users` | owner | Users that can be invited |
| `POST /v1/projects/{slug}/members` | owner | Invite (`user_id`, `role`: `member` default or `admin`; `422 invalid_role` otherwise) |
| `PATCH /v1/projects/{slug}/members/{user_id}` | owner | Change the role (`role`: `admin` or `member`); `400 cannot_change_owner_role` for the owner, `404 member_not_found` |
| `DELETE /v1/projects/{slug}/members/{user_id}` | owner, or the member to leave | Remove |
| `POST /v1/projects/{slug}/owner` | owner only | Transfer the ownership (`user_id`); the previous owner stays as admin |
| `GET /v1/projects/{slug}/memory` | member | Project memory counters, plus `can_edit` (the caller may add / delete notes) |
| `GET /v1/projects/{slug}/memory/notes` | member | Notes, newest first (`status=active` default or `all` to include superseded notes, `category`, `limit`, `offset`); each note has `author`, `author_name`, `source_profile` |
| `GET /v1/projects/{slug}/memory/notes/search?q=` | member | Full-text and semantic search in the notes |
| `POST /v1/projects/{slug}/memory/notes` | owner | Add a note (`content`, `category`, `importance`) |
| `PATCH /v1/projects/{slug}/memory/notes/{id}` | member | Correct a note: a new note supersedes the old one (`404 note_not_found`) |
| `DELETE /v1/projects/{slug}/memory/notes/{id}` | owner | Forget a note (`hard=true` removes it) |
| `GET /v1/projects/{slug}/conversations` | member | The caller's own chats of the project; `source` is `scheduled_job` (with `cron_job_name`) for automation runs, null otherwise |
| `POST /v1/projects/{slug}/conversations` | member | Open a chat in the project (optional starting agent in `agent`, or `profile`; default agent otherwise) |
| `GET` / `POST /v1/projects/{slug}/folders`, `PATCH` / `DELETE …/folders/{id}`, `PUT …/conversations/{id}/folder` | member | The caller's own folders of the project, see [Chat folders](./chat-folders.md#api) |

Project automations use the scheduled-jobs API (`/v1/cron-jobs`, needs the
`schedules` chat feature):

| Method and path | What |
|---|---|
| `GET /v1/cron-jobs` | The caller's **personal** jobs only |
| `GET /v1/cron-jobs?project={slug}` | The caller's jobs of that project (`404 project_not_found` without access) |
| `POST /v1/cron-jobs` with `project_slug` | Create a job in the project (`404 project_not_found`, `403 schedules_not_allowed`); the project never changes afterwards |
| `PATCH /v1/cron-jobs/{id}` with `enabled: true`, `POST …/{id}/run-now` | Refused with `403 project_access_lost` / `schedules_not_allowed` while the access is missing |

Jobs carry `project_id`, `project_slug`, `project_name` and `pause_reason`.
A fixed session outside the job's scope answers `400 session_project_mismatch`.

Admin routes (`/admin/projects*`, admin permission `projects`, see
[Groups and permissions](../security/groups-and-permissions.md)):

| Method and path | What |
|---|---|
| `GET /admin/projects` | Every project with `owner`, `members_count`, `documents_count`, `storage_bytes`, `chats_count`, `last_activity_at` |
| `POST /admin/projects` | Create (`name`, `description`, optional `owner_user_id`; default owner = the calling admin) |
| `GET` / `PATCH` / `DELETE /admin/projects/{slug}` | Detail with `members`, rename / describe, delete everything |
| `GET /admin/projects/{slug}/invitable-users` | Users that can be added |
| `POST /admin/projects/{slug}/members`, `DELETE …/members/{user_id}` | Add (`user_id`) / remove a member (the owner cannot be removed) |
| `POST /admin/projects/{slug}/owner` | Transfer the ownership (`user_id`) |
| `GET /admin/projects/{slug}/memory/notes`, `DELETE …/memory/notes/{id}` | Active notes of the project memory; hard delete of one note |
| `GET` / `PUT /admin/project-settings` | Per-tenant limits (`422 invalid_limit`) |

`GET /chat-ui/conversations` accepts `exclude_projects=true` (chat-ui uses it
for the sidebar), and `GET /chat-ui/conversations/{id}` returns `project`
(`id`, `slug`, `name`) for project chats.

The composer on the project page is `ChatWorkspace` in **launcher** mode
(only its composer, no header or dock), bound to an id chosen in the browser
like a classic new chat. The project chat is created with that id
(`POST …/conversations` with `id`; repeating it for the caller's own chat is
a no-op, another chat's id answers `409 conversation_exists`) **before the
first upload**, so attached files land in the project session folder, or at
send. On send the text, the uploaded files and the chosen agent are kept in
memory (`chat-ui/lib/chat/pending-first-message.ts`) and `/c/<id>` sends them
as the first turn once the chat has loaded. Chats with no message (a launch
abandoned after attaching a file) are not listed on the project page or in
the sidebar.
