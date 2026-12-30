# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Quick Start Commands

```bash
# Setup environment (from repo root)
cp .env.example .env                          # Copy environment template
# Edit .env with your LLM URL, API keys, and other settings

# Start FastAPI backend (port 8001)
uvicorn src.api.main:app --reload \
  --reload-exclude data/sessions
# Or: python -m src.api.main

# Start Chat UI Next.js (port 8003) — primary client
cd chat-ui && npm run dev

# Start Admin UI (port 3870)
cd admin-ui && npm run dev

# Build documentation site (from website/)
cd website && npm run build
cd website && npm run start
```

## Docker Quickstart

The repository ships with a full Docker stack for multi-tenant deployment:
single domain + path-based routing via Caddy reverse proxy (auto-HTTPS via
Let's Encrypt). One DNS A record per customer is sufficient.

### Two supported scenarios

**A) Local (HTTP, no domain required)** — just spin up the full stack on your
laptop without DNS or TLS:

```bash
cp .env.docker.example .env   # DOMAIN=:80 by default => Caddy serves HTTP/80
docker compose up -d --build
# http://localhost  /  http://localhost/admin  /  http://localhost/docs/  /  http://localhost/api/health
```

**B) Production (real customer, auto-HTTPS via Let's Encrypt)**:

```bash
# 1. Copy and edit the Docker .env
cp .env.docker.example .env
vim .env   # set DOMAIN=cliente.example.com, LETS_ENCRYPT_EMAIL=..., secrets,
           # AION_PUBLIC_API_URL=https://${DOMAIN}/api, AION_CORS_ORIGINS=https://${DOMAIN}

# 2. Build + start the full stack
docker compose up -d --build

# 3. Verify
docker compose ps
docker compose logs -f caddy backend
```

After Caddy provisions the TLS certificate (~30s on first start), the
customer accesses:

| Path                        | Service             | Container port |
|-----------------------------|---------------------|----------------|
| `https://${DOMAIN}/`        | chat-ui Next.js     | 8003           |
| `https://${DOMAIN}/admin`   | admin-ui Next.js    | 3870 (`basePath=/admin`) |
| `https://${DOMAIN}/docs/`   | website Docusaurus  | 3000 (nginx, `baseUrl=/docs/`) |
| `https://${DOMAIN}/api/*`   | backend FastAPI     | 8001 (prefix stripped by Caddy) |

Backend and frontends communicate via the internal `aion_net` bridge network.
The customer's browser only sees ports 80/443 on Caddy.

### Development stack (essenziali)

For day-to-day development, only API + chat-ui + Redis are containerised;
`admin-ui` and `website` remain runnable via `npm run dev` as today.

```bash
docker compose -f docker-compose.dev.yml up
# backend  -> http://localhost:8001 (hot reload via src/ bind mount)
# chat-ui  -> http://localhost:8003 (next dev via chat-ui/ bind mount)
# redis    -> 127.0.0.1:6379

# Solo Redis (backend/chat-ui in locale con uvicorn + pnpm dev):
docker compose -f docker-compose.redis.yml up -d
# .env: AION_REDIS_URL=redis://127.0.0.1:6379/0

# In parallel, when needed:
cd admin-ui && npm run dev   # http://localhost:3870
cd website  && npm run start # http://localhost:3000
```

### Onboarding a new customer

1. `git clone` the repo on the customer's server
2. `cp .env.docker.example .env` and set `DOMAIN`, `AION_API_URL`, secrets
3. Create one DNS `A` record pointing to the server
4. `docker compose up -d --build`
5. Caddy obtains the Let's Encrypt certificate automatically

### Docker file layout

```
docker/
├── Dockerfile.backend     # Python 3.13 + tesseract + poppler (FastAPI + MCP)
├── Dockerfile.chat-ui     # Next.js standalone (output: 'standalone')
├── Dockerfile.admin-ui    # Next.js standalone + basePath=/admin
├── Dockerfile.website     # Docusaurus build + nginx static
├── Caddyfile              # path-based routing with SSE-friendly /api/*
└── nginx-website.conf     # static asset serving for Docusaurus

docker-compose.yml         # production: caddy + 4 apps + redis
docker-compose.dev.yml     # dev: backend + chat-ui + redis (with hot reload)
docker-compose.redis.yml   # dev: solo Redis (stack locale uvicorn/pnpm)
.dockerignore              # excludes .venv, node_modules, data/, *.db, build/
.env.docker.example        # Docker-specific env template (DOMAIN + AION_* overrides)
```

### Operational notes

- **Backend workers**: `--workers 1` is mandatory. In-process state (agent
  cache, `TOOL_EVENT_QUEUE`, per-session MCP stdio pools) does not survive
  fan-out. Horizontal scale requires sticky sessions on Caddy.
- **Persistent volumes**: `aion_data` (SQLite, sessions, profiles, generated
  skills), `caddy_data` (certs), `redis_data`. Automated encrypted backups
  (restic, disabled by default, enabled from Admin → Backup) and restore are
  documented in `docs/deployment/backup.md`; `scripts/aion_backup.py --output`
  remains the portable pre-upgrade archive format.
- **Docs URLs**: docs are mounted at the site root (`routeBasePath: '/'`,
  no landing page; `docs/index.md` is home). In Docker (`DOCUSAURUS_BASE_URL=/docs/`)
  pages are `/docs/<page>`; on Vercel (baseUrl `/`) they are `/<page>`.
  Navigation is split by audience in `website/sidebars.ts`; writing rules in
  `docs/standard/authoring.md`.
- **SSE / streaming**: Caddy is configured with `flush_interval -1` and
  unlimited timeouts on `/api/*` for the `/chat` SSE endpoint.

## Project Structure

```
AION_Agent/
├── src/                          # Core Python backend
│   ├── api/                      # FastAPI endpoints
│   │   ├── main.py              # Main API: /chat (SSE), /profiles, /health, /admin/*
│   │   ├── history.py           # Chat history with SQLite + FTS5 full-text search
│   │   └── admin.py             # Admin endpoints for profiles, memory management
│   ├── memory/                   # Memory management modules
│   │   ├── ltm_orchestrator.py  # Long-term memory: MemPalace integration, JSON extraction
│   │   ├── stm_consolidator.py  # Short-term memory consolidation, pruning
│   │   ├── llm_extract.py       # LLM-based extraction via HTTP (vLLM/OpenAI-compat)
│   │   ├── context_compressor.py# Context compression for STM
│   │   └── chat_memory.py       # SQLite schema, session indexing
│   ├── tools/                    # MCP tool wrappers
│   │   ├── prometheus_tools.py  # Prometheus query tools
│   │   ├── grafana_tools.py     # Grafana dashboard tools
│   │   └── session_code.py      # Session sandbox execution
│   ├── mcp_manager.py            # MCP stdio pool, registry merge, tool discovery
│   ├── main.py                   # Agent factory: get_agent(), Tool registration
│   ├── agent_pipeline.py         # Streaming pipeline: STM/LTM, compression, events
│   ├── agent_profile.py          # Profile YAML loading, system prompt generation
│   ├── skill_registry.py         # Markdown skill loading with frontmatter
│   ├── haystack_chat.py          # ChatMessage helpers
│   ├── config.py                 # Default config with ${VAR} substitution
│   ├── aion_env.py               # .env loading before other imports
│   └── identity.py               # User ID sanitization
│
├── mcp_servers/                  # Custom MCP servers
│   └── ocr_mcp/                  # OCR server (GLM-OCR model)
│
├── config/                       # Configuration files
│   ├── profiles/                 # Agent profiles (YAML)
│   │   ├── aion_std.yaml        # Standard assistant profile
│   │   └── *.yaml               # Other predefined profiles
│   ├── mcp_registry.yaml        # MCP server definitions (committable)
│   └── default.yaml             # Default config values
│
├── src/api/                      # FastAPI REST endpoints
│   ├── main.py                  # Main server: /chat SSE, /profiles, /admin/*
│   ├── history.py               # Chat history API with STM window
│   ├── admin.py                 # Admin: profile management, audit logs
│   └── session_uploads.py       # File upload handling
│
├── admin-ui/                     # Next.js admin dashboard
│   ├── src/                     # React components (TypeScript)
│   └── package.json
│
├── chat-ui/                      # Next.js primary chat client (port 8003)
│   ├── app/                     # App Router
│   └── package.json
│
├── website/                      # Docusaurus documentation site
│   ├── src/                     # MDX pages
│   └── package.json
│
├── docs/                         # Source documentation (single source of truth)
│   ├── architecture/            # Architecture overview, source-tree
│   ├── configuration/           # Environment, profiles, skills, SOUL/MEMORY/USER
│   ├── api-and-runtime/         # REST API spec, agent pipeline details
│   ├── clients/                 # chat-ui and admin UI docs
│   ├── memory/                  # STM/LTM/QueryMemory architecture
│   ├── mcp/                     # MCP registry and protocol
│   ├── security/                # Identity and chat authentication
│   ├── learning/                # Optional agent features (compression, hooks)
│   └── standard/                # Authoring guidelines
│
├── data/                         # Runtime data (in .gitignore)
│   ├── chat_memory.db           # SQLite chat history
│   └── sessions/                # Session workspace, sandbox files
│
├── .env.example                  # Environment variable template
└── docker-compose.yml            # Docker setup for haystack-agent
```

## Core Architecture

### Request Flow
```
Client (chat-ui / browser) ──► FastAPI (/chat SSE) ──► AgentPipeline
    │                                                           │
    │                                                           ▼
    │                                               Haystack Agent + MCP Tools
    │                                                           │
    │                                                           ▼
    │                                               vLLM/OpenAI-compatible LLM
    │                                                           │
    ▼                                                           ▼
SQLite (history/FTS)                                 MCP stdio pools per session
```

### Key Components

| Component | Path | Responsibility |
|-----------|------|----------------|
| Agent Factory | `src/main.py` | Creates Haystack Agent with MCP tools, caches by (session, profile, user) |
| Pipeline | `src/agent_pipeline.py` | Streams tokens, handles STM window, compression, LTM extraction |
| MCP Manager | `src/mcp_manager.py` | Manages stdio pools, tool discovery, registry merge |
| Profile Manager | `src/agent_profile.py` | Loads YAML profiles, generates system prompts with SOUL/MEMORY/USER |
| LTM Orchestrator | `src/memory/ltm_orchestrator.py` | Long-term memory extraction, context retrieval, MemPalace integration |
| History Manager | `src/api/history.py` | SQLite storage with FTS5, STM window queries |
| Skill Registry | `src/skill_registry.py` | Markdown skill files with frontmatter, generated skills folder |

### MCP Integration

MCP (Model Context Protocol) servers provide dynamic tool discovery. Key behavior:
- **Pool mode** (`AION_MCP_POOL=1`): Persistent stdio connection per chat session
- Registry merge: Base `config/mcp_registry.yaml` + optional overlay `config/mcp_registry.local.yaml`
- Tools serialized via Haystack `Tool.to_dict()` → requires top-level functions (no bound methods)

### Plugins (MCP servers + skills as one object)

`src/plugins/` (Claude plugin format). Admins install, assign and permit **plugins**
only, from admin-ui `/plugins` (`components/plugins/`; `/skills` and `/hub` redirect there).
API `/admin/plugins*`, `/admin/plugin-market*` (`src/api/admin_plugins.py`); files in
`data/agent_plugins/`. Sources: AION's public repo, Claude's public marketplace, repositories
added by the admin; every import is staged and previewed before install.
- Runtime is the existing one: skills load as `<plugin>__<skill>`, servers become
  `plugin_<plugin>_<server>` in the local MCP registry (block `aion_plugin`); chat-ui
  Integrations, credentials and OAuth are unchanged. `${VAR}` of a plugin is **never** resolved
  from the backend env (`src/plugins/runtime.py`).
- `src/plugins/catalog.py` maps every item to exactly one plugin: installed, shipped
  (`config_std/plugins/<id>/`, Claude format + `aion.json`; ids are stored in rules: never change or
  reuse one, nor skill names / server slugs), the organisation's (`config/plugins/`, `src/plugins/own.py`,
  id `own-<folder>`) or an older server. Agents still store skill names and server slugs.
- Shipped skills are read in place and read-only; shipped servers, and those in `config/plugins/<id>/servers/`,
  are copied to `mcp_servers/` by `sync_mcp_servers.py` (`mcp_servers_std/` no longer exists). New skills (panel, `skill_save`, approved drafts) are born as own plugins.
  `scripts/skills_to_plugins.py` (boot and upgrade, `--dry-run`, `--undo`) moves `config/skills` there and copies there the
  code of the customer's own servers (`mcp_servers/` still runs it; `sync_own_servers` keeps both equal, both ways);
  a skill dropped from the image must get its hashes in `config_std/retired_skills.json`; names never loaded again
  (and old names translated for saved agents) are `OBSOLETE_SKILLS` / `REPLACED_SKILLS` in `src/runtime/profile_schema.py`.
  Agents never generate skills by themselves (the learning loop was removed): what they learn goes in Mnemos.
- **Legacy must keep working** (production installations): skills, MCP servers, rules and
  endpoints that predate plugins stay valid. New installs in the UI go only through plugins.

- Shipped plugins: `mnemos` (AION Mnemos: native `mnemos`, skill `memory_protocol`, and in `prompts/` the texts only the code reads), `aion` (session_sandbox, skills_hub, ocr, charts,
  own `docx`/`xlsx`/`pptx`/`pdf` skills; `cron`/`orchestration` are `always_on`), `web_search` (native
  `web_research`, `deep_research`), `sql_query_memory` (server `query_memory` + native group of the same name) and one each
  for stt, geocoding, smb_files, and the preinstalled `gmail` / `ms365` (`connectors` in `aion.json`).
  An own plugin may hold registry servers (`aion.json` `mcp_servers`) and link parts of other plugins (`linked`).
  `src/plugins/compose.py` creates and changes plugins in the panel: every part has one home, a part taken out gets its
  own plugin, `config/plugins/<folder>` with `id` extends an installed plugin or older server, shipped ones never change.
  A part can be in several plugins: use `catalog.parts_to_remove` (same rule in both UIs) to turn one off.
  A plugin has three kinds of parts: skills, servers and native tool groups. The `charts` server reads no data source.
  `query_memory` is only the simple SQL memory (search, save, list, delete); its PromQL tools load only
  where a Prometheus server is still registered. No tool searches past chats: never add one without a user filter.
- `prometheus`, `grafana`, `code`, `mssql`, `plane` are no longer shipped: `scripts/retire_mcp_servers.py` (boot and
  upgrade) removes them only where unused, archiving in `data/retired/`; its `--protect` mode runs **before** `sync_config` and
  keeps unedited shipped agents that use a dropped server. `scripts/preview_migration.py` (`install.sh upgrade --preview`)
  rehearses all of it on a copy: a new boot step about agents, skills or servers must be added there too; never delete the code that
  in-use ones need (`src/tools/{prometheus,grafana,code}_tools.py`).

See `docs/configuration/plugins.md`.

### Memory Management

**STM (Short-Term Memory)**:
- Configurable window via `AION_STM_MAX_TURNS`, `AION_STM_TOKEN_BUDGET`
- Consolidation triggers every N turns (`AION_STM_CONSOLIDATE_EVERY`)
- Pruning after consolidation (`AION_STM_PRUNE_KEEP`)

**LTM (Long-Term Memory)**:
- Extraction after each turn via `ltm_orchestrator.extract_and_persist()`
- JSON extraction with `AION_LTM_JSON_RESPONSE_FORMAT`
- Context retrieval prefixed to user messages

**Context Compression**:
- Enabled by `AION_CONTEXT_COMPRESS_ENABLED=1`
- Compresses STM when threshold exceeded (`AION_CONTEXT_COMPRESS_THRESHOLD=0.5`)

## Environment Variables

All variables prefixed with `AION_` are read from `os.environ`. Critical ones:

| Variable | Default | Description |
|----------|---------|-------------|
| `AION_API_URL` | `http://...:8000/qwen3/v1` | LLM endpoint (vLLM) |
| `AION_API_PORT` | `8001` | FastAPI port |
| `AION_CHAT_MAX_TOKENS` | `8192` | Max response tokens |
| `AION_LTM_RETRIEVAL` | `1` | Enable LTM retrieval |
| `AION_MCP_POOL` | `1` | Persistent MCP stdio pool |
| `AION_SKILL_SYSTEM_PROMPT_MODE` | `index` | Skill inclusion mode |
| `AION_SOUL_MEMORY_USER_SPLIT` | `1` | Include SOUL/MEMORY/USER in prompt |

See `.env.example` for full list with comments.

## Development Notes

### Debugging Tool Events
Tool events (start/end/error) are emitted via `TOOL_EVENT_QUEUE` in `src/main.py`. These are accessible from `src/agent_pipeline.py` during streaming.

### Session Management
- Sessions indexed by `(session_id, profile_name, user_id)`
- MCP tools cached per session to avoid re-discovery
- Sandbox files written to `data/sessions/<session_id>/` (classic chats) or
  `data/projects/<slug>/sessions/<session_id>/` (project chats, from
  `conversations.project_id`). Single resolver: `session_fs` / `session_root`
  in `src/session_workspace.py` (never build `data/sessions` by hand); the
  backend primes it with `src.projects.sessions.prime_session_root` (in
  `get_agent`, session file endpoints, purge) and hands
  `AION_SESSION_ROOT` / `AION_PROJECT_ROOT` to MCP workers and the sandbox.
  Project chats read `data/projects/<slug>/context/` (`SOUL.md`, `docs/`,
  `derived/`) under the read-only prefix `project/` (`resolve_for_read`;
  `safe_resolve` refuses it; container mount of `context/` only on
  `/project:ro`, so `sessions/` of other members is never mounted). Never
  delete/recreate `context/` itself: running containers keep the old mount.

### Testing
- Tests live in `src/test/` (e.g., `test_memory.py`, `test_search.py`)
- Run tests with: `python -m pytest src/test/ -v`

### Chat auth (chat-ui)

Password auth for chat-ui uses the unified `users` table and HMAC tokens (`src/chat_auth.py`).

**Modern variable names (use these):**
| Variable                       | Purpose                                                 |
|--------------------------------|---------------------------------------------------------|
| `AION_CHAT_PASSWORD_AUTH=1`    | Enable password auth (else open chat)                   |
| `AION_CHAT_AUTH_SECRET`        | JWT secret for `/auth/login` tokens (32+ chars)         |
| `AION_SETUP_CHAT_IDENTIFIER`   | First admin username (only `-y` / `--import-state`)     |
| `AION_SETUP_CHAT_PASSWORD`     | First admin password (only `-y` / `--import-state`)     |

```bash
./scripts/upgrade-aion.sh           # invoca upgrade-aion
./scripts/upgrade-aion.sh --docker  # idem in flusso Docker
./scripts/upgrade-aion.sh --dry-run # mostra cosa cambierebbe senza scrivere
```

**Storage:**
- Users live in the ORM table `users` (DB unificato, `AION_DB_URL`,
  default `data/aion.db`).
- Chat persistence uses the same unified schema (`conversations`, `messages`, …).

**Provisioning users:**
- Setup wizard: `./scripts/setup-aion-env.sh` (interactive, or automated via `AION_SETUP_CHAT_IDENTIFIER` / `AION_SETUP_CHAT_PASSWORD`)
- REST: `POST /admin/users` (admin API) or via Next.js Admin UI dashboard
- Manual SQL: hash with `python -m src.chat_auth hash`

Generate the auth secret with `openssl rand -hex 32`.

### Admin auth (always on, Grafana-style)

The `/admin/*` router is **always protected** independent of chat auth:

| Variable                              | Default | Purpose                                                       |
|---------------------------------------|---------|---------------------------------------------------------------|
| `AION_ADMIN_PASSWORD_AUTH`            | `1`     | `0` opens `/admin/*` (dev escape hatch only)                  |
| `AION_SETUP_ADMIN_BOOTSTRAP`          | `1`     | Bootstrap a default admin if none exists                      |
| `AION_SETUP_ADMIN_DEFAULT_IDENTIFIER` | `admin` | Default admin username                                        |
| `AION_SETUP_ADMIN_DEFAULT_PASSWORD`   | `admin` | Default admin password (must change at first login)           |

- `require_admin_role` in `src/api/auth_login.py` enforces a Bearer chat token
  and the admin **area** of each `/admin/*` route (route table in
  `src/access/admin_areas.py`; super-admin role = all areas).
- The user model has a `users.roles` JSON-list column and a
  `users.must_change_password` flag (migration `d1a23b4f0001`).
- The chat token is HMAC-signed with `user_row_id:identifier:roles_csv:exp:sig`
  (backward-compatible with the legacy 3-field form).
- First-login flow (admin-ui + chat-ui): non-blocking `/change-password`
  banner. Skip key in localStorage:
  `aion_admin_change_pw_skipped_until` (24h).

See [`docs/clients/admin-ui.md`](docs/clients/admin-ui.md#admin-auth-always-on)
for the full design.

### SSO Migration & Auth Modes

The system supports `password`, `microsoft`, and `google` auth modes (via `PUT /admin/auth/login-mode`). 
Switching from password to an SSO mode places the system in a migration state.
- Existing users must log in via password first, and are then blocked by a required "link account" modal.
- Users without a password get a one-time **email link** to set it themselves (`POST /admin/auth/setup-links`, also sent on SSO→password / SSO→SSO switches and on unlink). The admin only sees the delivery outcome (`setup_links: {sent, failed, missing_email}`), never a password or token. Without SMTP they issue a one-time temporary password instead (`temp_passwords`, shown once to the admin).
- No auto-provisioning links identities by email automatically.
- In SSO mode regular accounts are created **only** at first SSO login: `POST /admin/users` returns 409 `sso_active_user_creation_disabled` and the default-admin/setup bootstraps are skipped. The one exception is a deliberate **local account** (`local_account: true`, `users.local_account`, always also `sso_migration_exempt`, user role only): username + password for third parties without SSO, created from admin-ui with a risk acknowledgement; it can sign in with its password under SSO (the chat-ui login page always shows SSO + username/password), is never linked to SSO and has no 2FA under SSO. See `docs/security/sso-migration.md`.
- New-account policy (`auth_settings.sso_signup_policy`: `open` | `allowlist` | `closed`, list of emails/`@domains` in `sso_signup_allowlist`) via `GET/PUT /admin/auth/signup-policy`; enforced in `resolve_user` only for new accounts (`sso_signup_closed`, `sso_signup_not_allowed`).
- A user is pending while they have a password **or** an active setup link. Migration links expire after `AION_SSO_TEMP_PASSWORD_TTL_DAYS` (default 7); legacy temp passwords stay valid until expiry. Local passwords are cleared on link, admins included.
- Every switch to SSO starts a new migration: only identities confirmed after `migration_started_at` count as migrated.
- Break-glass: `AION_SSO_FORCE_PASSWORD=1` restores password login for everyone; `python -m src.auth.recover set-password <user>` (or `docker compose -f docker-compose.ghcr.yml exec backend ...`) gives a migrated admin a temporary password; the admin-ui login then shows the password form again.
- TOTP 2FA policy applies only while `login_mode=password`; after a switch to SSO, users who already enrolled keep TOTP (required at password login) until they link SSO.

See `docs/security/sso-migration.md` for the full migration flow.

### Password setup by email (admins never see passwords)

- `POST /admin/users` requires `email`, takes no `password`, and emails an invite link; `POST /admin/users/{id}/password-link` sends a reset/invite link. Responses carry only `{sent, expires_at|error}`.
- Tokens: `password_setup_tokens` (sha256 only, single use, link `/set-password#token=…` built from `AION_PUBLIC_CHAT_URL`). Public endpoints in `src/api/auth_password_setup.py`: `/auth/password/setup/inspect`, `/auth/password/setup`, `/auth/password/forgot` (always 202, rate limited). Logic in `src/auth/password_setup.py`.
- SMTP per tenant (`smtp_settings`, password encrypted, write-only) via admin-ui → Settings → SMTP (`GET/PUT /admin/smtp`, `POST /admin/smtp/test`); mailer in `src/notifications/`.
- Env: `AION_PASSWORD_INVITE_TTL_HOURS` (72), `AION_PASSWORD_RESET_TTL_MINUTES` (60), `AION_EMAIL_PLATFORM_NAME`, `AION_PASSWORD_FORGOT_LIMIT_PER_IP` (10), `AION_PASSWORD_FORGOT_LIMIT_PER_ACCOUNT` (3).
- **Without SMTP** the same actions fall back to a random temporary password (`deliver_password_setup` → `issue_temp_passwords`), returned once in the response (`delivery: "temp_password"`), never in audit/logs; email becomes optional. While `users.temp_password_expires_at` is set, login/`/auth/me` return `password_change_required` and `require_chat_auth` (chat + `/admin/*`) answers 403 `password_change_required` until `/auth/change-password`; no 24h skip.
- The recover CLI is unchanged (break-glass). See `docs/security/password-setup-email.md`.

### Two-factor authentication (TOTP)

Admin-toggled (`PUT /admin/auth/2fa`), applies only to the password login while `login_mode=password`.
`POST /auth/login` returns `mfa_required` + `mfa_token`; the session token is issued by `/auth/2fa/*`
(`src/api/auth_mfa.py`, logic in `src/auth/mfa/totp.py`). Recovery: admin reset, `python -m src.auth.mfa reset <user>`
or `AION_2FA_FORCE_DISABLE=1`. See `docs/security/two-factor-auth.md`.

### Access control (groups and rules)

Single decision point in `src/access/` (`principal.py` caller + cached rules,
`policy.py` decisions, `store.py` writes); never query `access_grants` directly
(every query filters `subject_type`). Rules exist on **two levels** in
`access_grants`: groups (`subject_type="group"`, `user_groups` + members) and
single users (`subject_type="user"`, personal rules). For each item (profile,
skill, MCP server, native tool group, admin permission, chat feature) a rule
**allows** or **denies** it (`action` `allow`/`deny`, exact ids). A personal
rule always decides (both directions); otherwise a user can use an item when
one group allows it and none denies it (deny wins between groups); by default
nothing (`combine_rules`, personal allows first for the default-profile
fallback). Groups are optional; at most one group per tenant is the default
group (`user_groups.is_default`) that new accounts and SSO-created users join
(none if unset). Super-admins (`admin` role) and service accounts have no
groups and no personal rules: super-admins are unrestricted, service accounts
get every chat item and no admin area. Promotion clears groups and rules,
demotion leaves the user with nothing. API in `src/api/admin_groups.py`
(`/admin/groups*`, `/admin/users/{id}/groups|rules|effective-access`,
`/admin/access/catalog|conflicts|overrides`); `POST /admin/users` takes
optional `group_ids` (omitted = default group) and `rules`, both needing
`groups`; personal rules are never set on oneself or a super-admin
(`ensure_can_set_user_rules`, audit `user.rules.update`). Roles are
read from the DB per request (cache `AION_ACCESS_CACHE_TTL_SEC`). Rules are set on whole **plugins**
(`resource_type` `plugin`, expanded per subject by `src/access/plugin_rules.py`; a plugin rule
replaces that subject's older `skill` / `mcp_server` rules on its parts, which otherwise stay
valid). Plugin/tool
rules never strip an assigned profile: they gate only what users add
themselves (private profiles, `/v1/integrations` via `configurable_mcp_servers`).
Private profiles: table `user_profiles`, logic in `src/access/private_profiles.py`,
API `/v1/me/profiles*`, chat-ui page `/profiles`; `usr_*` slugs are owner-only,
mirrored in `profile_manager` (overlay loaded at startup) and filtered by the
owner's current permissions in `get_agent`. Permissions come in pairs on the
same resource, shown in the admin-ui "Autorizzazioni" tab (columns "Pannello
admin" / "Chat"): `admin_section` ids `profiles`/`plugins` (older halves: `skills`, `mcp`)/`projects`/`schedules`/
`whatsapp`/`telegram`/`accounts`/`groups`/`signin`/`service_accounts`/
`settings`/`observability` (each full access; none = no admin panel;
dashboard and security open to every panel user; the old Memoria page is now
Progetti, `/admin/memory|ltm|stm` debug routes are super-admin only) and `chat_feature`
ids `private_profiles`/`schedules`/`whatsapp`/`telegram`/`projects`/`api_keys` (gate in
`src/api/chat_features.py`, `403 feature_not_allowed`; `/auth/me` sends
`chat_features`). `profiles`/`plugins`/`skills`/`mcp` only manage the items allowed in
the matching tab or created by the user (`src/access/manage.py`, table
`managed_resources`); installing/removing MCP servers is super-admin only;
assigning groups needs `groups`. Every `/admin/*` route must be in the table of
`src/access/admin_areas.py` (checked by `require_admin_role`, test
`test_admin_rbac.py`); anti-escalation in `src/access/escalation.py`. Creating
API keys is the `api_keys` chat feature (limits stay per user). Migration
`m1j2p3h041` reset the old rules; `z4w5c6u054` (also the merge of two Alembic
heads) added `is_default`, moved `users.can_create_api_keys` to personal rules
and took service accounts out of groups and `admin:areas`. See
`docs/security/groups-and-permissions.md` and `docs/clients/private-profiles.md`.

### Tamper-evident activity log (audit chain)

Every event in `audit_log` is chained (`src/audit_chain/`, migration `c7e8d9b056`):
`entry_hash = SHA256(canonical(event incl. prev_hash))`, `signature = HMAC(K[seq-1], entry_hash)`,
then the key evolves (`K[n] = SHA256(tag‖K[n-1])`) and the old one is overwritten; `seq` is the
gap-free chain position, head + current key in `audit_chain_state`. K0 is sealed with AION's
RSA public key (`src/audit_chain/keys/aion_audit_key.pub`, `sealing.py`, RSA-OAEP) and only the
envelope is stored (`genesis_sealed`); without the key file K0 stays in clear until
`seal_pending_genesis` (startup) seals it. AION opens envelopes with its private key via
`scripts/aion_audit_unseal.py` (never commit a private key). No external anchoring yet. Write only through
`src.data.audit.record_admin_action` (`critical=True` fails closed with `AuditWriteError`; used for
`mcp_custom.vulnerabilities_accepted`, written before installing). `AuditChainMiddleware` adds
caller IP / user agent / user to every event and records `admin.change` for successful mutating
`/admin/*` calls without an explicit event, plus `user_profile.*` / `project.*` chat actions
(`CHAT_ACTIONS`). Triggers make `audit_log` append-only (never `DELETE` rows in code or tests).
Super-admin API `/admin/audit-chain*`, admin-ui page `/audit`. See `docs/security/audit-chain.md`.

### Projects (shared workspaces)

Projects are optional shared workspaces (`PLAN_projects.md`, phases in
`PLAN_projects_phases.md`); nobody is auto-joined. Single entry point `src/projects/` (`service.py`
projects/members/access rule, `settings.py` per-tenant limits in
`project_settings`, `conversation.py` chat → project). Members live in
`project_members` (`users.id`, roles `owner`/`admin`/`member`; migration
`q5n6t7l045`). Admins (`service.is_manager` / `can_manage`) manage like the
owner; only the owner (`can_own`) deletes or transfers the project.
Access = super-admin OR (chat feature `projects` AND member); only existing,
active, human users can be invited. Context documents (phase 3):
`src/projects/documents.py` (table `project_documents`, limits of
`project_settings`, background extraction into
`context/derived/docs/<doc>/pages/`, list in the project prompt), API
`/v1/projects/{slug}/documents*` (owner uploads/deletes, members read). Memory (phase 4):
the project of a turn comes **only** from `conversations.project_id`
(`prime_session_root`); no request field selects it. Classic chats have only personal (+ `global`) Mnemos
memory; project chats add `project:<slug>`. Notes record `author` and
`source_profile` (migration `u9r0x1p049`). Project memory API
`/v1/projects/{slug}/memory*` (`src/api/v1/project_workspace_memory.py`):
members read and correct, only the owner adds / deletes by hand (D9,
`403 project_memory_owner_only`); in a project chat `memory_forget` is built
only for the owner, always scoped to the current user / active project; the
legacy `project:default` is never a Mnemos scope. SQL QueryMemory is
**personal** everywhere: per user and `database_key`
(`src/memory/sql_query_memory/database_key.py`, `server:host/db` from the MCP
env resolved per user), search filtered by the active profile's databases;
no SQL project (migration `t8q9w0o048` copied shared rows to members).
Automations (phase 5): `scheduled_jobs.project_id` (NULL = personal job,
sidebar "Automazioni"; set = job of that project, project panel tab
"Automazioni", runs are project chats), private to the creator; rules in
`src/projects/automations.py` (`schedules` feature AND project access, checked
on create / resume / run; otherwise paused with `pause_reason`); project
deletion deletes its jobs (migration `v0s1y2q050`).
Admin and migration (phase 6): `/admin/projects*` + `/admin/project-settings`
(`src/api/admin_projects.py`, admin area `projects`), admin-ui page
`app/projects/page.tsx` (table, detail, members, ownership, memory
moderation, limits tab). Migration `w1t2z3r051` deleted the legacy `default`
project (chats made classic; its notes and those of other orphan project
scopes are moved by `x2u3a4s052` to the personal memory of the source chat's
user, unresolvable ones kept `archived`; slug reserved in
`service.RESERVED_SLUGS`), put legacy members in the group
`progetti-migrazione` (chat feature `projects`), seeded folders / `SOUL.md`,
and dropped the legacy schema (`projects.display_name|datasource_key|
profile_slug|scope_mode`, `sql_query_project_members`,
`cached_sql_queries.project_id`, `scheduled_jobs.sql_query_project`,
`tg_*.project_slug`) and the APIs `/v1/query-memory/projects*`,
`/admin/query-memory/projects*`, `/v1/project-memory/*`. Telegram has no
projects.

### Cards look (chat-ui)

chat-ui agents, projects and automations pages share `chat-ui/components/poster/` (look of AION
Desktop, CSS kept aligned with it; graphics only, no Desktop logic). `color`/`symbol` ids: `src/ui_look.py` =
`chat-ui/lib/look.ts` (test `test_ui_look.py`), columns from migration `l0o1o2k066`. Personal agents are
created and edited only in `components/my-profiles/AgentEditorDialog.tsx`, saved once at the end.
See `docs/clients/chat-ui.md`.

### Agent folders and knowledge documents

Users see profiles as **agents** (UI, docs, `/agents` + `agent` aliases in the
API); code, DB, env vars and `/admin/profiles*` keep "profile". Each global
profile lives in its own folder `config/profiles/<slug>/` (`<slug>.yaml`,
`SOUL.md`, `docs/`, `derived/docs/<doc>/pages/`); flat `<slug>.yaml` files are
migrated by `src/runtime/profile_layout.py` (ProfileManager, `sync_config.py`).
Admins attach knowledge documents to a global agent (admin-ui → Agenti →
Documenti, `/admin/profiles/{slug}/documents*` in
`src/api/admin_agent_documents.py`); logic in `src/agent_documents.py` (table
`agent_documents`, migration `b6d7c8a055`), reusing the project extraction
pipeline and `project_settings` limits. Every chat of the agent reads them under
the read-only prefix `agent/` (`session_workspace.bind_session_agent` in
`get_agent`, `AION_AGENT_ROOT`, container mounts `/agent/docs|derived:ro`,
Landlock read paths); the list joins the system prompt and the agent cache key.
Users allowed to use the agent list / download them (`/v1/agents/{slug}/documents*`,
chat-ui `AgentFilesSection`). See `docs/configuration/profiles.md`.

### Datasets (RAG knowledge base)

Agent/project documents were replaced by **Datasets** (`src/datasets/`):
library datasets are linked many-to-many to global agents (`agent_datasets`);
each project has a hidden `kind='project'` dataset created on first upload
(`/v1/projects/{slug}/files*`). Native tools `dataset_search`,
`dataset_read_pages`, `dataset_list_documents`, `dataset_grep`,
`dataset_fetch_file` (`src/runtime/dataset_tools.py`) resolve the permitted
datasets server-side from the agent links plus `conversations.project_id`
and wrap document content as untrusted. Files live in
`data/datasets/<dataset_id>/`, vectors in the Qdrant sidecar (`AION_QDRANT_URL`,
`AION_QDRANT_API_KEY`; rebuildable, startup reconciliation reindexes if
missing). Parsing/OCR runs in child processes (`parse_child.py`, Office to PDF
with LibreOffice), jobs are persisted in `dataset_jobs` and handled by the
in-process worker (`worker.py`, one backend process). Embedding/OCR/reranker
come from Settings (`AION_EMBEDDING*`, `AION_OCR_*`, `AION_RERANK_*`); without
an embedding endpoint the built-in fastembed MiniLM model is used. Index
generations are blue/green (`indexes.py`); per-dataset Default/Custom
embedding/rerank/OCR overrides live in `dataset_model_settings`
(`model_settings.py`, `GET/PUT /admin/datasets/{id}/model-settings` and
`/v1/projects/{slug}/files/model-settings`, keys encrypted/masked) and changing
the embedding starts a reindex. Legacy tables/files stay for one
release and are migrated at startup (`migration.py`, banner
`/admin/dataset-migration`). Admin UI: Admin → Dataset; chat UI: project File
panel and read-only agent files. See `docs/datasets/overview.md` and
`PLAN_datasets.md`.

### Per-profile LLM defaults

A profile may set its base model and reasoning level ("Modelli LLM" tab in the
admin-ui and chat-ui profile editors): YAML `llm: {provider, reasoning}` for
global profiles, columns `user_profiles.llm_provider|reasoning_level`
(migration `y3v4b5t053`) for private ones. chat-ui applies them on profile
selection / new chat (values stored on an existing chat win); the backend uses
them as fallback when a turn names none (`src/runtime/profile_llm.py`, provider
in `get_agent`, reasoning in `/v1/chat/*`, `AgentPipeline.run_stream`,
channels). WhatsApp/Telegram channel `default_thinking_level` wins over the
profile. chat-ui sends `llm_provider_name: "__default__"` for an explicit
"default model" pick. See `docs/configuration/profiles.md`.

### Service accounts

Non-human accounts for integrations: `users` rows with `account_type='service'`,
identifier `svc-<slug>` (prefix reserved; generated from the name unless the API pins `slug`), managed only by admins via
`/admin/service-accounts` (`src/api/admin_service_accounts.py`, data helpers in
`src/data/service_accounts.py`). They authenticate only with admin-created API keys
(user scopes, mandatory expiry ≤ 365 days; no key ever reaches `/admin/*`); they have
no groups or personal rules and use every chat item; password/SSO/chat tokens are refused,
`disabled_at` rejects keys (`api_key_owner_disabled`), LTM is off unless
`metadata.service.ltm_enabled`. `GET /admin/users` hides them unless
`?include_service=1`. See `docs/security/service-accounts.md`.

### WhatsApp channel

Employees chat with AION from WhatsApp via Meta Cloud API (`src/channels/whatsapp/`,
webhook + `/v1/me/whatsapp*` in `src/api/v1/whatsapp.py`, `/admin/whatsapp*` in
`src/api/admin_whatsapp.py`); kill switch `AION_WHATSAPP_FORCE_DISABLE=1`.
See `docs/integrations/whatsapp.md`.

### Telegram channel

Users chat with personal AION assistants on Telegram (`src/channels/telegram/`,
long polling via aiogram, `/admin/telegram*` in `src/api/admin_telegram.py`).
The channel configuration lives **only in the DB** (`tg_settings`, one encrypted
JSON row per tenant, manager token included), edited from Admin → Telegram via
`GET/PUT /admin/telegram/settings`; `AION_TELEGRAM_*` env vars are ignored. A save
restarts only the in-process gateway, never the API container. Logic in
`src/channels/telegram/settings_store.py`.
Telegram conversations are regular AION sessions (sidebar, writable from chat-ui,
live-followable), sharing the turn plumbing with WhatsApp in
`src/channels/session_turn.py`. Groups are disabled behind
`GROUPS_ENABLED` in `src/channels/telegram/groups.py` (code kept).
See `docs/telegram/RUNBOOK.md`.

### One-click update (aion-updater sidecar)

The admin-ui "Update now" button (`VersionUpdateBanner` → `components/update/*`)
calls `/admin/update/*` (`src/api/admin_update.py`), an admin-only proxy to the
`updater` sidecar (`docker/updater/server.py`, `docker/Dockerfile.updater`,
compose profile `updater` in `docker-compose.ghcr.yml`). The sidecar mounts
`docker.sock` and runs the same `install.sh upgrade --yes --progress-file
data/updater/status.json` hop chain (`--plan` prints the chain as JSON).
`AION_UPDATER_MODE=1` keeps the sidecar out of per-hop restarts; it is recreated
at the end. Hybrid test mode: `AION_UPGRADE_FINAL_LOCAL=1` + `AION_LOCAL_REPO_DIR`
add a final `local` hop built from the clone (`upgrade_runner.py --to local`).
See `docs/deployment/self-update.md`.

### Windows file server (SMB) connector

`smb_files` MCP server (`config_std/plugins/smb_files/servers/smb_files/server.py`, logic in `src/tools/smb_files/`) lets the
agent read/write files on company Windows shares with the **calling user's own** Windows credentials
(NTLM, NTFS ACLs apply; no delete tool). The admin configures up to 20 servers per tenant in admin-ui →
Settings → File server (`/admin/smb` globals + `/admin/smb/servers*` in `src/api/admin_smb.py`, tables
`smb_settings` + `smb_servers`): alias, host, allowed shares (optionally read-only) and a **credential set**.
Agent paths are `alias/Share/path`. Users enter `SMB_USERNAME`/`SMB_PASSWORD` (set `DEFAULT`, required) and
optional `SMB_USERNAME__<SET>`/`SMB_PASSWORD__<SET>` per extra set in chat-ui; the extra pairs reach the
process as JSON via the `${AION_USER_SMB_FILES__*}` wildcard (`src/runtime/dynamic_credential_fields.py`
adds them to the form). Passwords are `write_only` (`GET /v1/integrations/credentials/...` answers 403
`secret_write_only`). An `auth_guard` stops retries after the first logon failure, per credential set, to
avoid AD account lockout.
Dev servers: `docker compose -f docker-compose.dev.yml --profile smb up samba samba2` (host ports 1445/1446).
See `docs/mcp/smb-files.md`.

### Remote MCP approvals (direct HTTP + form elicitation)

Catalog connectors with `transport: native_http` (`gmail`, `google_drive`, `google_calendar`)
keep their `remote-bridge` registry entry but are called directly over HTTP by
`src/mcp_native_http.py` instead of the `mcp-remote` Node bridge (`MCPStdioWorker._run_native_http`
in `src/mcp_manager.py`). Every request declares MCP form elicitation (stateless protocol
`2026-07-28`); when the server answers `input_required`, `src/runtime/elicitation_wait_registry.py`
emits the `mcp_elicitation` tool event, chat-ui shows `ElicitationCard` and posts the choice to
`POST /v1/conversations/{id}/elicitations/{eid}` (`src/api/v1/elicitation.py`), then the call is
replayed with `requestState` + `inputResponses`. One card per tool and turn: parallel calls share
it, the answer is reused for `AION_MCP_ELICITATION_REUSE_SEC` (120, "always" for the chat). The
timeline keeps only the outcome notice (no message). Kill switch
`AION_MCP_NATIVE_HTTP=0`; timeout `AION_MCP_ELICITATION_TIMEOUT_SEC` (300). See
`docs/mcp/native-http-elicitation.md`.

### Preinstalled connectors (Gmail, Microsoft 365)

Catalog rows with `preinstalled: true` (today `gmail` and `ms365`) are installed at startup by
`ensure_preinstalled_connectors()` (`src/mcp_preinstalled.py`, idempotent), cannot be uninstalled
(`DELETE /admin/mcp/{name}` → 409 `preinstalled_connector`) and stay hidden from users until the
admin saves the OAuth client. The Plugins page opens `PreinstalledConnectorDialog` (guide driven by the
row's `setup_guide`, Client ID/secret, scopes, availability) instead of the generic dialog.
Catalog scopes are fixed; admin-added scopes live in `oauth_config.extra_scopes` and are appended
by `with_extra_scopes` (`src/mcp_connector_catalog.py`). For Microsoft the dialog also sets the
account type, stored as `oauth_config.tenant` (`organizations`, `consumers` or a directory) and
swapped for `/common` in the endpoints by `with_microsoft_tenant`; Entra screenshots in
`admin-ui/public/sso-guide` and `ms365-guide`. See `docs/mcp/gmail-setup.md` and `docs/mcp/microsoft-365.md`.

### Tenant branding

Admins set the company logo (light + optional dark), favicon and primary colour
(light/dark hex) from admin-ui → Settings → Brand. Data lives in the DB
(`branding_settings`, `branding_assets`; logic in `src/branding/`), admin API
`/admin/branding*` (`src/api/admin_branding.py`), public read-only API
`GET /branding` + `GET /branding/assets/{kind}` (`src/api/branding.py`, used by
the login pages too). Uploads are validated by magic bytes and SVGs with
active content are refused. Frontends apply colours via `lib/branding/*` and
`components/brand/BrandingSync.tsx`, and logos via `ChatBrand`/`AdminBrand`.
Emails embed a PNG/JPEG logo as `cid:` and colour the buttons. **Product rule:**
with a custom logo, "Powered by AION" (link to aion-asa.com) is always shown
under every logo and in the email footer. Never make it optional. See
`docs/configuration/branding.md`.

### Release notes (changelog + news)

`feat`/`fix` changes add `releases/next/<slug>.md` (`type`, `it`, `en`; see `releases/README.md`),
written for users. CI assembles `releases/X.Y.Z(.en).md` on the release PR, the portal shows them
at `docs.aion-asa.com/changelog/agents/` and the Control Plane gets a draft news item
(`scripts/release_notes.py`). Never edit the assembled files on the release branch.

### Documentation
- Single source of truth: `docs/` directory
- Rendered site: `website/` (Docusaurus)
- Authoring guidelines: `docs/standard/authoring.md`

## Code Comments (required)

Code written in this repository must be **well commented**, so that a reviewer
can understand the **purpose** of each piece of code without reverse-engineering
it. Comments explain *why* the code exists and *what it is for*, not just
*what* each line does.

- **Module / file header**: every new file (Python module, TS/TSX component,
  script, migration) starts with a short docstring/comment stating its purpose,
  its role in the system and who uses it (e.g. "Webhook receiver for Meta Cloud
  API: verifies signature, then hands messages to the dispatcher").
- **Functions, classes, components, endpoints**: a docstring (Python) or JSDoc
  (TS) describing the purpose, the meaning of non-obvious parameters and return
  values, side effects (DB writes, network calls, cache invalidation, emitted
  events) and when/by whom it is called.
- **Non-trivial blocks**: before a multi-step block, a one-line comment stating
  the intent of the step (e.g. "# Resolve the AION user linked to this phone
  number before creating the conversation").
- **Explain the why**: business rules, security decisions, workarounds,
  edge cases, ordering constraints, magic values and thresholds always get a
  comment with the reason (and a link to `docs/`, an issue or external docs
  when relevant).
- **No noise**: don't paraphrase obvious lines (`i += 1  # increment i`);
  prefer clear names plus a comment on the intent.
- **Keep them true**: when changing code, update or remove the comments that
  describe it; a stale comment is worse than none.
- **Language**: comments and docstrings in English, consistent with the rest
  of the codebase.
- Tests: each test (or test class) states which behaviour/scenario it covers.

## Known Conventions

- Kebab-case for file names: `agent-pipeline.md`, `chat-history-and-fts.md`
- Frontmatter required in MD files: `title`, `sidebar_position`, `description`
- Mermaid diagrams supported in docs
- API paths use `/v1/` prefix (e.g., `/chat`, `/profiles`)
