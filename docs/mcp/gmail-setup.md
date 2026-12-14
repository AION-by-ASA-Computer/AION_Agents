---
title: Gmail connector (preinstalled)
sidebar_position: 7
description: How the preinstalled Gmail connector works, how an administrator activates it with their own Google Cloud OAuth app, and how to add OAuth permissions (scopes) beyond the default ones.
---

# Gmail connector (preinstalled)

Gmail is **preinstalled**: every AION installation already has it in Admin → MCP Hub. The
administrator never clicks *Install*; they only configure it with an OAuth app of their own
company, then users connect their own mailbox from the chat.

AION uses Google's public Gmail MCP server (`https://gmailmcp.googleapis.com/mcp/v1`), called
directly over HTTP so that users can approve sensitive actions from a card in the chat (see
[Approvals for remote MCP servers](./native-http-elicitation.md)).

## Activate it (administrator)

Open Admin → MCP Hub, find **Gmail (Google)** (status *Needs setup*) and click **Configure**.
The dialog contains a step-by-step guide; in short:

1. In Google Cloud, create or pick a project.
2. Enable **Gmail API** and **Gmail MCP API**.
3. In Google Auth Platform, fill in **Branding** and choose the **Audience**: *Internal* for
   Google Workspace (company accounts only), *External* for personal Gmail accounts (in
   *Testing* mode add the test users).
4. In **Data access**, add the scopes shown in the dialog (a copy button is provided).
5. In **Clients**, create a *Web application* client and add the redirect URI shown in the
   dialog (`<public API URL>/v1/integrations/oauth/callback`).
6. Paste **Client ID** and **Client secret** in the dialog and save.
7. Choose who can use it (*Not visible*, *Optional*, *Always active*).

Users then open chat → **My integrations** → **Connect** and sign in with their Google account.

Until the Client ID and Client secret are saved, Gmail stays hidden from users, so nobody sees a
*Connect* button that cannot work yet.

## Permissions (OAuth scopes)

| Scopes | Who decides | Where |
|---|---|---|
| Base: `gmail.readonly`, `gmail.compose`, `gmail.modify`, `gmail.settings.basic` | AION (the connector's tools need them) | `oauth.scopes` in `config_std/mcp_connector_catalog.yaml`; shown with a lock in the dialog |
| Extra | The administrator | **Permissions** section of the dialog, saved as `extra_scopes` in the connector's OAuth configuration |

Every scope must be added in **two places**: in Google Cloud (Data access) and in AION. Google
only grants what the consent screen allows, AION only requests what its configuration lists.
AION requests base + extra scopes together (`with_extra_scopes` in
`src/mcp_connector_catalog.py`); keeping the extras in a separate key means a catalog update
never drops them.

After changing scopes, users already connected must disconnect and reconnect their account to
grant the new permissions.

## What the administrator cannot change

The dialog hides the generic fields (command, arguments, connection type, environment variables,
credential schema): for a preinstalled connector they are fixed by the catalog, and changing them
would break it. The connector cannot be uninstalled either: the backend refuses
(`409 preinstalled_connector`) and would reinstall it at the next start.

## How it works

- `preinstalled: true` and `setup_guide` (provider, APIs to enable) on the catalog row drive both
  the backend and the dialog.
- At startup `ensure_preinstalled_connectors()` (`src/mcp_preinstalled.py`) installs missing
  preinstalled connectors through the regular catalog install. It is idempotent: an existing
  entry (any registry name with `aion_connector_id: gmail`) is never touched.
- `preinstalled_hidden_until_configured` stops the automatic enabling of remote servers
  (`src/mcp_integration_sync.py`) while the OAuth client is missing.
- admin-ui: `components/hub/PreinstalledConnectorDialog.tsx`, opened by `ConfigDialog` when the
  connector row is preinstalled.

## Troubleshooting

| Symptom | Cause |
|---|---|
| `invalid_client` at Google | Client ID or secret wrong, or the client is not a *Web application*. |
| `redirect_uri_mismatch` | The redirect URI in Google is not exactly the one shown in the dialog. |
| `access_denied` / "app not verified" | *External* audience in *Testing* mode and the user is not a test user. |
| A tool says the permission is missing | The scope is not in Google's Data access or not in AION's list; add it in both, then reconnect. |
