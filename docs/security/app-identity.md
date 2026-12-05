---
title: Third-party app identity
sidebar_position: 7
description: Forward-auth, app registration and on-behalf-of (OBO) tokens that let third-party applications act as a signed-in AION user without any shared internal secret.
---

# Third-party app identity

Lets an application hosted next to AION (e.g. AION Apps) know **who** the
signed-in AION user is and call AION **on that user's behalf**, with its own
credential. Disabled by default: set `AION_APP_IDENTITY_ENABLED=1`.

## Building blocks

1. **Forward-auth** – `GET /auth/verify` validates the AION session and
   returns the identity in response headers.
2. **App registry** – admins register an app and get its own credential
   (`aionapp_…`, shown once, stored only as a hash).
3. **On-behalf-of exchange** – `POST /v1/apps/token`: app credential + user
   assertion → short-lived, scope-limited token (`aionobo.…`).

Apps never use the internal chat-ui secret; none of these routes accept it.

## Forward-auth

`GET /auth/verify` accepts only a real chat session (`Authorization: Bearer`).
API keys, service accounts and OBO tokens are refused (401). The user must
exist and be active.

| Response header | Content |
|---|---|
| `X-AION-User-Id` | stable AION user id |
| `X-AION-User-Identifier` | login identifier |
| `X-AION-User-Email` / `X-AION-User-Name` | email, display name |
| `X-AION-User-Groups` | comma-separated roles/groups |
| `X-AION-App` / `X-AION-App-Assertion` | only when an app slug is given (`X-AION-App` header or `?app=`): the slug and a short-lived user assertion for that app |

Values are control-character-stripped and percent-encoded; responses are
`Cache-Control: no-store`. If the app restricts groups, users outside them get
403 `app_access_denied`.

Caddy:

```caddyfile
app.example.com {
  forward_auth backend:8001 {
    uri /auth/verify?app=crm
    copy_headers X-AION-User-Id X-AION-User-Identifier X-AION-User-Email X-AION-User-Name X-AION-User-Groups X-AION-App X-AION-App-Assertion
  }
  reverse_proxy crm:3000
}
```

`forward_auth` removes any client-sent header it copies, so a client cannot
inject `X-AION-*` values. Make sure the list covers every `X-AION-*` header the
upstream trusts.

nginx (every `X-AION-*` header is **set** from the verify response, so a value
sent by the client is always overwritten, even when empty):

```nginx
location / {
  auth_request /_aion_verify;
  auth_request_set $aion_id    $upstream_http_x_aion_user_id;
  auth_request_set $aion_ident $upstream_http_x_aion_user_identifier;
  auth_request_set $aion_email $upstream_http_x_aion_user_email;
  auth_request_set $aion_name  $upstream_http_x_aion_user_name;
  auth_request_set $aion_grp   $upstream_http_x_aion_user_groups;
  auth_request_set $aion_app   $upstream_http_x_aion_app;
  auth_request_set $aion_asr   $upstream_http_x_aion_app_assertion;
  proxy_set_header X-AION-User-Id         $aion_id;
  proxy_set_header X-AION-User-Identifier $aion_ident;
  proxy_set_header X-AION-User-Email      $aion_email;
  proxy_set_header X-AION-User-Name       $aion_name;
  proxy_set_header X-AION-User-Groups     $aion_grp;
  proxy_set_header X-AION-App             $aion_app;
  proxy_set_header X-AION-App-Assertion   $aion_asr;
  proxy_pass http://crm:3000;
}
location = /_aion_verify {
  internal;
  proxy_pass http://backend:8001/auth/verify?app=crm;
  proxy_set_header Authorization $http_authorization;
  proxy_pass_request_body off;
  proxy_set_header Content-Length "";
}
```

Any new `X-AION-*` header must be added to the list above; never forward a client-supplied one.

## Admin routes (`/admin/apps`, admin role)

`GET` list, `POST` create (credential returned once), `GET/PATCH /{id}`
(name, description, scopes, profiles, groups, `disabled`),
`POST /{id}/rotate` (new credential, old one and all issued tokens die),
`POST /{id}/revoke` (permanent). All mutations are audited.

## On-behalf-of exchange

```http
POST /v1/apps/token
Authorization: Bearer aionapp_…
{"assertion": "aionasr.…", "scopes": ["chat"], "ttl_sec": 600}
```

Returns `access_token`, `token_type`, `expires_in`, `scope`, `profiles`,
`user`. Rules:

- `scopes` must be a subset of the app's granted scopes (403 `scope_not_allowed`).
- The assertion must be unexpired, issued for **this** app and **unused**: it is single-use (`jti` replay cache, 401 `assertion_replayed`). The user must still satisfy the app's group restriction.
- The user is re-checked (exists, active); `profiles` = app profiles ∩ the
  user's own access rules (groups) (403 `no_profiles_available` if empty). The
  token can never exceed what the real user may do.

The OBO token is validated on **every** request: signature, expiry, app still
active, credential version unchanged (rotate/revoke/disable kill it at once),
user still active and still in the app's allowed groups, and scopes intersected
with the app's *current* grant (narrowing applies to live tokens at once). It is accepted only by endpoints guarded by
`require_chat_scope` for a scope it carries (e.g. `chat`); `require_chat_auth`
and `/admin/*` refuse it. Chat and OpenAI-compatible endpoints also enforce the
app's profile list.

## Claims for the data bridge (#201)

OBO token claims: `typ=obo`, `sub` (AION user id), `app` (app id), `aud` (app
slug), `scp` (scopes), `prf` (profiles), `ver` (credential version), `iat`,
`exp`. The reserved scope `data:bridge` marks tokens meant for the bridge; no
AION endpoint accepts it, so the bridge verifies the token via the same
signing key or by calling AION.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `AION_APP_IDENTITY_ENABLED` | `0` | master switch (routes return 404 when off) |
| `AION_APP_ASSERTION_TTL_SEC` | `60` | user assertion lifetime |
| `AION_APP_OBO_TTL_SEC` | `600` | maximum OBO token lifetime |
| `AION_APP_TOKEN_RATE_LIMIT_PER_MIN` | `60` | `/v1/apps/token` requests/min, per IP and per app |

Signing uses `AION_CHAT_AUTH_SECRET`; without it the exchange returns 503.

## Limitations / follow-ups

- The assertion replay cache is in-process (the backend runs a single worker); horizontal scaling would need a shared store.
- No cookie/redirect session flow for browsers; the proxy forwards the Bearer token.
- No dedicated external-user account type and no per-app roles.
- OBO tokens are not accepted on `/v1/integrations` (MCP credential management);
  agent runs started through chat use the user's own MCP connections.
