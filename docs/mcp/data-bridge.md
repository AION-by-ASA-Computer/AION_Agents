---
title: Data bridge
sidebar_position: 8
description: Programmatic access to MCP connections (`/v1/connections`) for users and service accounts - discovery, tool calls and resource reads with the caller's own credentials, guardrails, limits and audit.
---

# Data bridge

The data bridge exposes the MCP connections of AION (ERP, databases, file servers, ...) to **code that is not a chat turn**: an integration, a build-time script or a service account that needs the data a connection can reach. Every call runs with the **credentials and permissions of the caller** — the same ones the agent would use for that user — and goes through the same guardrails.

It is the first part of issue #201. Sync jobs (cache / materialization of connection data) are **not** included: see [Next steps](#next-steps).

## Endpoints

All under `/v1/connections`; paths use the connection **slug** (`server_slug` of the MCP registry).

| Method and path | Scope | Purpose |
|---|---|---|
| `GET /v1/connections` | `connections:read` | Connections available to the caller, with `usable`, `is_configured`, `user_enabled` |
| `GET /v1/connections/{slug}/tools` | `connections:read` | Tool name, description and JSON input schema (build-time discovery) |
| `GET /v1/connections/{slug}/resources` | `connections:read` | Resources exposed by the connection |
| `GET /v1/connections/{slug}/resources/read?uri=&offset=` | `connections:read` | Read a resource; text is capped, `truncated` + `offset` page it |
| `POST /v1/connections/{slug}/tools/{tool}/call` | `connections:call` | Execute a tool: body `{"arguments": {...}}` |

A tool call answers `{"content": [{"type": "text", "text": ...}], "truncated": bool, "is_error": bool, "structured_content"?: ...}`. Binary content is described (`"omitted": true`), never inlined.

## Access model (denied by default)

* **API keys** need a dedicated scope: `connections:read` for discovery/reads, `connections:call` to execute tools. Keys without them get `403 missing_scope` (see [API keys](../security/api-keys.md#scopes)). Service accounts (`svc-<slug>`) use API keys, so they work the same way.
* **Chat tokens** (a logged-in user) act as that user, as everywhere else.
* **Anonymous callers are refused**: a connection never runs with a shared identity.
* **The internal / BFF identity is refused too.** Server-to-server calls made with the internal secret carry no end user, so the bridge answers `403 authentication_required`; a backend that needs data must call with the user's chat token or an API key.
* **Profile scoping.** The caller's profile is resolved as the agent path does (`aion_std` or `AION_DEFAULT_PROFILE`, or `?profile=<slug>` on any endpoint; group rules apply, `403 profile_not_allowed` if the profile is not usable). A connection is visible only if its slug is in that profile's `mcp_servers` (after the user's own switches); otherwise it answers `404`, like an unknown one.
* Visibility then mirrors the agent path: the connection must exist in the MCP registry and be enabled for users by the admin (otherwise `404`, no existence leak); a connection the user switched off answers `403 connection_disabled`; missing per-user credentials answer `409 credentials_required` with an `oauth_start` URL.
* **Tools are denied by default.** A tool is callable only if (1) it passes the admin `enabled_tools` allow-list when one is set (`403 tool_not_enabled`), (2) the server advertises it (`404` otherwise) and (3) it is declared read-only (`readOnlyHint: true`) **or** the admin lists it in the connection's `bridge_allowed_tools`. Unannotated or state-changing tools answer `403 tool_not_allowed`. `GET .../tools` shows `callable` and `read_only` per tool.
* **Resources are allow-listed.** The URI must be well formed (≤ 2048 chars, no control characters, no `..` segments, also encoded), use an allowed scheme (`AION_DATA_BRIDGE_RESOURCE_SCHEMES`, default `https,http`, extendable per connection with `bridge_resource_schemes`), match `bridge_resource_prefixes` if the admin set them, and be one the server **advertises** in `resources/list`. `file://` is refused unless `AION_DATA_BRIDGE_ALLOW_FILE_RESOURCES=1`. Failures answer `403 resource_denied`; the listing is filtered with the same rules.

## Limits

| Limit | Variable (default) | Error |
|---|---|---|
| Request body | `AION_DATA_BRIDGE_MAX_ARG_BYTES` (256 KiB, read with a cap before parsing) | `413 arguments_too_large` |
| Result size | `AION_DATA_BRIDGE_MAX_RESULT_BYTES` (1 MiB, text and `structured_content` share it) | truncated, `truncated: true`; an oversized `structured_content` is replaced by `structured_content_omitted: true` |
| Per-call time | `AION_DATA_BRIDGE_TIMEOUT_SEC` (60) | `504 upstream_timeout` (hung worker is recycled) |
| Rate per caller | `AION_DATA_BRIDGE_RATE_LIMIT` / `_WINDOW_SEC` (60 / 60 s) | `429 rate_limited` + `Retry-After` |
| In-flight calls per caller | `AION_DATA_BRIDGE_MAX_CONCURRENT` (4) | `429 too_many_concurrent_calls` |
| Kill switch | `AION_DATA_BRIDGE_ENABLED` (1) | `0` → every endpoint answers `404` |

The rate limit is enforced by an in-process limiter (the backend runs `--workers 1`) **and** the shared Redis one; if Redis fails the in-process limiter still applies, so the gate never opens. Discovery results are cached for 30 s in bounded caches (256 entries), and lists are capped at 500 items. Note that the MCP SDK returns whole results, so the upstream read itself is bounded only by the timeout; the caps above limit what is returned to the caller.

Upstream failures answer `502 upstream_error` with a generic message: the raw error is only logged (it may echo data).

## Audit

Every operation writes one `audit_log` row: `operation` = `data_bridge.tool_call | list_connections | list_tools | list_resources | read_resource`, `resource_type` = `mcp_connection`, `resource_id` = slug, `actor` = caller, and a payload with tool name, profile, outcome, HTTP status, `via`, `api_key_id`, duration and result size. **Arguments, resource URIs and returned data are never recorded.** Denied attempts are recorded too, discovery paths included (`outcome` = the error code); refusals that happen before an identity exists (anonymous, internal, profile denied) are not.

## Identity hook for on-behalf-of (#197)

The caller identity is resolved in **one function**: `resolve_bridge_identity()` in `src/runtime/data_bridge.py`. It returns a `BridgeIdentity` (`user_id`/`tenant_id` = who the call runs as; `principal`/`via`/`api_key_id` = who is audited; `on_behalf_of` reserved). When the on-behalf-of token of #197 lands it plugs in there only: validate the token, fill `on_behalf_of` and, if it impersonates a user, return that user as the execution identity. No other bridge code reads the auth object.

Execution goes through `McpGateway` (`ManagerGateway` by default): a per-user synthetic session (`__bridge__<user>__<profile>`) registers the user context in `mcp_manager`, so the worker and the injected credentials are the user's own and are never shared across callers. Resources use new `list_resources` / `read_resource` operations of the MCP stdio worker.

## Next steps

* **Sync jobs**: scheduled cache/materialization of connection data, built on this API (out of scope here).
* On-behalf-of identity (#197) in `resolve_bridge_identity`.
