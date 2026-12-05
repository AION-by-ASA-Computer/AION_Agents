---
title: Extensions
sidebar_position: 7
description: Register external apps (such as AION Apps) in AION Agents and pair them with a one-time code that hands each extension its own service-account API key.
---

# Extensions

AION Agents is the **control plane**: an *extension* is an external app (for
example AION Apps) that registers here, appears in the navigation of admin-ui
and chat-ui, and calls AION with **its own service-account API key**. The admin
never copies a secret by hand: the key is delivered to the extension through a
one-time pairing code.

:::note Proposal
The pairing design (a short-lived, single-use code exchanged at a public
endpoint) is a **proposal** for tracking issue #202, item 5, and has not been
confirmed yet. Endpoint names, code format and defaults may change after review.
:::

## Flow

```mermaid
sequenceDiagram
    participant A as Admin (admin-ui)
    participant G as AION Agents
    participant X as Extension
    A->>G: POST /admin/extensions (name, URL, icon)
    A->>G: POST /admin/extensions/{id}/pairing-codes
    G-->>A: one-time code (shown once)
    A->>X: types the code in the extension
    X->>G: POST /v1/extensions/pair {code}
    G-->>X: service-account API key (shown once)
    X->>G: calls the API with the key
```

1. **Register**: `name`, `url` (http/https only), `icon` (lucide name or emoji),
   `visible_to` (`admins` or `all`) and the scopes the key will carry. The
   extension starts `pending`, with no account and no key.
2. **Generate a code**: valid for `AION_EXTENSION_PAIRING_TTL_MINUTES`
   (default 15). Only the SHA-256 of the secret part is stored; the plaintext is
   returned once. Generating a new code revokes the previous open one.
3. **Pair**: the extension sends the code to the public endpoint. The service
   account `svc-ext-<slug>` is created (or reused on re-pairing) and receives a
   key that expires after `AION_EXTENSION_KEY_TTL_DAYS` (default 90). The
   extension becomes `active`.

## Pairing code guarantees

| Property | Behaviour |
|----------|-----------|
| Format | `aionpair_<8 chars>_<28 chars>`; the first part only locates the code, the second is the secret |
| At rest | Only a hash of the secret is stored |
| Single use | The claim is atomic: two concurrent exchanges cannot both succeed |
| Expiry | `AION_EXTENSION_PAIRING_TTL_MINUTES` |
| Attempts | At most `AION_EXTENSION_PAIRING_MAX_ATTEMPTS` (default 5) per code; a wrong secret burns an attempt, and the code is dead when they run out |
| Rate limit | `AION_EXTENSION_PAIR_LIMIT_PER_IP` requests per IP every 10 minutes (default 10) → `429` |
| Errors | Every code-dependent failure answers the same `400 invalid_pairing_code` (expired, reused, wrong, unknown): no oracle for guessing. The real reason is only in the audit log |

## Permissions

The key carries **only the scopes the admin selected**, none by default (the
extension can identify itself but not read or write conversations or files). The
account has no profile restriction beyond what is configured in
[Service accounts](./service-accounts.md), and **no scope opens `/admin/*`**.
Only scopes that exist today are accepted: `chat`, `conversations:read`,
`conversations:write`, `files:read`, `files:write`.

:::info Admin areas
Admin panel permissions (`admin:areas`) are now in `main`. The extension
registry routes (`/admin/extensions*`) are **super-admin only** (they are not
delegable through an area), and the admin-ui entry is hidden from delegated
users. An extension key still cannot open `/admin/*`. If an extension later
needs to administer a specific area, grant that area to its service account
through the areas mechanism; this feature does not do it.
:::

## Admin endpoints

All under `/admin/extensions`, admin role required, every operation audited.

| Method and path | Purpose |
|-----------------|---------|
| `GET /admin/extensions` | List with service account, permissions held by the live keys and open-code state |
| `POST /admin/extensions` | Register (`pending`) |
| `GET/PATCH/DELETE /admin/extensions/{id}` | Read, edit (`name`, `url`, `icon`, `visible_to`, `scopes`, `disabled`), delete (removes the service account and its keys) |
| `POST /admin/extensions/{id}/pairing-codes` | Generate a one-time code (returned once) |
| `POST /admin/extensions/{id}/rotate-key` | Issue a new key (returned once); the previous one stops working at once |
| `POST /admin/extensions/{id}/revoke` | Revoke the key; the extension returns to `pending` and can be re-paired |

Disabling an extension also disables its service account, so its key stops
authenticating until it is enabled again.

## Public endpoints

| Method and path | Auth | Purpose |
|-----------------|------|---------|
| `POST /v1/extensions/pair` | none (rate limited) | Exchange the code for the key |
| `GET /v1/me/extensions` | user token | Navigation entries: active extensions only; admins see all, other users only `visible_to=all`. Never returns accounts or keys |

## Navigation

admin-ui lists the extension in **Access → Extensions** (management) and in a
sidebar group; chat-ui shows an icon + name link under the main navigation. Both
read `GET /v1/me/extensions`, so visibility follows the same access rule.

## Audit

Operations: `extension.create`, `extension.update`, `extension.enable`,
`extension.disable`, `extension.pairing_code.create`, `extension.pair`,
`extension.pair.failed`, `extension.key.rotate`, `extension.revoke`,
`extension.delete`. Payloads carry ids, key prefixes and scopes, never a code or
key.

## Configuration

| Variable | Default | Meaning |
|----------|---------|---------|
| `AION_EXTENSION_PAIRING_TTL_MINUTES` | `15` | Validity of a pairing code |
| `AION_EXTENSION_PAIRING_MAX_ATTEMPTS` | `5` | Attempts per code |
| `AION_EXTENSION_PAIR_LIMIT_PER_IP` | `10` | Pair requests per IP per 10 minutes |
| `AION_EXTENSION_KEY_TTL_DAYS` | `90` | Lifetime of the key issued at pairing or rotation |

Data lives in the `extensions` and `extension_pairing_codes` tables (migration
`i7n8o9p037`, chained on the current head `p4m5s6k044`).
