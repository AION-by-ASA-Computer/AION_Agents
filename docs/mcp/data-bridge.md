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
* Visibility mirrors the agent path: the connection must exist in the MCP registry and be enabled for users by the admin (otherwise `404`, no existence leak); a connection the user switched off answers `403 connection_disabled`; missing per-user credentials answer `409 credentials_required` with an `oauth_start` URL.
* **Per-tool guardrails** (same as when an agent calls the tool): the admin `enabled_tools` allow-list is enforced (`403 tool_not_enabled`), tools the server does not advertise are `404`, and **state-changing tools are denied** (`403 mutating_tool_denied`) — a tool is considered read-only when the server declares `readOnlyHint`, otherwise the name decides (create/update/delete/write/send/...). Set `AION_DATA_BRIDGE_ALLOW_MUTATING=1` to lift it deliberately.

## Limits

| Limit | Variable (default) | Error |
|---|---|---|
| Argument size | `AION_DATA_BRIDGE_MAX_ARG_BYTES` (256 KiB) | `413 arguments_too_large` |
| Result size | `AION_DATA_BRIDGE_MAX_RESULT_BYTES` (1 MiB) | result truncated, `truncated: true` |
| Per-call time | `AION_DATA_BRIDGE_TIMEOUT_SEC` (60) | `504 upstream_timeout` (hung worker is recycled) |
| Rate per caller | `AION_DATA_BRIDGE_RATE_LIMIT` / `_WINDOW_SEC` (60 / 60 s) | `429 rate_limited` + `Retry-After` |
| Kill switch | `AION_DATA_BRIDGE_ENABLED` (1) | `0` → every endpoint answers `404` |

Upstream failures answer `502 upstream_error` with a generic message: the raw error is only logged (it may echo data).

## Audit

Every operation writes one `audit_log` row: `operation` = `data_bridge.tool_call | list_tools | list_resources | read_resource`, `resource_type` = `mcp_connection`, `resource_id` = slug, `actor` = caller, and a payload with tool name, outcome, HTTP status, `via`, `api_key_id`, duration and result size. **Arguments, resource URIs and returned data are never recorded.** Denied attempts are recorded too (`outcome` = the error code).

## Identity hook for on-behalf-of (#197)

The caller identity is resolved in **one function**: `resolve_bridge_identity()` in `src/runtime/data_bridge.py`. It returns a `BridgeIdentity` (`user_id`/`tenant_id` = who the call runs as; `principal`/`via`/`api_key_id` = who is audited; `on_behalf_of` reserved). When the on-behalf-of token of #197 lands it plugs in there only: validate the token, fill `on_behalf_of` and, if it impersonates a user, return that user as the execution identity. No other bridge code reads the auth object.

Execution goes through `McpGateway` (`ManagerGateway` by default): a per-user synthetic session (`__bridge__<user>`) registers the user context in `mcp_manager`, so the worker and the injected credentials are the user's own and are never shared across callers. Resources use new `list_resources` / `read_resource` operations of the MCP stdio worker.

## Next steps

* **Sync jobs**: scheduled cache/materialization of connection data, built on this API (out of scope here).
* On-behalf-of identity (#197) in `resolve_bridge_identity`.
