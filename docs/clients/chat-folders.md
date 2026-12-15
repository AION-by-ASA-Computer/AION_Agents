---
title: Chat folders
sidebar_position: 4
description: Group chat-ui conversations, and project chats, into personal folders, with drag and drop in the sidebar.
---

# Chat folders

**Chat folders** let each user group their conversations in the chat-ui
sidebar. They are purely organisational: a folder does not change the agent's
context, memory or agent. Projects are the feature that does that, and they
are a separate concept.

The first section ([User flow](#user-flow)) is for end users. The rest
describes the API, the storage and the sidebar implementation.

## User flow

Folders live in the **Chat** section of the sidebar, above the chats that
are in no folder.

- **Create a folder**: click **+** next to **Chat** in the sidebar, type a
  name and press Enter. Names are unique per user (case does not matter) and
  at most 128 characters long.
- **Move a chat**: drag it from the sidebar onto a folder. You can also open
  the chat's **⋯** menu and point at **Cartella** ("Folder"): the list of
  folders opens beside it, then click a folder. At the bottom of that list,
  **Nuova cartella** ("New folder") creates a folder and moves the chat into
  it in one step. Clicking or tapping the item opens the list too, so this
  works with the keyboard and on touch screens, where drag and drop is not
  available.
- **Take a chat out of a folder**: drag it onto the **Chat** section, or
  choose **Togli dalla cartella** ("Remove from folder") in the same list.
- **Rename or delete a folder**: use the folder's **⋯** menu. Deleting a
  folder **keeps its chats**: they go back to the **Chat** section.

New chats, chats coming from Telegram or WhatsApp and every chat created
before this feature have **no folder**. Each user has at most 200 folders,
counting classic and project folders together.

Sidebar order: **Fissate** ("Pinned"), then **Progetti** (see
[Projects](./projects.md)), then **Chat**. Click a section title to collapse
or expand that section. The choice is remembered in the browser, and so is
the open/closed state of each folder. Collapsed sections open automatically
while you search. A collapsed **Chat** header still accepts dropped chats.

### Folders inside a project

Project chats can be organised the same way. Expand a project in the
**Progetti** section: click the folder **+** on the project row to create a
folder, then drag the project's chats onto it or use **⋯ → Cartella**. To
take a chat out of a folder, drag it onto the project row or onto the dashed
**Rilascia qui per togliere dalla cartella** strip that appears below the
folders while you drag: the chat stays in the project. Rules:

- Folders have **one level** only: no folder inside a folder.
- A project folder holds only chats of **that** project, and a classic folder
  never holds project chats. Drag and drop enforces it (a project chat cannot
  be dropped outside its project; moving chats between projects is not
  supported) and so does the API.
- Folders are personal, like the chats: other members never see them.
- The same name can be used once per project and once among classic folders.
- Deleting the project deletes its folders.

Pin a chat from its **⋯** menu (**Fissa chat**; **Rimuovi dalle fissate**
to undo). A pinned chat is listed only under **Fissate**, with a pin icon,
even when it is in a folder. The folder's counter still includes it.

## Data model

Migration `i7f8l9d037` adds the following and merges the two previous Alembic
heads (`f3a4b5c034`, `h6m7r8g036`):

| Table / column | Notes |
|----------------|-------|
| `chat_folders` | `id` (uuid), `tenant_id`, `user_id` (same identity as `conversations.user_id`), `project_id`, `name`, `position`, `created_at`, `updated_at`. Unique `(tenant_id, user_id, project_id, name)` (`uq_chat_folders_scope_name`). |
| `chat_folders.project_id` | Nullable FK to `projects.id`, `ON DELETE CASCADE`, indexed. `NULL` = classic folder; otherwise a folder of that project (migration `r6o7u8m046`). |
| `conversations.folder_id` | Nullable FK to `chat_folders.id`, `ON DELETE SET NULL`, indexed. `NULL` = no folder. |

The migration needs no backfill, because every existing chat stays `NULL`.
On SQLite, `src/data/bootstrap.py` also patches the column on databases
created by `create_all` before the migration ran.

Migration `r6o7u8m046` adds `chat_folders.project_id` and widens the unique
constraint to the scope. On SQLite the table is rebuilt; the chats' folder
links are saved first and restored afterwards, because the rebuild would
otherwise trigger `ON DELETE SET NULL`. `bootstrap.py`
(`_sqlite_patch_chat_folders_scope`) applies the same rebuild to databases
created without migrations.

## API

The endpoints are in `src/api/chat_folders.py`, under the `/chat-ui` prefix.
Authentication is the chat token or an API key with the `conversations:*`
scopes. A folder or chat of another user answers `404`.

| Method | Path | Body | Result |
|--------|------|------|--------|
| `GET` | `/chat-ui/folders` | — | `{data: [{id, name, position, conversation_count, created_at, updated_at}]}` in sidebar order |
| `POST` | `/chat-ui/folders` | `{name}` | `201` with the new folder, added last |
| `PATCH` | `/chat-ui/folders/{id}` | `{name?, position?}` | Updated folder |
| `DELETE` | `/chat-ui/folders/{id}` | — | `{deleted: true, released_conversations: n}`; the chats go back to no folder |
| `PUT` | `/chat-ui/conversations/{id}/folder` | `{folder_id: string \| null}` | `{id, folder_id}` |

Errors are returned in `detail`:

- `folder_name_taken` (`409`)
- `folder_limit_reached` (`409`)
- `folder_name_required` (`422`)
- `folder_name_too_long` (`422`)
- `folder_not_found` (`404`)

`conversation_count` counts the chats that the sidebar lists: not archived,
no side threads and no branches.

Moving a chat does **not** change `updated_at`, so filing a chat does not
move it to the top of the list.

The `/chat-ui/folders*` routes only see **classic** folders
(`project_id IS NULL`). Project folders have their own routes under
`/v1/projects/{slug}` (project member, `projects` chat feature); they reuse the
same logic in `src/api/chat_folders.py` with `project_id` set, so the same
errors apply:

| Method | Path | Body | Result |
|--------|------|------|--------|
| `GET` | `/v1/projects/{slug}/folders` | — | `{data: [...]}`, the caller's folders of the project |
| `POST` | `/v1/projects/{slug}/folders` | `{name}` | `201` with the new folder |
| `PATCH` | `/v1/projects/{slug}/folders/{id}` | `{name?, position?}` | Updated folder |
| `DELETE` | `/v1/projects/{slug}/folders/{id}` | — | `{deleted: true, released_conversations: n}` |
| `PUT` | `/v1/projects/{slug}/conversations/{id}/folder` | `{folder_id: string \| null}` | `{id, folder_id}` |

Filing a chat into a folder of another scope answers `404 folder_not_found`;
moving a chat that is not in that project answers `422
folder_project_mismatch`. `GET /v1/projects/{slug}/conversations` returns
`folder_id` for each chat.

`GET /chat-ui/conversations` now returns `folder_id` for each item and
accepts a `folder_id` filter. Pass a folder id to list that folder, or
`none` to list chats without a folder. Without the filter it lists all chats,
as before. `GET /chat-ui/conversations/{id}` also returns `folder_id`.

## Sidebar implementation

The sidebar is built from these files:

- **`chat-ui/lib/shell/use-chat-folders.ts`**: loads the folders and reloads
  their counts whenever the main list refreshes. It also loads the chats of
  **expanded** folders with `folder_id=<id>` (up to 200). This is needed
  because the main list holds only the 80 most recent chats. Moves are
  optimistic: the chat moves at once and is restored if the API call fails.
- **`chat-ui/lib/shell/use-collapsed-sections.ts`**: stores which sections
  are collapsed, in localStorage (`useSyncExternalStore`, so hydration is
  safe).
- **`chat-ui/components/layout/ThreadSidebar.tsx`**: contains
  `SidebarSection`, `FolderRow` and `FolderNameInput`. Drag and drop uses the native HTML5 API
  with the MIME type `application/x-aion-conversation`, so no extra
  dependency is needed. Folder headers and the **Chat** section are drop
  targets. Project chats use `application/x-aion-project-conversation-<slug>`,
  so they can only be dropped inside their own project; the innermost drop
  zone wins (`stopPropagation`). `FolderSubmenu` is the **⋯ → Cartella**
  list, with the inline "create and move" field.
- **`chat-ui/lib/shell/use-sidebar-projects.ts`**: the **Progetti** section:
  the caller's projects by latest activity (`last_activity_at`, first 3
  shown) and, for expanded projects only, their folders and the caller's
  chats.
- **`chat-ui/lib/api/aion.ts`**: contains the API helpers `listChatFolders`,
  `createChatFolder`, `updateChatFolder`, `deleteChatFolder` and
  `moveConversationToFolder`; `chat-ui/lib/api/projects.ts` has the project
  equivalents (`listProjectFolders`, `createProjectFolder`,
  `renameProjectFolder`, `deleteProjectFolder`, `moveProjectConversation`).
- **`chat-ui/lib/i18n/locales/*.json`**: holds the strings under
  `sidebar.folders.*`.

The API already supports `position`, but the sidebar does not yet let users
reorder folders by dragging them.

Tests are in `src/test/test_chat_folders.py` (CRUD, moving chats, per-user
isolation, the migrations and the SQLite bootstrap rebuild) and
`src/test/test_project_chat_folders.py` (project scope: CRUD, same name in
different projects, no cross-project filing, privacy, cleanup on project
deletion).
