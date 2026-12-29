---
title: Plugins
sidebar_position: 4
description: Install MCP servers and skills together as one plugin, choose which agents use it, and understand how skills and servers installed before plugins keep working.
---

# Plugins

A **plugin** puts together the tools of an MCP server and the skills that teach
an agent how to use them. You install it once, choose which agents use it and
decide who may use it: skills and MCP servers are no longer managed separately.
This page is for administrators; the last section is for developers.

Everything is on one page of the admin panel, **Plugin** (*Plugins*), which
replaces the **Skill** page and the **MCP Hub**. Their old addresses open it.

## Where plugins come from

| Section | What it contains |
|---|---|
| **Installati** (*Installed*) | What you added, and what is included in AION |
| **Verificati da AION** (*Verified by AION*) | Integrations chosen and checked by AION |
| **Marketplace** | Public plugins in the Claude plugin format, plus the marketplaces you add from **Fonti** (*Sources*) |

AION does not verify the plugins of the public marketplaces. A plugin whose
entry says **Non disponibile** (*Not available*) cannot run on a server or uses
a source AION does not support; hover over the label to read why.

## Install a plugin

Only super-admins install, update and remove plugins.

1. Open **Plugin** and choose a plugin, or click **Aggiungi** (*Add*):
   - **Da GitHub** (*From GitHub*): the link to a public repository or to a
     folder in it;
   - **Da un file** (*From a file*): a plugin as `.zip`, a skill as `.skill` or
     `.md`;
   - **Server MCP**: a name and the JSON shown by the server's documentation;
   - **Nuova skill** (*New skill*): write one in the editor;
   - **Server MCP sviluppato da voi**: a package made by your developers (see
     [Custom MCP servers](../mcp/custom-mcp-servers.md)). It appears when
     uploads are enabled in **Impostazioni → MCP**.
2. Read the preview: skills, programs that will run, addresses that will be
   contacted, settings to fill in. Nothing is installed yet, and what you see is
   exactly what gets installed.
3. Choose the agents that will use it, or do it later, and confirm.

A plugin with a **local server** runs a program on the AION server, without a
container, with access to the files AION can read. The preview asks you to accept
this, and the acceptance is recorded in the activity log. Install such plugins
only from authors you trust. `AION_CUSTOM_MCP_FORCE_DISABLE=1` stops these
servers, together with the [Custom MCP](../mcp/custom-mcp-servers.md) ones.

If the plugin needs keys or tokens it shows **Da configurare** (*Needs setup*).
Open it and decide who provides them:

- **Ogni utente le proprie** (*Each user their own*, the default): users enter
  them in chat-ui, on the **Integrazioni** page;
- **Uguali per tutti** (*The same for everyone*): you enter them once. They are
  stored encrypted and never shown again.

Addresses, commands and paths are chosen by the administrator, never by users,
and only a super-admin can change them. When one changes, also through an update,
the credentials saved for that server are deleted, so they are not sent to the new
destination. With **the same for everyone**, users cannot save values of their own.

Remote servers with a sign-in are recognised automatically: users click the
sign-in button in **Integrazioni**, as for any other connector.

## Create your own plugin

Every skill and every MCP server belongs to a plugin. One you add from the
**Plugin** page gets a plugin with its own name. To put several together
(super-admins only):

1. Click **Aggiungi → Crea plugin** (*Add → Create plugin*).
2. Give it a name and choose among all the skills and MCP servers installed,
   whatever plugin they are in. You can also start empty.

Nothing is copied or moved: the parts you choose stay in their own plugin too,
so the same MCP server can be in "Sales" and in "Purchasing", with one
configuration.

Inside a plugin:

- **Aggiungi** (*Add*) is the same menu, and what you add goes in that plugin;
- **Modifica contenuto** (*Edit content*) changes what is in it, choosing again
  among all the installed skills and servers. A part you take out that is in no
  other plugin becomes a plugin of its own, never lost.

The agents that use the **whole** plugin follow: they get what you add and lose
what you take out, unless another of their plugins needs it.

You can add to your own plugins, to imported ones and to older MCP servers. An
update of an imported plugin keeps your additions, and the parts it came with
cannot be taken out. Plugins included in AION do not change, but their parts can
be used in yours.

You can edit the text of the skills you wrote or imported. Those of AION and of
the marketplaces are read-only, because an update would overwrite the changes.

## Plugins included in AION

| Plugin | What it gives an agent |
|---|---|
| **AION** | Files and scripts in the chat workspace, reading of documents and images (OCR), charts, skills for Word, Excel, PowerPoint and PDF |
| **AION Mnemos** | [Long-term memory](../memory/mnemos.md): the agent remembers facts, preferences and decisions from one chat to the next. Agents created in the admin panel start with it; turn it off for those that must not remember |
| **Ricerca web** (*Web search*) | Web search and deep research |
| **Memoria delle query SQL** (*SQL query memory*) | Saves the SQL queries that worked and reuses them. With the whole plugin on, the agent looks for them by itself at every question |
| **Gmail**, **Microsoft 365** | Mail, and for Microsoft 365 also calendar, files and tasks, with the sign-in of each user. They appear as **Da configurare** (*Needs setup*) until you enter the app of your organisation: see [Gmail](../mcp/gmail-setup.md) and [Microsoft 365](../mcp/microsoft-365.md) |
| Transcription, geocoding, Windows file server | One plugin each: turn on the ones an agent needs |

Automations and task plans are marked **Sempre attivo** (*Always on*): every
agent has them, so there is no switch. A new agent starts with **AION** and
**Ricerca web** on.

## Choose the agents

Open the plugin and use **Agenti che lo usano** (*Agents using it*), or the
**Plugin** tab of the agent editor. A switch turns the whole plugin on or off.
When a skill or server is in several plugins of the agent, turning one off keeps
the parts the others need. To give an agent a single skill, open that skill, or expand the plugin in the
agent editor. An agent with only some parts is marked **In parte** (*Partly*).

## Update and remove

When the catalog has another version, the page of the plugin shows
**Aggiorna** (*Update*): you see the preview again before confirming. If the
servers changed, the credentials saved for them are deleted.

A plugin cannot be removed while an agent uses it. Removing it deletes the
credentials saved for its servers. Parts that live in other plugins stay there; a
plugin whose parts are used in another one must be taken out of it first. What is
included in AION cannot be removed.

## Permissions

Groups and users are allowed or denied **whole plugins**, on the **Plugin** tab
of the permissions. When a part is in two plugins, one allowed and one denied for
the same group or user, it is denied. See
[User groups and permissions](../security/groups-and-permissions.md).

## Installations that predate plugins

Updating changes nothing for users, and there is nothing to do by hand:

- skills and MCP servers already installed keep their names, settings and
  credentials. A server appears as a plugin marked **Aggiunto prima dei plugin**
  (*Added before plugins*), together with its skill when they have the same name;
  the other skills become plugins (see below);
- agents keep exactly the skills and servers they had;
- permissions on single skills and MCP servers stay valid (see
  [Older rules](../security/groups-and-permissions.md#older-rules-on-skills-and-mcp-servers));
- the REST endpoints for skills and MCP servers still work, for scripts and
  integrations.

New installations from the admin panel use plugins.

### What happens at the first start

The first start of the new version does everything by itself, in Docker too, with the
images from GHCR included: nobody runs a script. To know the result
**before** updating, run this in the installation folder; it changes nothing:

```bash
curl -fsSL https://raw.githubusercontent.com/AION-by-ASA-Computer/AION_Agent/main/scripts/install.sh | bash -s -- upgrade --preview
```

It downloads the new image, runs the real steps on a temporary copy of the
configuration and of the database, and lists what becomes a plugin, which agents
change and what is removed. In a clone: `python scripts/preview_migration.py`.

### Skills of an existing installation

At the first start after the update, `scripts/skills_to_plugins.py` moves the
skills of the installation into plugins. Their names do not change, so agents,
permissions and private agents keep working:

- skills used by one and the same agent, with the same permissions, become one
  plugin named after the agent. Every other skill gets a plugin of its own,
  because a plugin is assigned and allowed as a whole;
- old copies of the skills shipped with AION are archived: the shipped text is
  in use, unless your copy has a higher version;
- drafts learned by agents stay drafts until an administrator approves them. A
  draft no longer replaces an approved skill with the same name.

The originals are kept in `data/retired/<date>/`. If the database or an agent
cannot be read nothing changes, and an interrupted run is completed at the next
start. `python scripts/skills_to_plugins.py --dry-run` shows the result first.

:::warning Going back to 2.3.0 or older
Those versions do not read `config/plugins/`. Restore the backup made before the
update or, before starting the old version, run
`python scripts/skills_to_plugins.py --undo`.
:::

Skills shipped with AION can no longer be edited in the panel: an update would
overwrite the change. To adapt one, create a new skill with your text and give
it to the agent instead.

### Your own MCP servers

A server you wrote (code in `mcp_servers/<folder>/`, entry in the registry) gets a
plugin at the same first start. It joins the skills of the agent that uses it, when
only that agent does and the permissions are the same, or the skill with its own
name; otherwise it has a plugin of its own.

- The registry entry and the code that runs are not moved. The plugin holds a copy
  in `config/plugins/<id>/servers/<folder>/`, so the code is now in the
  [backups](../deployment/backup.md).
- You can keep editing `mcp_servers/<folder>/`: at the next start the change is
  copied into the plugin. A change made in the plugin goes the other way. If both
  changed, the plugin wins and the other file is kept in `data/retired/`.
- Remote servers, those started with `npx` or `uvx`, connectors of the catalogue and
  uploads from the panel need no copy: they show as plugins as they are. So do
  folders over 50 MB or with symbolic links.

### Servers no longer shipped

AION no longer includes the MCP servers `prometheus`, `grafana`, `code`, `mssql`
and `plane`, the promotional graphics export (`promo_render`), or the agents
`infra_sre`, `graphic_designer`, `mysql_metadata_assistant`,
`postgres_metadata_assistant`, `mcp_integration_advisor` and `plane_assistant`. The email plugin over
IMAP and SMTP is gone too: use Gmail or Microsoft 365. An email server already
installed stays and keeps working. For SQL Server, install the plugin from
**Verificati da AION**.

At the first start after the update, `scripts/retire_mcp_servers.py` checks an
existing installation:

- a server nobody uses is removed. A server stays, and keeps working, when an
  agent has it, a user saved credentials for it or you changed its settings;
- one of those agents is removed only if it was never changed, used, assigned to
  someone or called by another agent. `plane_assistant` also stays while
  `PLANE_API_KEY` is set;
- what is removed is moved to `data/retired/<date>/`, not deleted. If the
  database cannot be read, nothing changes.

An update also replaces the agents shipped with AION that you never edited. One is
kept as it is when its new version lacks a server that works here: Prometheus or
Grafana with an address in `config/default.yaml`, or a server you added, such as the
email one. From then on it counts as edited, so later updates leave it alone. To
take the new version, delete its file in `config/profiles/<agent>/` and restart.

`promo_render` is the exception: it is removed everywhere, because the Docker
image never had the browser it needs. To see what would change without changing
it, run `python scripts/retire_mcp_servers.py --dry-run`.

The skills `docx`, `xlsx`, `pptx` and `pdf` are now written by AION and replace
the previous ones with the same names, also where you had edited them.

## For developers

### Format

A plugin is a folder in the Claude plugin format:

```text
my-plugin/
├── .claude-plugin/plugin.json   # name, version, userConfig (settings)
├── .mcp.json                    # MCP servers
└── skills/<name>/SKILL.md       # skills, with their files
```

Commands, sub-agents and hooks of the format are not used: the preview lists
them. A marketplace is a public GitHub repository with
`.claude-plugin/marketplace.json`.

### How it runs

The code is in `src/plugins/`. Plugins use AION's existing infrastructure:

- a skill is loaded by `src/skill_registry.py` as `<plugin>__<skill>`;
- a server becomes the entry `plugin_<plugin>_<server>` of
  `config/mcp_registry.local.yaml`, marked by an `aion_plugin` block. The MCP
  pool, tool discovery, chat-ui Integrations, OAuth and per-user credentials
  treat it like any other server;
- its process starts without AION's own secrets. A `${VAR}` in the plugin is
  filled only with values given for that plugin, never from the backend
  environment (`src/plugins/runtime.py`);
- `src/plugins/security.py` holds the limits: variables a plugin may not set
  (`PATH`, `LD_*`, `NODE_*`, proxies and the like; `env` of a remote server is
  never used), internal addresses (loopback, link-local, the services of the
  stack; private addresses only when the administrator wrote them) and unsafe
  user values (file paths, arguments starting with `-`).

Files are under `data/agent_plugins/`, part of the data volume and of the
[backups](../deployment/backup.md). Downloads are pinned to a commit.

`src/plugins/catalog.py` lists every plugin of the installation: installed
ones, those shipped in `config_std/plugins/`, those of the organisation in
`config/plugins/` (written in the panel, same format) and one for each older
server. A shipped plugin has one more file, `aion.json`, with its name in each
language, native tool groups (`native_tool_groups`), connectors of the catalogue
that belong to it (`connectors`: Gmail, Microsoft 365), and servers every agent has (`always_on`). The `delegation` skill of `aion` is not
shown: AION adds it by itself to agents with [sub-agents](../agents/subagents.md). Agents still store skill names and server slugs, so
existing agent files need no change. To show a server of the registry inside a plugin of the organisation, list it in
`config/plugins/<id>/aion.json`: `{"mcp_servers": ["my_server"]}`. Its code can stay in
the plugin too, in `config/plugins/<id>/servers/<folder>/`: at every start it is copied to
`mcp_servers/`, from where the registry runs it (`args: ["-u", "<folder>/server.py"]`), and changes made there come back
(`sync_own_servers` in `scripts/sync_mcp_servers.py`).

The same file describes the plugins assembled in the panel (`src/plugins/compose.py`):

| Key of `aion.json` | Meaning |
|---|---|
| `mcp_servers` | Servers that live in this plugin |
| `linked` | `{"skills": [], "mcp_servers": []}`: parts that live in others |
| `id` | The folder holds what was added to the plugin with this id (an installed one or an older server) |

A plugin installed from inside another has `parent` in its record and is shown only
there. The panel writes the servers of the plugin in the `.mcp.json` of the folder,
with the names of their environment variables and never the values. AION starts them
from its registry: that file is for using the folder elsewhere.

The id of a shipped plugin is the name of its
folder and is stored in the permissions: never change or reuse one.

Shipped skills are read from the image. The servers in `config_std/plugins/*/servers/`
are copied to `mcp_servers/` at start, where the registry of every installation
expects them.

### Admin API

| Method and path | Purpose |
|---|---|
| `GET /admin/plugins` | Plugins the caller may see, `can_install` |
| `GET /admin/plugins/{id}` | Skills, servers and settings (secrets are never returned) |
| `GET /admin/plugins/{id}/skills/{skill}` | Text of a skill |
| `PUT /admin/plugins/{id}/config` | Settings: `mode` (`per_user` / `org_shared`), `values` |
| `PUT /admin/plugins/{id}/agents/{agent}` | Add or remove it from an agent: `enabled`, optional `part` |
| `POST /admin/plugins` | Create one from installed parts: `name`, `description`, `skills`, `mcp_servers` |
| `PUT /admin/plugins/{id}/content` | Set its content (same fields) |
| `DELETE /admin/plugins/{id}` | Remove (`409 plugin_in_use` with the agents, `409 plugin_linked` with the plugins) |
| `GET` / `POST /admin/plugin-market`, `POST …/refresh`, `DELETE …/{id}` | Followed marketplaces |
| `POST /admin/plugin-market/stage`, `…/stage/upload` | Download and preview; optional `plugin`: the one to add it to |
| `POST /admin/plugin-market/stage/{sid}/install` | Install what was previewed; `accept_local_code: true` when it has local servers |

Marketplaces, previews, installs, removals and the content of a plugin are
super-admin only; adding a new skill takes the permission on the whole plugin. Installs,
updates, settings and removals are recorded in the
[activity log](../security/audit-chain.md).

## See also

- [Skills and prompts](skills-and-prompts.md)
- [MCP registry](../mcp/registry.md)
- [Credentials and isolation](../mcp/user-isolation-and-credentials.md)
