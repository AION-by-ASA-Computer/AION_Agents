"use client";

/**
 * State of the dialogs of the former MCP Hub, for the servers installed before plugins
 * and the connectors that ship with AION: registry, credential policy, OAuth client,
 * probe, tools, wizard, assistant. Used by the Plugins page (`components/plugins`),
 * which owns the lists and the marketplace.
 */

import { useCallback, useEffect, useMemo, useState } from "react";
import { apiFetch } from "@/lib/api/headers";
import { apiBase } from "@/lib/api";
import { useT } from "@/lib/i18n/use-t";
import { useIsSuperadmin } from "@/lib/auth/admin-access";
import type { ToastState } from "@/components/PageToast";
import { buildCredentialFields, matchConnectorRow } from "@/lib/mcpConnectorUi";
import {
  normalizeCredentialSchema,
  type CredentialMode,
  type CredentialSchemaField,
  type IntegrationPolicyRow,
} from "@/lib/mcpIntegrationPolicy";
import { connectorOAuthSetupHints } from "@/lib/mcpOAuthSetup";
import type { McpIntegrityIssue } from "@/components/McpIntegrityBanner";
import type { RemoteCatalogPreset } from "@/components/RemoteMcpInstallModal";
import type { DynamicWizardTarget } from "@/components/DynamicWizardModal";
import type { CustomMcpConfig } from "@/components/hub/CustomMcpUploadModal";
import { oauthAdminSetupPending } from "@/lib/mcpOAuthSetup";

/* eslint-disable @typescript-eslint/no-explicit-any */

/** An installed server with its policy, catalog connector and problems. */
export interface McpItemRow {
  name: string;
  config: {
    description?: string;
    type?: string;
    is_base?: boolean;
    aion_connector_id?: string;
    command?: string;
    args?: string[];
    url?: string;
    env?: Record<string, string>;
  };
  policy?: IntegrationPolicyRow;
  connector?: Record<string, unknown> | null;
  issues?: McpIntegrityIssue[];
}

export type OAuthConfig = {
  provider: string;
  authorization_server: string;
  token_url: string;
  client_id: string;
  client_secret: string;
  scopes: string[];
  client_id_source?: string;
  /** The backend never returns the secret: this says one is stored. */
  client_secret_set?: boolean;
  /**
   * Scopes the admin added on top of the catalog ones (preinstalled connectors).
   * Stored apart from `scopes` so catalog updates never drop them; the backend
   * appends them at OAuth start (`with_extra_scopes` in src/mcp_connector_catalog.py).
   */
  extra_scopes?: string[];
  /**
   * Microsoft sign-in authority (`common`, `organizations`, `consumers`, tenant id or domain).
   * Replaces `/common` in the catalog endpoints (`with_microsoft_tenant`); only the
   * Microsoft 365 preinstalled dialog sets it.
   */
  tenant?: string;
};

/** Order-insensitive fingerprint of the fields that get persisted. */
export function schemaSig(fields: CredentialSchemaField[]): string {
  return JSON.stringify(
    fields.map((f) => [f.key, f.label, f.type, f.required, f.description ?? ""]).sort((a, b) => String(a[0]).localeCompare(String(b[0]))),
  );
}

export type EditingPolicy = {
  enabled: boolean;
  mode: CredentialMode;
  warnings: string[];
  previewSchema: CredentialSchemaField[];
  credentialSchema: CredentialSchemaField[];
  /** Signature of the schema as last saved, to tell whether the form has unsaved schema edits. */
  savedSig: string;
};

const EMPTY_OAUTH: OAuthConfig = {
  provider: "generic",
  authorization_server: "",
  token_url: "",
  client_id: "",
  client_secret: "",
  scopes: [],
};

export type ServerStatus = "attention" | "oauth" | "system" | "disabled" | "active";

/** One status per server, worst first. The same rule drives the badge, the filters and the sort. */
export function serverStatus(row: McpItemRow): ServerStatus {
  if ((row.issues?.length ?? 0) > 0) return "attention";
  if (oauthAdminSetupPending(row.policy?.oauth_config, row.connector, row.config)) return "oauth";
  if (row.config.is_base) return "system";
  if (row.policy?.is_enabled_for_users === false) return "disabled";
  return "active";
}

const normKey = (v: unknown): string =>
  String(v ?? "")
    .trim()
    .toLowerCase()
    .replace(/^@/, "")
    .replace(/\/+$/, "");

const slugKey = (v: unknown): string =>
  String(v ?? "")
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, "_")
    .replace(/^_+|_+$/g, "");

/** Identifiers under which an installed registry entry can be recognised in the marketplace. */
function installedKeys(name: string, cfg: any): Set<string> {
  const keys = new Set<string>([normKey(name), slugKey(name)]);
  const add = (v: unknown) => {
    const n = normKey(v);
    if (n) keys.add(n);
  };
  add(cfg?.aion_connector_id);
  add(cfg?.zero_package);
  add(cfg?.remote_url);
  add(cfg?.url);
  for (const r of Array.isArray(cfg?.remotes) ? cfg.remotes : []) add(r?.url);
  return keys;
}

export function useHub() {
  const t = useT();
  const isSuper = useIsSuperadmin();
  const k = "admin_hub";

  const [toast, setToast] = useState<ToastState>(null);
  const [busy, setBusy] = useState(false);

  // ── installed
  const [installed, setInstalled] = useState<Record<string, any>>({});
  const [installedLoaded, setInstalledLoaded] = useState(false);
  const [integrationBySlug, setIntegrationBySlug] = useState<Record<string, IntegrationPolicyRow>>({});
  const [integrityIssues, setIntegrityIssues] = useState<McpIntegrityIssue[]>([]);
  const [connectorRows, setConnectorRows] = useState<any[]>([]);
  const [probingSlug, setProbingSlug] = useState<string | null>(null);

  const [installingId, setInstallingId] = useState<string | null>(null);

  // ── dialogs
  const [wizardOpen, setWizardOpen] = useState(false);
  const [wizardTarget, setWizardTarget] = useState<DynamicWizardTarget | null>(null);
  const [manageToolsSlug, setManageToolsSlug] = useState<string | null>(null);
  const [remoteOpen, setRemoteOpen] = useState(false);
  const [remoteSeed, setRemoteSeed] = useState<{ url?: string; displayName?: string; connectorId?: string }>({});
  const [customConfig, setCustomConfig] = useState<CustomMcpConfig | null>(null);
  const [customUploadOpen, setCustomUploadOpen] = useState(false);

  // ── config dialog
  const [editing, setEditing] = useState<any>(null);
  const [editingPolicy, setEditingPolicy] = useState<EditingPolicy | null>(null);
  const [userMayDisable, setUserMayDisable] = useState(true);
  const [oauthConfig, setOauthConfig] = useState<OAuthConfig>(EMPTY_OAUTH);
  const [adviseOpen, setAdviseOpen] = useState(false);
  const [adviseLoading, setAdviseLoading] = useState(false);
  const [adviseResult, setAdviseResult] = useState<string | null>(null);

  const errText = (e: unknown) => (e instanceof Error ? e.message : String(e));

  // ───────── loaders
  const fetchRegistry = useCallback(async () => {
    try {
      const res = await apiFetch(`${apiBase()}/admin/registry`);
      if (!res.ok) throw new Error(String(res.status));
      setInstalled(await res.json());
    } catch (e) {
      console.error(e);
    } finally {
      setInstalledLoaded(true);
    }
  }, []);

  const fetchIntegrations = useCallback(async () => {
    try {
      const res = await apiFetch(`${apiBase()}/admin/mcp-integrations`);
      if (!res.ok) return null;
      const data = await res.json();
      const map: Record<string, IntegrationPolicyRow> = {};
      for (const row of (data.integrations || []) as IntegrationPolicyRow[]) map[row.server_slug] = row;
      setIntegrationBySlug(map);
      return map;
    } catch (e) {
      console.error(e);
      return null;
    }
  }, []);

  const fetchIntegrity = useCallback(async () => {
    try {
      const res = await apiFetch(`${apiBase()}/admin/mcp/integrity`);
      if (!res.ok) return;
      const data = await res.json();
      setIntegrityIssues(Array.isArray(data.issues) ? data.issues : []);
    } catch {
      setIntegrityIssues([]);
    }
  }, []);

  const ensureConnectorCatalog = useCallback(async () => {
    if (connectorRows.length > 0) return;
    try {
      const res = await apiFetch(`${apiBase()}/admin/mcp/connector-catalog`);
      if (!res.ok) return;
      const data = await res.json();
      setConnectorRows(Array.isArray(data.connectors) ? data.connectors : []);
    } catch (e) {
      console.error(e);
    }
  }, [connectorRows.length]);

  const fetchCustomConfig = useCallback(async () => {
    try {
      const res = await apiFetch(`${apiBase()}/admin/mcp-custom/config`);
      if (res.ok) {
        setCustomConfig(await res.json());
      }
    } catch (e) {
      console.error(e);
    }
  }, []);

  const refreshAll = useCallback(() => {
    void fetchRegistry();
    void fetchIntegrations();
    void fetchIntegrity();
    void fetchCustomConfig();
  }, [fetchRegistry, fetchIntegrations, fetchIntegrity, fetchCustomConfig]);

  useEffect(() => {
    // First load; state is written only after the awaited calls.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void fetchRegistry();
    void fetchIntegrations();
    void fetchIntegrity();
    void ensureConnectorCatalog();
    void fetchCustomConfig();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // ───────── derived
  // Delegated users (the "mcp" permission, not super-admin) see only the servers
  // they may manage: registry entries carry `manageable` (Phase 6). The full
  // registry stays in `installed` so the catalogue still recognises installed servers.
  const rows: McpItemRow[] = useMemo(
    () =>
      Object.entries(installed)
        .filter(([, config]) => isSuper || config?.manageable !== false)
        .map(([name, config]) => ({
          name,
          config,
          policy: integrationBySlug[name],
          connector: matchConnectorRow(
            name,
            config.aion_connector_id || integrationBySlug[name]?.aion_connector_id || undefined,
            connectorRows as Record<string, unknown>[],
          ),
          issues: integrityIssues.filter((i) => i.server_slug === name || i.from_slug === name),
        })),
    [installed, integrationBySlug, connectorRows, integrityIssues, isSuper],
  );

  const featured = useMemo(
    () =>
      (connectorRows as RemoteCatalogPreset[]).filter(
        (c) =>
          (c.featured_remote && c.install_type === "remote" && Boolean(c.remote_url)) ||
          (c.install_type === "stdio" && c.featured_catalog),
      ),
    [connectorRows],
  );

  const installedIndex = useMemo(
    () => Object.entries(installed).map(([name, cfg]) => ({ name, keys: installedKeys(name, cfg), isBase: Boolean(cfg?.is_base) })),
    [installed],
  );

  /** Slug of the installed server matching a marketplace/catalog entry, or null. */
  const findInstalled = useCallback(
    (candidates: unknown[]): { slug: string; isBase: boolean } | null => {
      const wanted = new Set<string>();
      for (const c of candidates) {
        const n = normKey(c);
        const s = slugKey(c);
        if (n) wanted.add(n);
        if (s) wanted.add(s);
      }
      if (wanted.size === 0) return null;
      const hit = installedIndex.find((row) => [...wanted].some((w) => row.keys.has(w)));
      return hit ? { slug: hit.name, isBase: hit.isBase } : null;
    },
    [installedIndex],
  );

  const findInstalledCatalog = useCallback(
    (c: any) => (installedLoaded ? findInstalled([c.id, ...(Array.isArray(c.mcp_name_hints) ? c.mcp_name_hints.slice(0, 1) : [])]) : null),
    [findInstalled, installedLoaded],
  );

  const formContext = useMemo(() => {
    if (!editing) return { matched: null as Record<string, unknown> | null, fields: [] as ReturnType<typeof buildCredentialFields>, knownKeys: new Set<string>() };
    const matched = matchConnectorRow(
      editing.name,
      editing.values?.aion_connector_id as string | undefined,
      connectorRows as Record<string, unknown>[],
    );
    const fields = buildCredentialFields(matched);
    return { matched, fields, knownKeys: new Set(fields.map((f) => f.key)) };
  }, [editing, connectorRows]);

  // ───────── config dialog
  const loadPolicyPreview = useCallback(
    async (slug: string, mode?: CredentialMode) => {
      try {
        const q = mode ? `?credential_mode=${encodeURIComponent(mode)}` : "";
        const res = await apiFetch(`${apiBase()}/admin/mcp-integrations/${encodeURIComponent(slug)}/preview${q}`);
        if (!res.ok) return;
        const data = await res.json();
        const preview = normalizeCredentialSchema(data.credential_schema);
        setEditingPolicy((prev) => ({
          enabled: prev?.enabled ?? integrationBySlug[slug]?.is_enabled_for_users ?? false,
          mode: (data.credential_mode as CredentialMode) || mode || prev?.mode || "none",
          warnings: data.warnings || [],
          previewSchema: preview,
          credentialSchema: prev?.credentialSchema && prev.credentialSchema.length > 0 ? prev.credentialSchema : preview,
          savedSig: prev?.savedSig ?? schemaSig([]),
        }));
        if (data.discovery?.remote_auth_type === "oauth2") {
          setOauthConfig((prev) =>
            prev.authorization_server && prev.client_id
              ? prev
              : {
                provider: prev.provider || data.discovery.remote_oauth_provider || "generic",
                authorization_server: prev.authorization_server || data.discovery.remote_oauth_server || "",
                token_url: prev.token_url || data.discovery.remote_oauth_token_url || "",
                client_id: prev.client_id || "",
                client_secret: prev.client_secret || "",
                scopes: prev.scopes?.length ? prev.scopes : [],
                client_id_source: prev.client_id_source,
                client_secret_set: prev.client_secret_set,
              },
          );
        }
      } catch (e) {
        console.error(e);
      }
    },
    [integrationBySlug],
  );

  const openConfig = useCallback(
    async (name: string, config: Record<string, unknown>) => {
      void ensureConnectorCatalog();
      const map = await fetchIntegrations();
      const policy = (map ?? integrationBySlug)[name];
      const args = Array.isArray(config.args) ? config.args : [];
      const env =
        config.env && typeof config.env === "object" && !Array.isArray(config.env) ? { ...(config.env as object) } : {};
      setUserMayDisable(policy?.user_may_disable !== false);
      setEditing({
        name,
        values: { ...config, rawArgsText: args.join("\n"), rawAllEnvText: JSON.stringify(env, null, 2), env },
      });
      const schema = normalizeCredentialSchema(policy?.credential_schema);
      setEditingPolicy({
        enabled: policy?.is_enabled_for_users ?? false,
        mode: policy?.credential_mode ?? "none",
        warnings: [],
        previewSchema: schema,
        credentialSchema: schema,
        savedSig: schemaSig(schema),
      });
      const oauth = policy?.oauth_config || {};
      setOauthConfig({
        provider: oauth.provider || "generic",
        authorization_server: oauth.authorization_server || "",
        token_url: oauth.token_url || "",
        client_id: oauth.client_id || "",
        client_secret: oauth.client_secret || "",
        scopes: oauth.scopes || [],
        client_id_source: oauth.client_id_source || "",
        client_secret_set: Boolean(oauth.client_secret_set),
        extra_scopes: Array.isArray(oauth.extra_scopes) ? oauth.extra_scopes.map(String) : [],
        tenant: typeof oauth.tenant === "string" ? oauth.tenant : "",
      });
      void loadPolicyPreview(name, policy?.credential_mode);
    },
    [ensureConnectorCatalog, fetchIntegrations, integrationBySlug, loadPolicyPreview],
  );

  const closeConfig = useCallback(() => {
    setEditing(null);
    setEditingPolicy(null);
    setAdviseOpen(false);
    setAdviseResult(null);
  }, []);

  const savePolicy = async (slug: string) => {
    if (!editingPolicy) return;
    const existing = integrationBySlug[slug];
    const body: Record<string, unknown> = {
      is_enabled_for_users: editingPolicy.enabled,
      credential_mode: editingPolicy.mode,
      requires_user_credentials: editingPolicy.mode === "per_user",
      user_may_disable: userMayDisable,
    };
    if (editingPolicy.mode === "per_user") {
      body.credential_schema = editingPolicy.credentialSchema;
      body.schema_override = editingPolicy.credentialSchema.length > 0;
      if (body.schema_override) body.apply_suggested_env = true;
    }
    if (oauthConfig.authorization_server || oauthConfig.client_id) {
      const matched = matchConnectorRow(
        slug,
        editing?.values?.aion_connector_id as string | undefined,
        connectorRows as Record<string, unknown>[],
      );
      const hints = connectorOAuthSetupHints(matched);
      const catalogOauth = (matched?.oauth || {}) as Record<string, string>;
      body.oauth_config = {
        provider: oauthConfig.provider || "generic",
        authorization_server: oauthConfig.authorization_server || catalogOauth.authorization_server || "",
        token_url: oauthConfig.token_url || catalogOauth.token_url || "",
        client_id: oauthConfig.client_id,
        client_secret: oauthConfig.client_secret,
        scopes: oauthConfig.scopes?.length ? oauthConfig.scopes : hints.scopes,
        // Always sent (also empty) so removing the last extra scope is saved.
        ...(oauthConfig.extra_scopes ? { extra_scopes: oauthConfig.extra_scopes } : {}),
        // Sent also when empty, so switching away from a tenant clears it.
        ...(oauthConfig.tenant !== undefined ? { tenant: oauthConfig.tenant } : {}),
      };
    } else {
      body.oauth_config = {};
    }
    const json = { "Content-Type": "application/json" };
    const res = existing
      ? await apiFetch(`${apiBase()}/admin/mcp-integrations/${encodeURIComponent(slug)}`, {
        method: "PATCH",
        headers: json,
        body: JSON.stringify(body),
      })
      : await apiFetch(`${apiBase()}/admin/mcp-integrations`, {
        method: "POST",
        headers: json,
        body: JSON.stringify({
          server_slug: slug,
          display_name: slug.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase()),
          ...body,
        }),
      });
    if (!res.ok) throw new Error(await res.text());
  };

  /**
   * Stores the organisation's OAuth client of a plugin server. Its other settings
   * belong to the plugin (`PUT /admin/plugins/{id}/config`). True when saved.
   */
  const saveOauthClient = async (slug: string, oauth_config: Partial<OAuthConfig>): Promise<boolean> => {
    setBusy(true);
    try {
      const res = await apiFetch(`${apiBase()}/admin/mcp-integrations/${encodeURIComponent(slug)}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ oauth_config }),
      });
      if (!res.ok) throw new Error(String(res.status));
      await fetchIntegrations();
      setToast({ message: t(`${k}.toast.saved`, { name: slug }), variant: "success" });
      return true;
    } catch (e) {
      setToast({ message: t(`${k}.toast.save_failed`, { error: errText(e) }), variant: "error" });
      return false;
    } finally {
      setBusy(false);
    }
  };

  const saveConfig = async () => {
    if (!editing) return;
    setBusy(true);
    try {
      const v = editing.values;
      const rawArgs = typeof v.rawArgsText === "string" ? v.rawArgsText : Array.isArray(v.args) ? v.args.join("\n") : "";
      const payload: Record<string, unknown> = {
        command: typeof v.command === "string" ? v.command : "python",
        args: rawArgs
          .split("\n")
          .map((l: string) => l.trim())
          .filter(Boolean),
        env: v.env && typeof v.env === "object" && !Array.isArray(v.env) ? { ...v.env } : {},
        description: typeof v.description === "string" ? v.description : "",
      };
      if (typeof v.type === "string") payload.type = v.type;
      if (typeof v.url === "string") payload.url = v.url;
      if (typeof v.remote_url === "string") payload.remote_url = v.remote_url;
      if (v.security && typeof v.security === "object" && !Array.isArray(v.security)) payload.security = { ...v.security };
      if (typeof v.aion_connector_id === "string" && v.aion_connector_id.trim()) {
        payload.aion_connector_id = v.aion_connector_id.trim();
      }
      // savePolicy runs after the PUT: send the new mode so the backend does not
      // strip the auth header using the mode still stored in the DB.
      if (editingPolicy) payload.credential_mode = editingPolicy.mode;
      const res = await apiFetch(`${apiBase()}/admin/mcp/${editing.name}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!res.ok) throw new Error(String(res.status));
      if (editingPolicy) await savePolicy(editing.name);
      refreshAll();
      const name = editing.name;
      closeConfig();
      setToast({ message: t(`${k}.toast.saved`, { name }), variant: "success" });
    } catch (e) {
      setToast({ message: t(`${k}.toast.save_failed`, { error: errText(e) }), variant: "error" });
    } finally {
      setBusy(false);
    }
  };

  /**
   * Current value of a shared secret stored encrypted behind a `${KEY}` placeholder,
   * used by Configura to pre-fill the field when the admin clicks "Edit".
   * Returns null when the backend has no value (or refuses the key).
   */
  const loadSharedSecret = async (slug: string, key: string): Promise<string | null> => {
    try {
      const res = await apiFetch(
        `${apiBase()}/admin/mcp/${encodeURIComponent(slug)}/secret/${encodeURIComponent(key)}`,
      );
      if (!res.ok) return null;
      const data = await res.json();
      return typeof data.value === "string" ? data.value : null;
    } catch {
      return null;
    }
  };

  const applySuggestedEnv = async () => {
    if (!editing || !editingPolicy) return;
    if (editingPolicy.mode !== "per_user" && editingPolicy.mode !== "org_shared") return;
    setBusy(true);
    try {
      const res = await apiFetch(
        `${apiBase()}/admin/mcp-integrations/${encodeURIComponent(editing.name)}/apply-suggested-env?credential_mode=${editingPolicy.mode}`,
        { method: "POST" },
      );
      if (!res.ok) throw new Error(await res.text());
      const data = await res.json();
      const env = data.env || editing.values.env || {};
      setEditing({ ...editing, values: { ...editing.values, env, rawAllEnvText: JSON.stringify(env, null, 2) } });
      setToast({ message: t(`${k}.toast.env_applied`), variant: "success" });
      void loadPolicyPreview(editing.name, editingPolicy.mode);
      void fetchRegistry();
    } catch (e) {
      setToast({ message: t(`${k}.toast.env_failed`, { error: errText(e) }), variant: "error" });
    } finally {
      setBusy(false);
    }
  };

  const runAdvise = async (slug: string) => {
    setAdviseLoading(true);
    setAdviseOpen(true);
    setAdviseResult(null);
    try {
      const res = await apiFetch(`${apiBase()}/admin/mcp-integrations/advise`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ server_slug: slug }),
      });
      if (!res.ok) throw new Error(await res.text());
      const data = await res.json();
      setAdviseResult(data.steps_markdown || "");
    } catch (e) {
      setAdviseResult(errText(e));
    } finally {
      setAdviseLoading(false);
    }
  };

  // ───────── server actions
  const probe = async (name: string) => {
    setProbingSlug(name);
    setToast({ message: t(`${k}.toast.probing`, { name }), variant: "loading" });
    try {
      const res = await apiFetch(`${apiBase()}/admin/mcp/${encodeURIComponent(name)}/probe`, { method: "POST" });
      const data = await res.json();
      if (!res.ok || !data.ok) {
        const known = ["timeout", "executable_missing", "auth_failed", "process_crashed", "empty_tools"];
        const prefix = t(`${k}.probe.${known.includes(data.error_type) ? data.error_type : "failed"}`);
        const msg = data.error || `HTTP ${res.status}`;
        setToast({ message: `${prefix}: ${msg}${data.hint ? ` — ${data.hint}` : ""}`, variant: "error" });
        return;
      }
      if (data.note) {
        setToast({ message: t(`${k}.toast.probe_note`, { note: data.note }), variant: "success" });
        return;
      }
      const names = (data.tools || []).map((x: { name?: string }) => x.name).filter(Boolean);
      const count = data.tool_count ?? names.length;
      setToast({
        message: t(`${k}.toast.probe_ok`, { count, tools: names.slice(0, 8).join(", ") }),
        variant: "success",
      });
    } catch (e) {
      setToast({ message: t(`${k}.toast.probe_error`, { error: errText(e) }), variant: "error" });
    } finally {
      setProbingSlug(null);
    }
  };

  const openWizardFor = (name: string) => {
    const cfg = installed[name];
    // Custom servers (uploaded package, launched with python) have no package to
    // install: the zero-install wizard would re-register them as `npx -y <slug>` and
    // drop the `aion_custom` entry. Route them to the configuration dialog instead.
    if (cfg?.aion_custom) {
      void openConfig(name, cfg as Record<string, unknown>);
      return;
    }
    const runner = cfg?.command === "uvx" ? "uvx" : "npx";
    const pkg = cfg?.zero_package || (cfg?.args?.length ? cfg.args[cfg.args.length - 1] : name);
    const required_envs = Object.entries(cfg?.env || {}).map(([key, v]) => {
      const s = String(v || "");
      const secret = s.startsWith("${") && s.endsWith("}");
      return { key, is_secret: secret, default: secret ? "" : s };
    });
    setWizardTarget({
      id: name,
      qualified_name: name,
      display_name: name,
      description: cfg?.description || "",
      runner,
      package_url: pkg,
      required_envs,
    });
    setWizardOpen(true);
  };

  const openAdvisorFor = (name: string) => {
    const cfg = installed[name];
    if (!cfg) return;
    void runAdvise(name);
  };

  // ───────── catalog actions
  const openRemote = useCallback((seed?: { url?: string; displayName?: string; connectorId?: string }) => {
    setRemoteSeed(seed || {});
    setRemoteOpen(true);
  }, []);

  /** Installs a curated connector; true when it is in, false on failure or when a dialog asks for its address. */
  const installFromCatalog = async (connectorId: string, row?: Record<string, unknown>): Promise<boolean> => {
    if (row?.remote_url_template) {
      openRemote({ url: String(row.remote_url || ""), displayName: String(row.title || connectorId), connectorId });
      return false;
    }
    setInstallingId(`catalog:${connectorId}`);
    try {
      const res = await apiFetch(
        `${apiBase()}/admin/mcp/install-from-catalog?connector_id=${encodeURIComponent(connectorId)}`,
        { method: "POST" },
      );
      if (!res.ok) {
        let detail = `HTTP ${res.status}`;
        try {
          const body = await res.json();
          if (body?.detail != null) detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
        } catch {
          /* keep the status */
        }
        throw new Error(detail);
      }
      const data = await res.json();
      setToast({
        message: t(`${k}.toast.catalog_installed`, { id: connectorId, slug: data.server_slug || data.name }),
        variant: "success",
      });
      void fetchRegistry();
      return true;
    } catch (e) {
      setToast({ message: t(`${k}.toast.catalog_failed`, { error: errText(e) }), variant: "error" });
      return false;
    } finally {
      setInstallingId(null);
    }
  };

  return {
    t,
    k,
    toast,
    setToast,
    busy,
    // installed
    installedLoaded,
    rows,
    probingSlug,
    probe,
    refreshAll,
    // catalog
    featured,
    installingId,
    findInstalledCatalog,
    installFromCatalog,
    // dialogs
    wizardOpen,
    wizardTarget,
    closeWizard: () => {
      setWizardOpen(false);
      setWizardTarget(null);
    },
    openWizardFor,
    manageToolsSlug,
    setManageToolsSlug,
    remoteOpen,
    setRemoteOpen,
    remoteSeed,
    installRemoteStart: () => setInstallingId("remote:manual"),
    installRemoteEnd: () => setInstallingId(null),
    // custom MCP
    customConfig,
    customUploadOpen,
    setCustomUploadOpen,
    // config
    editing,
    setEditing,
    editingPolicy,
    setEditingPolicy,
    userMayDisable,
    setUserMayDisable,
    oauthConfig,
    setOauthConfig,
    formContext,
    connectorRows,
    integrationBySlug,
    openConfig,
    saveOauthClient,
    closeConfig,
    saveConfig,
    loadSharedSecret,
    applySuggestedEnv,
    loadPolicyPreview,
    adviseOpen,
    setAdviseOpen,
    adviseLoading,
    adviseResult,
    openAdvisorFor,
  };
}

export type Hub = ReturnType<typeof useHub>;
