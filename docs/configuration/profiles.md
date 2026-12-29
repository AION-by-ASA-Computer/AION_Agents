---
sidebar_position: 2
title: Agent profiles
description: What an agent profile is, when to create one and how to write its YAML file.
---

# Agent Profiles (YAML)

An **agent profile** defines a specialised assistant: its name, its instructions (persona and rules), the skills it knows and the tools it may use. In Chat UI, users pick a profile before chatting (for example a generic assistant, a data analyst or a security auditor). Profiles are YAML files in `config/profiles/<slug>/` (one folder per agent) and can also be managed from the [Admin UI](../clients/admin-ui.md). This page is for **administrators** who design profiles; it covers when to create a new one, the file structure and best practices.

## Philosophy: Why separate profiles?

### Separation of responsibilities

The system separates three distinct dimensions:

```mermaid
graph TD
    A[Profile] --> B[Agent Behavior]
    A --> C[Enabled Skills]
    A --> D[Tool Access]
    
    E[Session] --> F[Specific conversation]
    G[User] --> H[Personalization]
    
    A -.-> E
    G -.-> A
```

| Dimension | What it defines | Why separate |
|------------|----------------|-----------------|
| **Profile** | "Who the agent is" (persona, tool access, skills) | Independent of conversation |
| **Session** | "What we are talking about" (current conversation) | Independent of the profile |
| **User** | "Who you are" (cross-session personalization) | Independent of conversation and profile |

**Why profiles:**
1. **Reuse:** The same profile can serve many sessions and many users
2. **Personalization:** The same user can use different profiles for different tasks
3. **Composition:** Profile = Persona + Skills + Tool Access

---

## Canonical files in `config/profiles/`

Each agent has its own folder:

```text
config/profiles/<slug>/
├── <slug>.yaml          # the profile
├── SOUL.md              # optional, see SOUL / MEMORY / USER
├── docs/                # knowledge documents uploaded by an admin (originals)
└── derived/docs/<doc>/  # their extracted text: pages/pNNNN.txt + manifest.json
```

Older installs had flat files (`config/profiles/<slug>.yaml`). They are moved
into the folder automatically at startup and by `scripts/sync_config.py`
(which still reads the flat templates of `config_std/profiles/`). When both a
flat file and a folder copy exist with different content, the folder copy
wins and the flat file is left in place with a warning, for the admin to
remove. Logic in `src/runtime/profile_layout.py`.

The loader only reads `*.yaml` with slug `[a-z0-9_]+`. Files duplicated by Finder (`generic_assistant copy.yaml`), backups (`*_OLD.yaml`) or names with spaces are **ignored** with a WARNING log. Do not create them in the profiles folder: use git or Admin export for versions. `upgrade-aion.sh` automatically removes the patterns `* copy*` and `*_OLD*` after the sync from `config_std/`.

---

## When to create a new profile?

### ✅ Create a profile when:

#### 1. Different agent persona
The agent has a specific role different from the default:

```yaml
# Example: "Security Auditor" Profile
name: Security Auditor
description: Expert in security, auditing, compliance
instructions: "You are a senior Security Auditor... Focus on risk identification..."
skills:
  - security_audit
  - compliance_check
  - threat_analysis
mcp_servers:
  - security_scanner
  - vulnerability_db
```

**When:** The agent must behave differently (persona, focus, style).

#### 2. Different tool set
The agent has access to different tools:

```yaml
# Example: "Backend Developer" Profile
mcp_servers:
  - code_analysis
  - git_tools
  - prometheus
  - grafana
```

**When:** The agent must do different things (backend vs frontend vs security).

#### 3. Different enabled skills
The agent has different functionalities:

```yaml
# Example: "Data Analyst" Profile
skills:
  - data_analysis
  - visualization
  - statistical_tests
```

**When:** The agent must perform specific tasks (data analysis, coding, writing).

### ❌ Do NOT create a profile when:

#### 1. Only for a change in environment variables
**Problem:** The `AION_*` variables are global, not per profile.

**Solution:** Use the same profile, modify the environment variables.

#### 2. For minor differences
**Problem:** Small differences in tone or style do not justify a new profile.

**Solution:** Modify the `instructions` of the existing profile.

#### 3. For every new user
**Problem:** A profile per user creates unnecessary proliferation.

**Solution:** Use the same profile, change `user_id` for cross-session personalization.

---

## Structure of a YAML profile

```yaml
name: Prometheus Specialist
description: Prometheus and Grafana expert for monitoring and auditing
instructions: |
  You are a Prometheus & Grafana Expert Assistant.
  Your task is to help users with any infrastructure-related request,
  whether it is queries, dashboards or document analysis.
skills:
  - core_protocol
  - infra_audit
  - promql_library
  - memory_protocol
native_tool_groups:
  - mnemos
mcp_servers:
  - prometheus
  - grafana
  - query_memory
  - ocr
  - session_sandbox
  - skills_hub
```

### Required fields

| Field | Description | Example |
|-------|-------------|---------|
| `name` | Displayed name (how the user sees it) | "Prometheus Specialist" |
| `description` | Short description of the purpose | "Prometheus and Grafana expert" |
| `instructions` | Agent persona (tone, style, scope) | Detailed text of the behavior |

### Optional fields

| Field | Description | Example |
|-------|-------------|---------|
| `skills` | List of enabled skills | `["promql_library", "grafana_dashboard"]` |
| `mcp_servers` | List of accessible MCP servers | `["prometheus", "grafana"]` |
| `subagents` | Slugs of the other profiles this agent may delegate to with `delegate_to_agent` (intersected with the profiles the user may use; depth 1). A non-empty list also attaches the hidden `delegation` system skill automatically: do not list it in `skills`. See [Sub-agents](../agents/subagents.md) | `["legal_reviewer", "sql_analyst"]` |

| `llm` | Default model and reasoning level of the profile's chats ("Modelli LLM" tab in admin-ui). `provider` is an LLM provider slug, `reasoning` one of `off`, `min`, `medium`, `max`. Omitted = system default (default provider, thinking on at `medium`). See [LLM defaults per profile](#llm-defaults-per-profile) | `{provider: "fast_model", reasoning: "min"}` |

**Built-in Plan/HITL:** the `orchestration` MCP server (`draft_execution_plan`, `list_session_execution_plans`, `get_execution_plan`, `update_execution_plan`, `mark_task_completed`, `type: in_process`) is **automatically** injected into each profile by `build_all_tools` — do **not** list it in `mcp_servers` (Plan Mode is global in chat-ui). The approved plan is SSOT on DB/SQLite, not in `workspace/execution_plan_*.md` files.

---

## LLM defaults per profile

A profile can choose the base model (an LLM provider from Settings → LLM
providers) and the reasoning level its chats start with. Admins set them in
admin-ui → **Profili** → **Modelli LLM**; users set them on their private
profiles in chat-ui → **I miei profili** → **Modelli LLM**. Anyone who may edit a
profile may choose any enabled provider: providers have no per-group rules.

```yaml
llm:
  provider: fast_model   # llm_providers.slug
  reasoning: min         # off | min | medium | max
```

How the values are applied:

| Where | Model | Reasoning |
|---|---|---|
| chat-ui, new chat or profile picked | Profile provider (else the `is_default` provider) | Profile level (else thinking on at `medium`) |
| chat-ui, existing chat | Value stored on the chat, else the profile's | Value stored on the chat, else the profile's |
| REST API (`/v1/chat/*`) | `llm_provider_name` of the request, else the profile's, else system default | `reasoning_effort` / `thinking_enabled` of the request, else the profile's, else system default |
| Automations, A2A, slash commands | Profile's, else system default | Profile's, else system default |
| WhatsApp | Profile's, else system default | Channel `default_thinking_level` first, else the profile's |
| Telegram | Profile's, else the `is_default` provider | Channel `default_thinking_level` first, else the profile's |

The user can still change model and thinking in the chat composer. When the
user explicitly picks the **default** model, chat-ui sends
`llm_provider_name: "__default__"`, which means "system default" and skips the
profile's provider. A disabled or deleted provider is ignored: the chat falls
back to the system default, and both editors show it as unavailable.

Logic in `src/runtime/profile_llm.py` (provider in `get_agent`, reasoning in
`src/api/v1/chat.py`, `AgentPipeline.run_stream` and
`src/channels/session_turn.py`); chat-ui in
`chat-ui/lib/chat/profile-llm-defaults.ts`. Private profiles store the values
in `user_profiles.llm_provider` / `user_profiles.reasoning_level` (Alembic
revision `y3v4b5t053`).

---

## Agent knowledge documents

An admin can attach company documents to a **global** agent (admin-ui →
**Agents** → **Documenti**): procedures, how data is laid out, how a
department works. Every chat that uses the agent can read them, whoever the
user, as long as the user may use the agent (the usual
[group rules](../security/groups-and-permissions.md)). Personal agents have no
documents.

- **Upload**: the original goes to `config/profiles/<slug>/docs/`; its text is
  extracted in the background into `derived/docs/<doc>/pages/`, with the same
  pipeline, child process and limits as [project documents](../clients/projects.md)
  (`project_settings`: types, size, count, space, pages). One extraction runs
  at a time, shared with projects.
- **In the chat**: the system prompt lists the documents (name, path, state);
  the agent reads them with the sandbox read tools under the read-only prefix
  `agent/` (`agent/docs/...`, `agent/derived/docs/<doc>/pages/pNNNN.txt`).
  Only `docs/` and `derived/` are exposed: the YAML and `SOUL.md` never are,
  and nothing under `agent/` is writable. A new, deleted or newly extracted
  document applies from the next turn.
- **Users**: chat-ui lists the documents in the **File** tab of the right
  panel (**Agent files**) and lets users download the originals. Upload,
  retry and delete are admin only.
- **Deleting the agent** deletes its documents and extracted text.

| API | Who | Purpose |
|---|---|---|
| `GET/POST /admin/profiles/{slug}/documents` | admin area `profiles` | List (with usage and limits) / upload |
| `GET /admin/profiles/{slug}/documents/{id}/download` | admin area `profiles` | Original file |
| `POST /admin/profiles/{slug}/documents/{id}/retry` | admin area `profiles` | Extract again |
| `DELETE /admin/profiles/{slug}/documents/{id}` | admin area `profiles` | Delete |
| `GET /v1/agents/{slug}/documents` | users allowed to use the agent | Read-only list (404 otherwise) |
| `GET /v1/agents/{slug}/documents/{id}/download` | users allowed to use the agent | Original file |

Uploading and deleting need write access to the agent (`src/access/manage.py`).
Code: `src/agent_documents.py`, `src/api/admin_agent_documents.py`,
`src/api/v1/agent_documents.py`, table `agent_documents` (Alembic revision
`b6d7c8a055`).

**Docker / sandbox.** `config/` is bind-mounted (`./config:/app/config`), so
documents persist on the host and survive upgrades. Sandbox containers mount
only `docs/` and `derived/` of the agent, read-only, at `/agent/docs` and
`/agent/derived` (`AION_AGENT_ROOT=/agent`). The host path is derived from
`AION_SANDBOX_HOST_DATA_DIR` (its parent is the checkout, so `<checkout>/config`).
If you move profiles with `AION_PROFILES_WRITE_DIR` to a folder that is not
bind-mounted from the host, Podman cannot mount the documents.

---

## Best practices for profiles

### 1. Keep names concise

**Good:**
```yaml
name: Prometheus Specialist
slug: prometheus_specialist
```

**Bad:**
```yaml
name: Super Mega Prometheus and Grafana Specialist Agent
slug: super_mega_prometheus_and_grafana_specialist_agent
```

**Why:** Long names are difficult to remember and use.

### 2. Limit the number of MCP servers

**Advice:** 3-5 MCP servers per profile max.

**Why:**
- Too many tools confuse the agent
- Increases latency for tool discovery
- Makes the system prompt too long

**Example:**
```yaml
# OK: Focused
mcp_servers:
  - prometheus
  - grafana

# Avoid: Too many
mcp_servers:
  - prometheus
  - grafana
  - memory
  - ocr
  - session_sandbox
  - code_analysis
  - git_tools
  - security_scanner
```

### 3. One skill at a time

**Advice:** Do not enable too many skills in the same profile.

**Why:**
- Skills can conflict (e.g., two skills for the same tool)
- System prompt becomes confusing
- Difficult debugging

**Example:**
```yaml
# OK: Focused
skills:
  - promql_library

# Avoid: Too many
skills:
  - promql_library
  - grafana_dashboard
  - data_analysis
  - security_audit
  - code_review
  - infrastructure_monitoring
```

### 4. Clear and concise instructions

**Good:**
```yaml
instructions: |
  You are a Prometheus Specialist Assistant.
  Your task is to help with Prometheus queries and Grafana dashboards.
  Always use the prometheus and grafana tools to answer.
```

**Bad:**
```yaml
instructions: |
  You are an Assistant.
  You can do many things: queries, code, writing, analysis.
  You are not sure what to do always.
  Sometimes use prometheus tools, sometimes grafana, sometimes others.
  Be polite and helpful.
  Try to be precise but also concise.
  But sometimes be detailed.
  I don't really know what to say here.
  Maybe add more here to fill up.
```

**Why:** Confusing instructions lead to unpredictable behavior of the agent.

### 5. Unique and consistent slugs

**Rule:** The slug must be unique and consistent with the name.

```yaml
name: Prometheus Specialist
slug: prometheus_specialist  # OK: kebab-case, descriptive
```

**Avoid:**
```yaml
slug: prom  # Too short, not descriptive
slug: Prometheus_Specialist  # Not kebab-case
slug: p_specialist  # Not clear
```

---

## Design patterns for common profiles

### 1. Specialist Profile

**Pattern:** Profile focused on a specific domain.

```yaml
name: Data Analyst
slug: data_analyst
description: Expert in data analysis, visualization, statistics
instructions: |
  You are an expert Data Analyst.
  Your task is to help with data queries, visualizations and statistical analysis.
skills:
  - data_analysis
  - visualization
  - statistical_tests
mcp_servers:
  - database_query
  - visualization
  - statistics
```

**When:** When a specific area of expertise is needed.

### 2. Generalist Profile

**Pattern:** Versatile profile for general tasks.

```yaml
name: Generic Assistant
slug: generic_assistant
description: All-rounder assistant for general tasks
instructions: |
  You are a Generic Assistant.
  Your task is to help with any general request.
  Use the available tools to answer.
skills:
  - general_knowledge
mcp_servers:
  - generic_tools
```

**When:** When there is no specific specialization.

### 3. Security Profile

**Pattern:** Profile focused on security and auditing.

```yaml
name: Security Auditor
slug: security_auditor
description: Expert in security, auditing, compliance
instructions: |
  You are a senior Security Auditor.
  Your task is to identify security risks, audit systems, verify compliance.
skills:
  - security_audit
  - compliance_check
  - threat_analysis
mcp_servers:
  - security_scanner
  - vulnerability_db
  - compliance_check
```

**When:** For security, auditing, compliance tasks.

### 4. Developer Profile

**Pattern:** Profile focused on development and coding.

```yaml
name: Backend Developer
slug: backend_developer
description: Expert in backend development, code analysis, debugging
instructions: |
  You are an expert Backend Developer.
  Your task is to help with coding, debugging, code review.
skills:
  - code_analysis
  - debugging
  - code_review
mcp_servers:
  - code_analysis
  - git_tools
  - linting
```

**When:** For software development, coding, debugging tasks.

---

## Profiling and composition

### How profiles interact with sessions and users

```mermaid
sequenceDiagram
    participant User
    participant API
    participant Profile
    participant Session
    
    User->>API: POST /chat {profile: "Prometheus Specialist", session_id: "abc"}
    API->>Profile: Get profile "Prometheus Specialist"
    Profile-->>API: Profile config
    API->>Session: Get/Create session "abc"
    Session-->>API: Session context
    API->>Profile: Generate system_prompt(user_id="user123")
    Profile-->>API: System prompt with YAML instructions + skill + USER (optional)
    API->>Session: Save user message
    API->>Agent: Run agent with system prompt
```

**Flow:**
1. Client specifies `profile` and `session_id`
2. API loads the profile
3. Profile generates system prompt with user context (`user_id`)
4. Session provides conversation context
5. Agent combines everything to generate answer

### Cross-session personalization

**Why `user_id`:** Allows retrieving context from past conversations, independently of the profile or the session.

```yaml
# Example: Profile uses user_id for personalization
instructions: |
  You are an Assistant.
  The current user is: {{ user_id }}.
  Use LTM context for relevant memories about this user.
```

---

## Profiles troubleshooting

### "The agent does not do what I expect"

**Possible causes:**
1. `instructions` too vague
2. conflicting `skills`
3. too many `mcp_servers`

**Solutions:**
- Rewrite more specific `instructions`
- Remove unnecessary skills
- Reduce mcp_servers

### "The profile does not load"

**Possible causes:**
1. File does not exist in `config/profiles/`
2. YAML syntax error
3. Profile not specified correctly in the request

**Solutions:**
- Verify path: `config/profiles/filename.yaml`
- Verify YAML valid (use `yamllint`)
- Verify name in request matches the name or slug

### "Too many tool calls, slow response"

**Possible cause:** Too many MCP servers enabled.

**Solution:** Reduce `mcp_servers` to the 3-5 most relevant.

---

## Example configuration

### Minimal profile

```yaml
name: Minimal Assistant
slug: minimal_assistant
description: Minimal assistant
instructions: "You are a helpful assistant."
skills: []
mcp_servers: []
```

### Complete profile

```yaml
name: Full Stack Developer
slug: full_stack_developer
description: Expert in full stack development, coding, debugging, deployment
instructions: |
  You are a senior Full Stack Developer.
  Your task is to help with coding on frontend and backend,
  debugging, code review, deployment, infrastructure.
  
  Use the available tools to answer requests.
  Be precise, concise and professional.
  
  Remember:
  - Use the git_tools tools for Git operations
  - Use code_analysis for code analysis
  - Use prometheus/grafana for monitoring
skills:
  - code_analysis
  - debugging
  - code_review
  - infrastructure_monitoring
mcp_servers:
  - code_analysis
  - git_tools
  - prometheus
  - grafana
  - deployment
```

---

## Validation and canonical slug (P2)

- Each file in `config/profiles/` has **slug = file stem** (`aion_std.yaml` → slug `aion_std`). `get_profile()` only resolves the slug (display name only with `AION_PROFILE_LEGACY_NAME_LOOKUP=1`).
- At API startup: `validate_all()` logs warnings on missing skills/MCP; with `AION_PROFILE_VALIDATE_STRICT=1` startup fails on invalid YAML.
- `AION_DEFAULT_PROFILE` (default `aion_std`) is the only fallback if the chat request passes an unknown slug — the first profile in alphabetical order is no longer used.
- Reload: `load_all_if_stale()` compares the folder's `mtime`; `AION_PROFILE_HOT_RELOAD=1` forces the check at each `get_agent`. After admin save: `invalidate()` + reload.

| Variable | Default | Role |
|-----------|---------|--------|
| `AION_DEFAULT_PROFILE` | `aion_std` | Profile if request slug is absent |
| `AION_PROFILE_VALIDATE_STRICT` | `0` | Boot fails on schema errors |
| `AION_PROFILE_HOT_RELOAD` | `0` | mtime check every turn (dev) |
| `AION_PROFILE_LEGACY_NAME_LOOKUP` | `0` | Lookup by display name |

---

## Source files

| File / Folder | Role |
|------|-------|
| `src/agent_profile.py` | Profile manager, YAML loading |
| `src/runtime/profile_schema.py` | Pydantic validation P2.1 |
| `src/runtime/profile_llm.py` | Per-profile LLM defaults (provider, reasoning) and their precedence |
| `src/runtime/skill_alias.py` | Maps logical `artifact_protocol` → `artifact_protocol` skill file |
| `config_std/plugins/aion/skills/artifact_protocol/SKILL.md` | Tool-first file delivery protocol (replaces strategy-specific artifact skills) |
| `config_std/plugins/aion/skills/docx/SKILL.md` | Word documents with python-docx in the sandbox |
| `config_std/profiles/` | Profile templates (versioned in Git) |
| `config/profiles/*.yaml`| Active profiles loaded by the agent (local) |
| `config_std/plugins/*/skills/`, `config/plugins/*/skills/` | Skills of AION and of the organisation, referenced by name |

---

## Related documents

- [YAML Profiles](./environment.md) - Environment variables
- [Skills and System Prompt](./skills-and-prompts.md) - How skills influence the prompt
- [SOUL, MEMORY and USER](./soul-memory-user.md) - User personalization (SOUL/MEMORY deprecated, USER active)
