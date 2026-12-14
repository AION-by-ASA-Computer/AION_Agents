---
sidebar_position: 5
title: Extension settings
description: Contract of GET /v1/extensions/settings, the read-only, secret-free endpoint that lets extensions such as AION Apps follow the settings configured once in AION Agents.
---

# Extension settings

Extensions (for example **AION Apps**) must *follow* what an administrator
configured once in AION Agents instead of duplicating it. `GET
/v1/extensions/settings` returns a versioned snapshot of those settings. It
is read-only and **never contains secrets**.

Implementation: `src/api/v1/extensions_settings.py`. Tests:
`src/test/test_extensions_settings.py`.

## Authentication

An [API key](../security/api-keys.md) with the dedicated scope
**`extensions:read`**, sent as `X-Api-Key: aion_...` or `Authorization:
Bearer aion_...`.

| Caller | Result |
|---|---|
| Key with `extensions:read` | `200` |
| Key without the scope | `403 missing_scope` |
| Chat token, BFF secret, anonymous (auth off) | `403 api_key_required` (machine contract: keys only) |
| No credentials (auth on) | `401` |

Keys are created by users (chat-ui → Settings → API keys) or admins (service
accounts). The scope is never granted implicitly.

## Response (`version: 1`)

```json
{
  "version": 1,
  "web_search": {
    "enabled": true,
    "providers": [
      { "name": "tavily", "default": false },
      { "name": "searxng", "default": true }
    ]
  },
  "llm": {
    "openai_compatible": { "base_path": "/v1", "model_selector": "<profile>@<provider>" },
    "providers": [
      { "name": "main", "display_name": "Main", "model": "qwen3", "role": "default" },
      { "name": "alt", "display_name": "Alt", "model": "gpt-x", "role": "alternative" }
    ]
  },
  "branding": { "platform_name": "AION" },
  "locale": { "default_language": "en", "supported_languages": ["de", "en", "es", "fr", "it"] }
}
```

| Field | Meaning | Source |
|---|---|---|
| `version` | Integer contract version. Additions keep it; breaking changes bump it. | code |
| `web_search.providers` | Only **enabled** providers (`tavily`, `brave`, `searxng`); a disabled one is absent. `default` marks the configured default. `enabled` is `false` when the list is empty. | `AION_WEB_SEARCH_*_ENABLED`, `AION_WEB_SEARCH_DEFAULT_PROVIDER` |
| `llm.openai_compatible.base_path` | Path of AION Agents' OpenAI-compatible API, relative to the public API URL. LLM calls go through it; credentials stay in AION Agents. | `/v1` |
| `llm.openai_compatible.model_selector` | Template to pick a provider: `<profile>@<provider name>`. | |
| `llm.providers[]` | Enabled providers: `name` (slug), `display_name`, `model`, `role` (`default` or `alternative`), default first. | Admin → LLM providers |
| `branding.platform_name` | Product name shown to users. | `AION_EMAIL_PLATFORM_NAME` (default `AION`) |
| `locale` | Server default UI language and the supported set. | `AION_DEFAULT_UI_LANGUAGE` |

Deliberately **not** exposed: API keys, provider base URLs (they can embed
credentials or internal hosts), SearXNG URLs, any environment value.

## Caching

The response carries a strong `ETag` and `Cache-Control: private,
max-age=0, must-revalidate`. Send `If-None-Match` to get `304` when nothing
changed; the client keeps its copy.

## Audit

Each served `200` writes one `audit_log` row: `operation =
extensions.settings.read`, `actor` = key owner, `resource_id` = API key id,
payload `{"version": 1}`. `304` responses are not audited.

## Notes for AION Apps

- Poll with `If-None-Match` (e.g. at startup and every few minutes) rather than copying values.
- Unknown fields must be ignored by the client (compatible additions).
- Scope vs. other open work: the scope is defined next to the existing ones in `src/api/auth/scopes.py`; once the web-search API (#200) and service-account scope work land, align by adding their scopes to the same list and, if one key must serve several, by passing multiple scopes to `require_chat_scope`.
