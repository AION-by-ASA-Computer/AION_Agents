---
title: Activity log (tamper-evident)
sidebar_position: 8
description: How AION records admin changes, MCP installs and accepted vulnerabilities in a hash chain, and how to verify it has not been altered.
---

# Activity log (tamper-evident)

AION records the important actions in an **activity log** that cannot be changed without it showing. Each event is linked to the previous one and signed, so editing, deleting or reordering events is detected when the log is verified.

The main purpose is evidence: if a customer installs a custom MCP server whose libraries have **known vulnerabilities**, the log proves who accepted the risk, when, from where, for which package and after reading which text.

## What is recorded

| Event | When |
|---|---|
| `mcp_custom.vulnerabilities_accepted` | An admin installs a custom MCP after ticking the acceptance of responsibility. Contains the disclaimer text shown (and its SHA-256, language and version), the package SHA-256, the exact libraries to install, the vulnerabilities, the user, IP address and browser. **Written before anything is installed: if it cannot be written, nothing is installed.** |
| `mcp_custom.activate`, `mcp_custom.delete`, `mcp_custom.network` | A custom MCP goes live, is deleted, or its network addresses change. |
| `admin.change` | Any other successful change in the admin panel (`POST`/`PUT`/`PATCH`/`DELETE` under `/admin/*`): settings, LLM providers, permissions and groups, users, MCP Hub, branding, channels… The event holds the route, its parameters and the result, never the request body. |
| Detailed admin events | Where the code records an explicit event (service accounts, SMB, SMTP, branding, groups and rules, sign-in mode…), it replaces the generic `admin.change` of that request. |
| `user_profile.*` | A user creates, edits, duplicates or deletes a private profile from the chat. |
| `project.*` | A user creates, edits or deletes a project, changes its instructions or documents, adds or removes members, changes a role or transfers ownership. |
| `audit.chain_started` | First event of the log. Events recorded before the chain existed are linked right after it. |

Never recorded: chat contents, request bodies, passwords, tokens or other secrets.

Every event carries the user (name, id, roles), IP address (first `X-Forwarded-For` hop) and browser of the caller when it comes from a request.

## How the chain works

For each event *n*:

1. **Fingerprint**: `H[n] = SHA-256(canonical(event n, including H[n-1]))`. The canonical form is JSON with sorted keys and no spaces. Changing one character of an event changes its fingerprint and breaks the link of every later event. This check needs no secret.
2. **Signature**: `F[n] = HMAC-SHA256(K[n-1], H[n])`, made with the chain key of that moment.
3. **New key**: `K[n] = SHA-256(tag ‖ K[n-1])`, and `K[n-1]` is overwritten. The key cannot be computed backwards.

Whoever later has access to the server finds only the current key, so they cannot re-sign past events. Whoever knows the initial key `K0` recomputes every key and checks every signature.

Each event also has `seq`, its position in the chain (1, 2, 3, … with no gaps), besides the row's auto-increment `id`.

### Sealed initial key

Each installation generates its own random `K0` when its chain starts. `K0` is encrypted ("sealed") with **AION's public key**, shipped with the code, and the clear copy is deleted: the server keeps only the envelope (`audit_chain_state.genesis_sealed`). Nobody but the holder of **AION's private key** can open it, the customer included.

- One key pair for every installation: AION keeps no per-installation keys. The envelope travels inside the export.
- The envelope records which AION key sealed it (`sealed_key_id`, the `SHA256:` fingerprint printed by `ssh-keygen -lf`), so a future key rotation keeps old chains verifiable.
- Envelope format: RSA-OAEP with SHA-256 (`src/audit_chain/sealing.py`).
- On SQLite the chain writes run with `secure_delete` on, and after sealing an older clear `K0` the WAL is checkpointed, so overwritten keys do not linger in the database file.

Consequence: the admin page checks fingerprints, links and the head of the chain, not the signatures. A chain recomputed by someone with root access passes the local check; AION's check of the signatures catches it.

Installations without the public key (development checkouts) keep `K0` in clear and show a warning on the page; as soon as the key is present, `K0` is sealed at the next start (or the next event) and the clear copy removed.

## Verify and export

Admin panel → **Access → Activity log** (super-admins only):

- the list of events, newest first, with filters (accepted vulnerabilities, custom MCPs, admin panel, profiles, projects, user, resource) and the details of each event (payload, fingerprints, signature). Accepted vulnerabilities are highlighted;
- **Verify integrity** recomputes the whole chain and reports either *Chain intact: N events verified* or the first altered event and the reason;
- **Export** downloads a zip with `events.jsonl`, `head.json` (with the sealed `K0`), `README.txt` and `verify_chain.py`, a verifier that uses only the Python standard library. Anyone runs `python verify_chain.py` (hashes and links); the signatures are checked by AION (below).

Possible results of the verification:

| Reason | Meaning |
|---|---|
| `missing_seq` | One or more events were deleted. |
| `prev_mismatch` | The link to the previous event does not match. |
| `hash_mismatch` | The content of the event was changed. |
| `signature_mismatch` | The signature does not match: the chain was recomputed by someone without the old keys. |
| `key_index_mismatch` | The event is signed with the wrong key. |
| `head_mismatch` | The last events are missing (the chain head counts more). |
| `key_mismatch` | The current chain key does not derive from `K0`. |
| `unchained_rows` | Rows were written outside the chain (direct SQL). |

## AION key pair and signature check (AION staff)

Generate the pair once, on a trusted machine, with a passphrase:

```bash
ssh-keygen -t rsa -b 4096 -C "AION audit chain" -f aion_audit_key
```

- `aion_audit_key.pub` goes in `src/audit_chain/keys/` (shipped with the code; the folder's `.gitignore` accepts only that file).
- `aion_audit_key` (private) stays with AION, protected by the passphrase, in a vault, with an offline backup. If it is lost, no envelope can be opened any more; if it leaks, whoever has it can open every envelope and forge the signatures of any installation.
- RSA is required: Ed25519 keys only sign and cannot seal. Keys shorter than 3072 bits are refused.

To verify a customer's export with signatures:

```bash
python scripts/aion_audit_unseal.py aion-audit-chain-<date>.zip --private-key ~/keys/aion_audit_key
```

The tool asks for the passphrase, checks that the envelope was sealed with this key, opens it and verifies the whole chain. Exit code `0` = intact with valid signatures; otherwise it prints the first broken event (`signature_mismatch` = the chain was recomputed). `--print-k0` also prints `K0` for `python verify_chain.py --k0 <hex>` inside the export.

## Protection and limits

- `audit_log` is **append-only**: database triggers refuse any `UPDATE` of a chained row and any `DELETE`.
- Events are written under a lock, in one transaction with the chain head, so `seq` never has gaps or duplicates.
- Ordinary events are best effort: if one cannot be written the action still goes ahead, and the page shows how many events were lost since the last start. Critical events (the acceptance of vulnerabilities) block the action instead.
- **What it does not cover yet.** With root access to the server, someone could rebuild the whole chain from scratch with a new `K0` and a new envelope (the public key is public), or remove the last events together with the head. Detecting these cases needs copies of the fingerprints outside the server (anchoring), which is planned but not active.
- A **database backup** contains the chain key of that moment: whoever has an old backup could sign events written after it. Protect backups like the database itself.
- Restoring a database backup also restores an older chain: this is not tampering, but the events after the backup are lost.

## Reference

| Item | Where |
|---|---|
| Chain logic | `src/audit_chain/` (`crypto.py` hashes, signatures and verifier; `sealing.py` envelope of `K0`; `store.py` writing, verification, sealing, export; `middleware.py` HTTP events; `context.py` caller details) |
| AION public key | `src/audit_chain/keys/aion_audit_key.pub` |
| Signature check (AION) | `scripts/aion_audit_unseal.py` |
| Writing an event | `src.data.audit.record_admin_action(..., critical=False)` |
| Tables | `audit_log` (chain columns), `audit_chain_state` (head, current key, sealed `K0`); migrations `c7e8d9b056`, `d8f9e0c057` |
| API (super-admin) | `GET /admin/audit-chain/events`, `GET /admin/audit-chain/events/{seq}`, `GET /admin/audit-chain/status`, `POST /admin/audit-chain/verify`, `GET /admin/audit-chain/export` |
| Admin page | `admin-ui/app/audit/page.tsx` |
