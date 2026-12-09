---
title: User groups and permissions
sidebar_position: 7
description: Give users access to agent profiles, skills, MCP servers, native tools, admin panel pages and chat-ui functions through groups, with "Concesso" and "Vietato" rules.
---

# User groups and permissions

In AION a user gets **every** permission from their **groups**: accounts have
no personal rules. A user who is in no group with a permission can do
nothing: they see no agent profile, cannot create private profiles or
scheduled jobs, cannot link WhatsApp or Telegram and cannot open the admin
panel. This page is for administrators; the last section is for developers.

## The three states

For each single item a group sets one of three states:

| State | Effect on the members |
|---|---|
| **Concesso** (*Allowed*, green) | Members can use the item |
| **Nessuno** (*None*) | The group says nothing about the item |
| **Vietato** (*Denied*, red) | Members can **never** use the item |

A user can use an item when **at least one** of their groups allows it and
**none** denies it. A denial always wins: if Anna is in *Sales*, which allows
the profile "Generic assistant", and in *Interns*, which denies it, Anna
cannot use it. There are no exceptions: to give it back to one person, move
them out of the group that denies it.

Items are set on four tabs of a group's permissions:

| Tab | Items | What "Concesso" gives |
|---|---|---|
| **Profili** (*Profiles*) | Each agent profile | Chatting and scheduling jobs with the profile; with the **Profili** authorization, editing it in the admin panel |
| **Skill** | Each skill | Adding the skill to the user's [private profiles](../clients/private-profiles.md); with the **Skill** authorization, editing it in the admin panel |
| **MCP** | Each MCP server and each native tool group (web research, memory, …) | Adding it to private profiles; MCP servers can also be turned on and set up in chat-ui **Integrations**; with the **MCP** authorization, configuring the server in the MCP Hub |
| **Autorizzazioni** (*Authorizations*) | Admin panel pages and chat-ui functions | See [Authorizations](#authorizations) |

Skill, MCP and native tool permissions **never limit a profile the user can
use**: if a group allows the profile "Data agent", it works in full even if
it contains a skill or an MCP server the user cannot add by themself. The
MCP servers of the user's profiles always stay available in Integrations, so
the user can enter the credentials those profiles need.

When a client asks for the default profile (`aion_std`) and the user cannot
use it, AION falls back to the first profile the user can use, following the
order in which the user joined their groups. With no usable profile the
request is refused (`403 profile_not_allowed` on the API).

## Groups

- **Every user belongs to at least one group.** Whoever holds the **Gruppi**
  authorization chooses the group in the second step (**Permessi**,
  *Permissions*) of **Nuovo utente** (*New user*) and can change it later
  from the user's **Accessi** (*Access*) dialog. An administrator with
  **Account** but without **Gruppi** creates users without choosing a group:
  they join **Nuovi utenti**. You cannot remove a user's last group or delete
  a group that is the only group of some of its members. A user whose groups
  allow no profile sees a notice in chat-ui asking them to contact an
  administrator.
- **Group identifiers** are created automatically from the name and are not
  shown in the admin panel.
- **Nuovi utenti** (*New users*) is a system group that cannot be deleted.
  It receives the accounts created without a group: users created at their
  first SSO login, users and service accounts created without groups and
  super-admins turned into normal users. It allows nothing until you change
  it.
- **Super-admins** (users with the admin role) are never in a group:
  permissions do not apply to them and they can do everything. Only
  super-admins create other super-admins. Giving the admin role removes the
  user from all groups; removing it puts the user in **Nuovi utenti**.

### Manage groups

1. Open **Accessi → Utenti** (*Access → Users*), select the **Gruppi**
   (*Groups*) tab and click **Nuovo gruppo** (*New group*).
2. Click the members icon of the group and select the accounts.
3. Click the shield icon (*permissions*) and set **Concesso** or **Vietato**
   on the items of each tab. Use the search box, the **Solo impostati**
   (*Only set*) filter and the bulk buttons to work on many items at once.

When a group allows an item that another group of the same users denies,
the **Gruppi** tab shows a small warning (*permessi incoerenti*). Open it to
see each item, the groups involved and the users affected: they cannot use
the item, because the denial wins.

To see what one user can do, open the **Account** tab and click the
**Accessi** (*Access*) icon of the user: the dialog shows the user's groups
(changeable with the **Gruppi** authorization) and, for each tab, which items
the user can use and which group allows or denies each one.

Changes apply at the user's next request; nobody needs to log in again.

## Authorizations

The **Autorizzazioni** tab is a table: one row per resource and two columns,
**Pannello admin** (*Admin panel*) and **Chat**. They are two separate
permissions on the same resource: the first lets the user **manage** it in
the admin panel, the second lets the user **use** it by themself in chat-ui.
"—" means that the resource has no permission in that panel.

| Resource | Pannello admin | Chat |
|---|---|---|
| **Profili** | Page **Profili**: create profiles and edit the ones allowed in the **Profili** tab (or created by the user) | Create and edit [private profiles](../clients/private-profiles.md) |
| **Skill** | Page **Skill**: create skills, edit the ones allowed in the **Skill** tab (or created by the user), review drafts | — |
| **MCP** | **MCP Hub**: configure the servers allowed in the **MCP** tab. Installing and removing servers stays with super-admins | — |
| **Progetti** (*Projects*) | Page **Progetti**: every project, its members and (later) the project limits | Create projects and take part in the ones the user is invited to |
| **Job pianificati** (*Scheduled jobs*) | Page **Job pianificati**: every job and the scheduler switch | Create and manage one's own jobs from chat-ui, also by asking the agent |
| **WhatsApp** | Page **WhatsApp** | Link one's WhatsApp number |
| **Telegram** | Page **Telegram** | Link Telegram and create personal assistants |
| **Account** | Tab **Account** of the Users page | — |
| **Gruppi** (*Groups*) | Tab **Gruppi** (groups, members, permissions, conflicts) and choosing the groups of any account | — |
| **Accesso** (*Sign-in*) | Tab **Accesso** (login mode, SSO, 2FA policy, new accounts) and the SSO migration | — |
| **Account di servizio** (*Service accounts*) | Page **Account di servizio** | — |
| **Impostazioni** (*Settings*) | Page **Impostazioni**: models, memory, web, speech, sandbox, SMTP, file server | — |
| **Osservabilità** (*Observability*) | Metrics, feedback, diagnostics, system | — |

A user can open the admin panel only when at least one admin permission is
allowed (and not denied). Everybody who can open it also sees **Panoramica**
(*Overview*) and **Sicurezza** (*Security*). The former **Memoria** page only
managed projects and is now the **Progetti** page, which needs the
**Progetti** permission.

The **Progetti** chat permission gates the project workspaces of chat-ui
(`/v1/projects*`, including the project memory). chat-ui no longer has a
memory-project selector: saved SQL queries are personal and classic chats
use only personal memory.

The Prometheus / OpenTelemetry / Opik settings of the **Metriche**
(*Metrics*) page need **Osservabilità**, even for users with
**Impostazioni**; the scheduler switch of **Job pianificati** follows the
admin **Job pianificati** permission.

### What "Profili", "Skill" and "MCP" let a user manage

In the admin panel these permissions do not open every item: a user who is
not a super-admin sees and edits only

- the items their groups allow in the matching tab (**Profili**, **Skill**,
  **MCP**), and
- the profiles and skills they created themself (the creator keeps them even
  if no group allows them yet; to *use* a new profile in chat, a group must
  still allow it in the **Profili** tab).

In the profile editor they can add only skills, MCP servers and native tool
groups they may use themself; items already in the profile stay as they
are.

### Groups their members can edit

Every group has the switch **I membri possono modificare questo gruppo**
(*Members can edit this group*), off by default. When it is off, a member
who holds **Gruppi** sees the group (marked *Tuo gruppo*) but cannot change
its permissions, members or name, so nobody can grant themself permissions
through their own group. Turn it on only for groups whose members are
trusted to manage it. Nobody can add themself to a group.

### What a user with "Account" and "Gruppi" can do

They can manage users and groups and give **any** permission, with these
exceptions, enforced by the backend (`403 permission_denied` with a
`reason`):

| Not allowed | `reason` |
|---|---|
| Change their own account or groups | `self` |
| Change a group they belong to (unless the group has **I membri possono modificare questo gruppo** on), or join a group | `own_group` |
| Change a super-admin (account, password, 2FA, SSO identities) | `superadmin_target` |
| Give or remove the super-admin role | `admin_role_reserved` |
| Choose the groups of an account without the **Gruppi** authorization | `groups_permission_required` |

## For developers

**Storage**:

| Table | Content |
|---|---|
| `user_groups` | One row per group (`slug` unique per tenant, derived from the name; the system group has slug `new-users`; `members_can_edit`, migration `n2k3q4i042`) |
| `user_group_members` | `group_id` ↔ `user_id` (`users.id`) |
| `access_grants` | Rules of a group: `subject_type="group"`, `subject_id`, `resource_type`, `resource_id` (exact id), `action` (`allow` / `deny`) |
| `managed_resources` | Who created a profile or a skill from the admin panel (`resource_type` `profile` / `skill`, `resource_id`, `created_by` = `users.id`; migration `o3l4r5j043`) |

Migration `m1j2p3h041` introduced this model: it deleted every older rule
(personal rules, "no rule = no limit" allow-lists, the legacy
`user_profile_access` rows), created **Nuovi utenti**, removed super-admins
from groups and put every other user without a group in **Nuovi utenti**.

**Resource types and ids**:

| `resource_type` | Ids |
|---|---|
| `profile`, `skill`, `mcp_server`, `native_tool_group` | Exact slugs / names from the catalogues |
| `admin_section` | `profiles`, `skills`, `mcp`, `projects`, `schedules`, `whatsapp`, `telegram`, `accounts`, `groups`, `signin`, `service_accounts`, `settings`, `observability` (`src/access/admin_areas.py` `AREAS`) |
| `chat_feature` | `private_profiles`, `schedules`, `whatsapp`, `telegram`, `projects` (`src/access/policy.py` `CHAT_FEATURES`) |

**Code**:

- `src/access/principal.py` builds the caller's `Principal`: roles from the
  database, groups, usable ids per type (allowed by a group, denied by
  none) with a short cache (`AION_ACCESS_CACHE_TTL_SEC`, default 15 s).
  Super-admins and identities without a `users` row are `unrestricted`.
- `src/access/policy.py` holds the decisions (`can`, `resolve_profile_for`,
  `filter_profiles`, `admin_areas`, `can_use_feature`, `chat_features`).
  Chat, cron, Telegram, WhatsApp, A2A and the agent factory all go through
  it.
- `src/access/store.py` writes groups, memberships and rules and enforces
  the membership invariants (`GroupRequired`, `SuperadminNotAllowed`,
  `SystemGroupProtected`). Every write invalidates the affected users.
- `src/access/catalog.py` lists the ids that can go in a rule, per type
  (`admin_section` and `chat_feature` keep the order of the
  **Autorizzazioni** table).
- `src/access/mcp_filter.py` computes the MCP servers a user can set up in
  Integrations (`configurable_mcp_servers`).
- `src/access/admin_areas.py` defines the admin permissions and the **route
  table**: every `/admin/*` request (method + path) maps to one or more
  permissions, to every panel user (dashboard, memory, security, profile
  list) or to super-admin only (one-click update, installing / removing MCP
  servers, market, integrity repair). `require_admin_role` applies it to
  every admin router; an unmapped route is super-admin only and
  `src/test/test_admin_rbac.py` fails when a new route is not in the table.
  A few reads are shared (user list, group list, a user's groups, effective
  access, rule catalogue, SMTP status, skill list, MCP catalogues).
- `src/access/manage.py` scopes the `profiles`, `skills` and `mcp`
  permissions: `manageable_ids` / `ensure_can_manage`
  (`403 resource_not_manageable`), `record_created` / `forget` / `rename`
  on `managed_resources`, and `ensure_profile_items_allowed`
  (`403 resource_not_allowed` with the refused `items`). `GET
  /admin/profiles`, `GET /admin/registry` and `GET /admin/mcp-integrations`
  flag each item `manageable`; `GET /admin/skills` returns only manageable
  skills (allowed, created, drafts).
- `src/api/chat_features.py` turns a refused chat feature into
  `403 feature_not_allowed` (`require_chat_feature` dependency) on
  `/cron-jobs*` (except `/status`), `/v1/me/whatsapp` (status, link code),
  `/v1/me/telegram` (status, link, bots); unlinking stays possible. Private
  profiles check it in `src/access/private_profiles.py` (`can_create`:
  create, update, duplicate, wizards; `403 private_profiles_not_allowed`).
  The agent's cron tools (`src/runtime/cron_tools.py`) refuse with a
  message for the model.
- `/admin/settings` is checked per key: `GET` returns only the keys of the
  caller's permissions (plus a few non-secret dashboard keys); `POST`
  requires the permission of each **changed** key (`AION_PROMETHEUS_*`,
  `AION_METRICS_*`, `AION_OTEL_*`, `AION_OPIK_*`, `OPIK_*` = observability,
  `AION_CRON_ENABLED` = schedules, everything else = settings) and is a
  partial update.
- `src/access/escalation.py` holds the anti-escalation checks
  (`can_assign_groups` / `ensure_can_assign_groups` for the `groups`
  permission).
- New accounts: `POST /admin/users` requires `group_ids` for normal users
  when the caller holds `groups`; without it `group_ids` must be empty and
  the user joins **Nuovi utenti**. Service accounts and the SSO first login
  (`src/auth/sso/provisioning.py`) without groups join **Nuovi utenti** too.

**Admin API** (permission **Gruppi** unless noted; `src/api/admin_groups.py`):

| Method and path | Purpose |
|---|---|
| `GET` / `POST /admin/groups` | List (with `is_system`; also readable with **Account** / **Account di servizio**) / create groups |
| `GET` / `PATCH` / `DELETE /admin/groups/{id}` | Detail (members, rules) / rename / delete (`409 system_group`, `409 group_required`) |
| `PUT /admin/groups/{id}/members` | Replace members (`{"user_ids": [...]}`; `409 superadmin_no_groups`, `409 group_required`) |
| `GET` / `PUT /admin/groups/{id}/rules` | Group rules |
| `GET` / `PUT /admin/users/{id}/groups` | A user's groups (`{"group_ids": [...]}`, at least one; `GET` also with **Account**) |
| `GET /admin/users/{id}/effective-access` | Per type: usable ids and, for each item a group mentions, `state` with `allowed_by` / `denied_by` group names (also with **Account**) |
| `GET /admin/access/catalog` | Ids that can go in a rule, per type (also with **Account**) |
| `GET /admin/access/conflicts` | Items allowed by one group and denied by another group of the same users, with the groups and the affected users |

Rules are sent as
`{"rules": {"profile": {"allow": ["a"], "deny": ["b"]}, "admin_section": {"allow": ["profiles"]}, "chat_feature": {"allow": ["telegram"]}}}`
with the keys `profile`, `skill`, `mcp_server`, `native_tool_group`,
`admin_section` and `chat_feature`. Only the keys present change; `null`
clears a type. Ids are exact: unknown ids (including the old area names
`access`, `agents`, `external`), `*` and patterns return `422
unknown_resources`, other types `422 resource_type_not_editable`. An id both
allowed and denied in one group is stored as denied. Every change is written
to the audit log (`group.*`, `user.groups.update`).

**User API**:

- `GET /auth/me` returns the user's `groups` (slugs), `permissions`
  (`<resource_type>:<id>:<action>`, for example `profile:coding_workspace:use`,
  `chat_feature:telegram:use` or `admin_section:profiles:write`),
  `admin_access` (may the user open the admin panel), `admin_areas`
  (`{"profiles": "write", ...}`) and `chat_features` (`["schedules", ...]`).
- `POST /auth/login` with `client=admin` and the SSO login of the admin panel
  answer `403 admin_panel_not_allowed` to users without admin permissions.
- `POST /auth/sso/admin-handoff` (chat token only) turns the chat-ui session
  into a one-time code (60 s) for the admin-ui (`/login/sso#code=…`,
  exchanged with `POST /auth/sso/exchange`): the **Pannello admin** item of
  the chat-ui profile menu opens the panel without a second login.
- `GET /v1/me/access` returns, per type, `limited` and `allowed` (usable ids;
  `null` = everything, for super-admins) and `chat_features`. For
  `mcp_server` it also returns `configurable`: the servers the user can set
  up in Integrations (allowed servers plus the servers of their profiles).

Clients use them to hide what the user cannot use; the backend always checks
again. In `/v1/integrations` turning on, saving credentials or starting OAuth
for a server that is not configurable returns `403 mcp_server_not_allowed`;
turning a server off is always possible.
