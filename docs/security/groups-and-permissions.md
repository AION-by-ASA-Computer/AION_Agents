---
title: User groups and permissions
sidebar_position: 7
description: Give users access to agent profiles, plugins, native tools, admin panel pages and chat-ui functions through groups and personal permissions, with "Concesso" and "Vietato" rules.
---

# User groups and permissions

In AION a user gets permissions from two places: their **groups** and their
own **personal permissions**. A personal permission always wins over the
groups. A user with no permission can do nothing: they see no agent profile,
cannot create private profiles, scheduled jobs or API keys, cannot link
WhatsApp or Telegram and cannot open the admin panel. This page is for
administrators; the last section is for developers.

## The three states

For each single item a group sets one of three states:

| State | Effect on the members |
|---|---|
| **Concesso** (*Allowed*, green) | Members can use the item |
| **Nessuno** (*None*) | The group says nothing about the item |
| **Vietato** (*Denied*, red) | Members can **never** use the item |

Between groups a denial always wins: a user can use an item when **at
least one** of their groups allows it and **none** denies it. If Anna is in
*Sales*, which allows the profile "Generic assistant", and in *Interns*,
which denies it, Anna cannot use it through her groups.

## Personal permissions

A user can also have **personal permissions**, set from their **Accessi**
(*Access*) dialog. They use the same items and the same three states; the
middle state is called **Eredita** (*Inherit*): the groups decide.

| Personal permission | Result |
|---|---|
| **Eredita** | What the groups decide (see above) |
| **Concesso** | The user can use the item, **even if a group denies it** |
| **Vietato** | The user can **never** use the item, **even if a group allows it** |

To give "Generic assistant" back to Anna only, set it to **Concesso** among
her personal permissions: she can use it, the other interns still cannot.
Personal permissions are meant for exceptions; for permissions shared by
many people, prefer a group.

An exception is never silent:

- in the **Accessi** dialog every item shows what the groups decide under its
  name; when the personal permission reverses it, that line is struck
  through and the row is marked **Sovrascrive i gruppi** (*Overrides
  groups*);
- in the **Gruppi** tab, **Verifica permessi** (*Review permissions*, see
  below) lists every personal permission that reverses the user's groups,
  with a link to the user;
- the **Account** tab shows the number of personal permissions of each user.

Items are set on three tabs, the same for group and personal permissions:

| Tab | Items | What "Concesso" gives |
|---|---|---|
| **Profili** (*Profiles*) | Each agent profile | Chatting and scheduling jobs with the profile; with the **Profili** authorization, editing it in the admin panel |
| **Plugin** | Each [plugin](../configuration/plugins.md) (its skills, MCP servers and native tools together) and each native tool group that belongs to no plugin | Adding it to the user's [private profiles](../clients/private-profiles.md); its MCP servers can also be turned on and set up in chat-ui **Integrations**; with the **Plugin** authorization, configuring it in the admin panel |
| **Autorizzazioni** (*Authorizations*) | Admin panel pages and chat-ui functions | See [Authorizations](#authorizations) |

Plugin and native tool permissions **never limit a profile the user can
use**: if a group allows the profile "Data agent", it works in full even if
it contains a skill or an MCP server the user cannot add by themself. The
MCP servers of the user's profiles always stay available in Integrations, so
the user can enter the credentials those profiles need.

When a client asks for the default profile (`aion_std`) and the user cannot
use it, AION falls back to the first profile the user can use: first the
profiles allowed by a personal permission, then the ones of the groups in
the order the user joined them. With no usable profile the request is
refused (`403 profile_not_allowed` on the API).

### Older rules on skills and MCP servers

Before plugins, permissions were set on single skills and single MCP servers.
Those rules **stay valid and are not changed by the update**: nobody gains or
loses access.

- In the **Plugin** tab, a plugin whose parts all have the same older rule shows
  that state. When only some parts have one, or they differ, the row says so.
- As soon as you choose a state for the plugin, it covers all its parts and the
  older rules of that group (or user) on them are removed when you save.
- Between groups nothing changes: a denial of one part, old or new, still wins.

The older authorizations work the same way: **Solo skill (precedente)** and
**Solo server MCP (precedente)** each open their half of the **Plugin** page.
They are listed only where they are in use; for new permissions use **Plugin**.

## Groups

- **Groups are optional.** A user may be in any number of groups, or in
  none and work with personal permissions only. Whoever holds the **Gruppi**
  authorization chooses groups and personal permissions in **Nuovo utente**
  (*New user*, steps **Gruppi** and **Permessi**) and changes them later from
  the user's **Accessi** (*Access*) dialog. An administrator with **Account**
  but without **Gruppi** creates users without choosing: they join the
  default group, if there is one. A user who can use no profile sees a
  notice in chat-ui asking them to contact an administrator.
- **Default group**: at most one group can be the default (star and tinted
  row in the list; switch **Gruppo predefinito** in the group form). New
  accounts join it: users created without choosing groups and users created
  at their first SSO login. Turning the switch on for a group turns it off
  for the previous one. Without a default group new accounts start with no
  group and no permission. The default group is a normal group: it can be
  renamed and deleted. After the upgrade the former **Nuovi utenti** group is
  the default group.
- **Group identifiers** are created automatically from the name and are not
  shown in the admin panel.
- **Super-admins** (users with the admin role) are never in a group and have
  no personal permissions: permissions do not apply to them and they can do
  everything. Only super-admins create other super-admins. Giving the admin
  role removes the user from all groups and deletes their personal
  permissions; removing it leaves the user with **no group and no
  permission**: assign groups or personal permissions again.
- **Service accounts** have no groups and no personal permissions: they can
  use every chat-ui function and never the admin panel (see
  [Service accounts](service-accounts.md)).

### Manage groups

1. Open **Accessi → Utenti** (*Access → Users*), select the **Gruppi**
   (*Groups*) tab and click **Nuovo gruppo** (*New group*).
2. Click the members icon of the group and select the accounts.
3. Click the shield icon (*permissions*) and set **Concesso** or **Vietato**
   on the items of each tab. Use the search box, the **Solo impostati**
   (*Only set*) filter and the bulk buttons to work on many items at once.

The **Verifica permessi** (*Review permissions*) button, next to the
search box of the **Gruppi** tab, collects the two cases where a user's
permissions do not follow the plain group rule. It shows a count for each
(orange for conflicts, grey for exceptions, a green tick when there is
nothing) and opens a window with two tabs and a search box:

- **Conflitti tra gruppi** (*Conflicts between groups*): a group allows an
  item that another group of the same users denies. For each item it shows
  the groups involved and the users affected: they cannot use the item,
  because the denial wins.
- **Eccezioni personali** (*Personal exceptions*): a personal permission
  reverses what the user's groups decide. Each row reads as *user,
  permission, Concesso/Vietato personalmente ← what the groups say* (struck
  through).

Click a user to open their **Accessi** dialog and change the rule there.
The lists are not shown on the page itself: with many users and
permissions they are long and mostly intentional.

To see or change what one user can do, open the **Account** tab and click
the **Accessi** (*Access*) icon of the user. The dialog shows the user's
groups and, for each tab, every item with:

- a **Vietato / Eredita / Concesso** control for the personal permission;
- what the groups decide (*Concesso da Vendite*, *Vietato da Stagisti*,
  *Nessun gruppo lo concede*);
- the result as the colour of the row (green = usable, red = denied).

The result updates while you edit, before saving. Without the **Gruppi**
authorization, and on your own account, the dialog is read-only.

When a personal permission makes a group conflict irrelevant for a user
(the personal permission decides), that user is not listed among the
conflicts.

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
| **Plugin** | Page **Plugin**: create skills, configure the plugins allowed in the **Plugin** tab, edit the skills created by the user, review drafts. Installing and removing plugins stays with super-admins | — |
| **Progetti** (*Projects*) | Page **Progetti**: every project, its members and (later) the project limits | Create projects and take part in the ones the user is invited to |
| **Job pianificati** (*Scheduled jobs*) | Page **Job pianificati**: every job and the scheduler switch | Create and manage one's own jobs from chat-ui, also by asking the agent |
| **WhatsApp** | Page **WhatsApp** | Link one's WhatsApp number |
| **Telegram** | Page **Telegram** | Link Telegram and create personal assistants |
| **Account** | Tab **Account** of the Users page | — |
| **Gruppi** (*Groups*) | Tab **Gruppi** (groups, members, permissions, conflicts) and choosing the groups of any account | — |
| **Accesso** (*Sign-in*) | Tab **Accesso** (login mode, SSO, 2FA policy, new accounts) and the SSO migration | — |
| **Account di servizio** (*Service accounts*) | Page **Account di servizio** | — |
| **Chiavi API** (*API keys*) | — | Create personal API keys from the chat-ui settings ([API keys](api-keys.md)); the limits (how many, how long) stay in the user form |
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

### What "Profili" and "Plugin" let a user manage

In the admin panel these permissions do not open every item: a user who is
not a super-admin sees and edits only

- the items their groups allow in the matching tab (**Profili**,
  **Plugin**), and
- the profiles and skills they created themself (the creator keeps them even
  if no group allows them yet; to *use* a new profile in chat, a group must
  still allow it in the **Profili** tab).

In the profile editor they can add only plugins and native tool groups they
may use themself; items already in the profile stay as they are.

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
| Change their own account, groups or personal permissions | `self` |
| Change a group they belong to (unless the group has **I membri possono modificare questo gruppo** on), or join a group | `own_group` |
| Change a super-admin (account, password, 2FA, SSO identities, permissions) | `superadmin_target` |
| Give or remove the super-admin role | `admin_role_reserved` |
| Choose the groups or personal permissions of an account without the **Gruppi** authorization | `groups_permission_required` |

## For developers

**Storage**:

| Table | Content |
|---|---|
| `user_groups` | One row per group (`slug` unique per tenant, derived from the name; `members_can_edit`, migration `n2k3q4i042`; `is_default`, at most one per tenant, migration `z4w5c6u054`) |
| `user_group_members` | `group_id` ↔ `user_id` (`users.id`) |
| `access_grants` | Rules on two levels: `subject_type` `"group"` (`subject_id` = group id) or `"user"` (`subject_id` = `users.id`, personal permission); `resource_type`, `resource_id` (exact id), `action` (`allow` / `deny`). Every query filters on `subject_type` |
| `managed_resources` | Who created a profile or a skill from the admin panel (`resource_type` `profile` / `skill`, `resource_id`, `created_by` = `users.id`; migration `o3l4r5j043`) |

Migration `m1j2p3h041` introduced this model: it deleted every older rule
(personal rules, "no rule = no limit" allow-lists, the legacy
`user_profile_access` rows), created **Nuovi utenti**, removed super-admins
from groups and put every other user without a group in **Nuovi utenti**.

Migration `z4w5c6u054` brought personal permissions back on top of groups:
it adds `user_groups.is_default` and marks `new-users` as the default group,
turns `users.can_create_api_keys` into a personal permission
`chat_feature:api_keys` (the column stays in the database but is no longer
read), takes service accounts out of their groups and removes the
`admin:areas` scope from their keys. It is also the merge point of the two
Alembic heads `y3v4b5t053` and `m2g3h4e045`.

**Resource types and ids**:

| `resource_type` | Ids |
|---|---|
| `profile`, `plugin`, `native_tool_group` | Exact slugs / names from the catalogues |
| `skill`, `mcp_server` | Rules older than plugins, still valid |
| `admin_section` | `profiles`, `plugins`, `skills` and `mcp` (older halves of `plugins`), `projects`, `schedules`, `whatsapp`, `telegram`, `accounts`, `groups`, `signin`, `service_accounts`, `settings`, `observability` (`src/access/admin_areas.py` `AREAS`) |
| `chat_feature` | `private_profiles`, `schedules`, `whatsapp`, `telegram`, `projects`, `api_keys` (`src/access/policy.py` `CHAT_FEATURES`) |

**Code**:

- `src/access/principal.py` builds the caller's `Principal`: roles from the
  database, groups, personal rules (`personal`) and usable ids per type,
  computed by `combine_rules` (personal allows first, then group allows
  that no group denies and no personal rule mentions), with a short cache
  (`AION_ACCESS_CACHE_TTL_SEC`, default 15 s). Super-admins and identities
  without a `users` row are `unrestricted`; service accounts are
  unrestricted except `admin_section` (none).
- `src/access/plugin_rules.py` turns the rules on plugins into rules on their
  skills and servers, one subject (group or user) at a time, before
  `combine_rules`: a rule on the plugin replaces the older ones of the same
  subject on its parts. Everything downstream keeps working on single items. A
  user can use a plugin when they can use all its parts.
- `src/access/policy.py` holds the decisions (`can`, `resolve_profile_for`,
  `filter_profiles`, `admin_areas`, `can_use_feature`, `chat_features`).
  Chat, cron, Telegram, WhatsApp, A2A and the agent factory all go through
  it.
- `src/access/store.py` writes groups, memberships, group rules
  (`set_rules`) and personal rules (`set_user_rules`, `clear_user_rules`),
  keeps one default group per tenant, refuses super-admins and service
  accounts (`SuperadminNotAllowed`, `ServiceAccountNotAllowed`) and computes
  `rule_conflicts` / `personal_overrides`. Every write invalidates the
  affected users.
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
- `src/access/manage.py` scopes the `profiles`, `plugins`, `skills` and `mcp`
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
  permission, `ensure_can_set_user_rules` for personal rules: `groups`
  permission, never oneself, never a super-admin).
- New accounts: `POST /admin/users` takes optional `group_ids` (omitted =
  default group, `[]` = no group) and `rules` (same shape as the rules
  API); both need the `groups` permission. Super-admins get neither. The SSO
  first login (`src/auth/sso/provisioning.py`) joins the default group, if
  any. Service accounts never get groups.

**Admin API** (permission **Gruppi** unless noted; `src/api/admin_groups.py`):

| Method and path | Purpose |
|---|---|
| `GET` / `POST /admin/groups` | List (with `is_default`; also readable with **Account** / **Account di servizio**) / create groups (`is_default` optional) |
| `GET` / `PATCH` / `DELETE /admin/groups/{id}` | Detail (members, rules) / rename, `is_default` / delete (members keep their other groups and personal rules) |
| `PUT /admin/groups/{id}/members` | Replace members (`{"user_ids": [...]}`, may be empty; `409 superadmin_no_groups`, `409 service_account_no_rules`) |
| `GET` / `PUT /admin/groups/{id}/rules` | Group rules |
| `GET` / `PUT /admin/users/{id}/groups` | A user's groups (`{"group_ids": [...]}`, may be empty; `GET` also with **Account**) |
| `GET` / `PUT /admin/users/{id}/rules` | A user's personal rules (same body as group rules; `GET` also with **Account**; `409` for super-admins and service accounts; audit `user.rules.update` with `changes` and `overrides`) |
| `GET /admin/users/{id}/effective-access` | Computed on the fly. Per type: usable ids and, for each item with a personal or group rule, `personal`, `groups_state`, `allowed_by` / `denied_by`, `source` (`personal` / `groups`), `state` and `overrides`; for plugins `groups_state` can also be `partial` (older rules allow only some parts); `superadmin` / `service_account` flags (also with **Account**) |
| `GET /admin/access/catalog` | Ids that can go in a rule, per type (also with **Account**) |
| `GET /admin/access/conflicts` | Items allowed by one group and denied by another group of the same users, with the groups and the affected users (users whose personal rule decides the item are left out) |
| `GET /admin/access/overrides` | Personal rules that reverse the user's groups ("Eccezioni personali") |

Rules are sent as
`{"rules": {"profile": {"allow": ["a"], "deny": ["b"]}, "admin_section": {"allow": ["profiles"]}, "chat_feature": {"allow": ["telegram"]}}}`
with the keys `profile`, `plugin`, `skill`, `mcp_server`, `native_tool_group`,
`admin_section` and `chat_feature`. Only the keys present change; `null`
clears a type. Ids are exact: unknown ids (including the old area names
`access`, `agents`, `external`), `*` and patterns return `422
unknown_resources`, other types `422 resource_type_not_editable`. An id both
allowed and denied in one group is stored as denied. Every change is written
to the audit log (`group.*`, `user.groups.update`, `user.rules.update`).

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
