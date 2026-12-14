---
sidebar_position: 4
title: Web search and page fetch
description: Let the agent search the web and read web pages, and how to configure the search providers.
---

# Web search and page fetch

Web search lets an agent look things up on the internet and read web pages, so its answers can cite current sources instead of relying only on the model's training data. This page is for **administrators** who decide which profiles get web access and which search provider (Tavily, Brave, SearXNG) to use.

AION can expose two Haystack **in-process** (built into the backend, not MCP) tools, defined in the registry `config/native_tool_registry.yaml` (and optional overlay `config/native_tool_registry.local.yaml`):

- **`web_search`**: querying of one or more providers (Tavily, Brave Search API, SearXNG) with deterministic fallback.
- **`web_fetch_page`**: download of the text content of a single URL (preference [Scrapling](https://github.com/D4Vinci/Scrapling) `Fetcher`, optional stealth, fallback `httpx`).

## Enablement by profile

In the profile YAML (e.g. `config/profiles/research_docs.yaml`):

```yaml
native_tool_groups:
  - web_research
skills:
  - web_research_protocol   # recommended: citations and responsible use
```

`native_tool_groups` is **separate** from `mcp_servers`: it lists only bundles defined in `native_tool_registry.yaml` (merge with `native_tool_registry.local.yaml` if present).

Like an MCP server, a group missing from the profile means the capability is gone:
without `web_research` the agent has no `web_search` / `web_fetch_page` (not even via
`tool_search`) and chat-ui hides the web search toggle. Deep research is a separate
group (`deep_research`) and must be removed too if the profile must not reach the web.

## Environment variables (`.env`)

| Variable | Role |
|-----------|--------|
| `AION_NATIVE_TOOL_REGISTRY_PATH` | YAML registry path (default `config/native_tool_registry.yaml`) |
| `AION_NATIVE_TOOL_REGISTRY_LOCAL_PATH` | Optional overlay |
| `AION_WEB_SEARCH_TAVILY_ENABLED` | `1` to use Tavily |
| `AION_WEB_SEARCH_BRAVE_ENABLED` | `1` to use Brave |
| `AION_WEB_SEARCH_SEARXNG_ENABLED` | `1` to use SearXNG |
| `AION_TAVILY_API_KEY` | Tavily API key |
| `AION_BRAVE_SEARCH_API_KEY` | Brave key (`X-Subscription-Token`) |
| `AION_SEARXNG_BASE_URL` | Instance base URL (e.g. `https://search.example.org`, without trailing slash) |
| `AION_WEB_SEARCH_DEFAULT_PROVIDER` | `tavily`, `brave` or `searxng` |
| `AION_WEB_SEARCH_FALLBACK_ORDER` | CSV of fallback providers |
| `AION_WEB_SEARCH_MAX_RESULTS` | Results limit (1–20) |
| `AION_WEB_SEARCH_TIMEOUT_SEC` | Search HTTP timeout |
| `AION_WEB_FETCH_TIMEOUT_SEC` | Page fetch timeout |
| `AION_WEB_FETCH_MAX_BYTES` / `AION_WEB_FETCH_MAX_CHARS` | Response size limits |
| `AION_WEB_FETCH_ALLOWLIST_REGEX` | If not empty, only URLs matching the regex |
| `AION_SCRAPLING_STEALTH_ENABLED` | `1` to attempt `StealthyFetcher` when `prefer_stealth=true` |
| `AION_TAVILY_SEARCH_DEPTH` | `basic`, `advanced`, `fast`, `ultra-fast` |

Complete values and comments: [`.env.example`](../../.env.example) in the root of the repository.

## Allowlist organizational and user filter (chat)

| Variable | Role |
|-----------|--------|
| `AION_WEB_SEARCH_ALLOWED_HOSTS` | CSV of hosts allowed by the organization (e.g. `docs.python.org,github.com,*.wikipedia.org`). Normalization: lowercase; `www.` prefix ignored in matching. |
| `AION_WEB_SEARCH_ENFORCE_GLOBAL_ALLOWLIST` | If `1` and the previous list is **non-empty**, every `web_search` and `web_fetch_page` is limited to those domains. The client can send `web_search_restrict_hosts` (array) to further **restrict**; if a user host is not within the org allowlist → JSON error `host_not_in_org_allowlist` without network calls. If the user does not send hosts, only the org ceiling applies. |
| `AION_WEB_SEARCH_REQUIRE_CLIENT_OPT_IN` | If `1`, web search is considered **disabled** until the client explicitly sends `web_search_enabled: true` (POST `/chat` or `/v1/chat/stream`). |

**Effective merge (backend):** calculated per request via `contextvars` set in `AgentPipeline.run_stream` starting from the JSON body (`web_search_enabled`, `web_search_restrict_hosts`, max 20 hosts).

**Providers:** with a non-empty effective list, **Tavily** receives `include_domains` only for entries without wildcards (the other patterns remain covered by the URL post-filter). **Brave** and **SearXNG** do not expose a reliable native equivalent: a **post-filter** is applied to the results, as for Tavily, after the response.

## `web_fetch_page` and filter priority

Order applied on the requested URL:

1. `http://` / `https://` scheme
2. Effective host allowlist (org + user as above), if not empty
3. `AION_WEB_FETCH_ALLOWLIST_REGEX`, if not empty (match on the full URL)

All steps must be satisfied.

In **Admin → Settings**, the **Web search** section allows setting toggles, keys, **organizational host allowlist** (`AION_WEB_SEARCH_ALLOWED_HOSTS`), **enforce**, and **client opt-in** without manual editing of the file. Sensitive keys are **masked** on read (`GET /admin/settings`); on save, they are not overwritten if the sent value is the placeholder `***`.

In the **chat-ui**, **+** menu → **Web search** (switch) and **Controlled WEB search…** (host modal) send `web_search_enabled` and `web_search_restrict_hosts` on each POST `/chat`; the state can be persisted in the browser-side `localStorage`.

After modifications to the `.env`, it is recommended to **restart the API backend**.

## SearXNG

The instance must have the output `format=json` enabled (see [SearXNG API documentation](https://docs.searxng.org/dev/search_api)).

## Scrapling and Docker

`pip install "scrapling[fetchers]"` enables the advanced HTTP fetcher; stealth mode requires a browser and heavily increases image size and resources. In production, HTTP/httpx is recommended, and stealth only if necessary.

## Setup and upgrade scripts

- `./scripts/setup-aion-env.sh` (wizard): optional **Web search** block after OCR.
- `./scripts/upgrade-aion.sh`: append of missing keys via `upgrade_core.py` (`_ensure_web_search_env_keys`), visible with `--dry-run`.

## Integration API (`/v1/tools/web-*`)

Extensions such as AION Apps can search and read the web through AION Agents with **the same providers, fallback order and allow-lists** configured above, so the admin sets them up once. Provider keys never leave AION Agents. Nothing is configured separately for this API.

| Endpoint | Body | Response |
|---|---|---|
| `POST /v1/tools/web-search` | `{query, max_results?, restrict_hosts?}` | `{provider, results: [{title, url, snippet, provider}]}` |
| `POST /v1/tools/web-fetch` | `{url, max_chars?}` | `{url, mode, chars, truncated, text}` (cleaned, truncated text) |
| `GET /v1/tools/web-search/availability` | — | `200` `{any_enabled, enabled, default_provider}`; `404 web_search_not_configured` if no provider is enabled (404, not 503: the endpoint is a probe, an unconfigured provider is not a server fault) |

**Authentication.** `X-Api-Key` (or Bearer) with the dedicated scope `tools:web`; deny by default (`403 missing_scope` without it). Create the key from chat-ui or, for integrations, as a service account key in Admin → Service accounts (see [API keys](../security/api-keys.md)).

**Fetch safety (SSRF).** Only `http`/`https`, no credentials in the URL, ports 80/443 (`AION_TOOLS_WEB_FETCH_PORTS`). The host is resolved by the server and every address must be public: loopback, private, link-local (cloud metadata `169.254.169.254`), CGNAT, multicast, reserved, NAT64 (`64:ff9b::/96`) and IPv4-compatible (`::/96`) forms are refused, as are IPv4-mapped IPv6 addresses whose embedded IPv4 is non-public (`400 blocked_address`). The connection is pinned to the validated IP (no DNS rebinding), redirects are followed manually (max 5) and re-checked at each hop, and the org allow-list (`AION_WEB_SEARCH_ALLOWED_HOSTS`) and `AION_WEB_FETCH_ALLOWLIST_REGEX` apply to the URL and every redirect. Only `gzip`/`deflate` content encodings are accepted and decompression is capped at the byte limit (bomb-safe). Size and time are bounded by `AION_WEB_FETCH_MAX_BYTES` and `AION_WEB_FETCH_TIMEOUT_SEC`; env proxies are ignored. PDFs and binary content answer `415`.

**Rate limit and audit.** `AION_TOOLS_WEB_RATE_LIMIT_PER_MIN` calls per key (default 30, `429` + `Retry-After`; in-process, the backend runs a single worker). Each call writes an `audit_log` row (`tools.web_search` / `tools.web_fetch`) with query length, provider, result count or target host and outcome — never the key, the query text or the full URL.

## Legal notes

Respect ToS of providers and target sites; the tool does not replace human judgment on what is lawful to scrape in a given context.
