/**
 * Client of the plugin endpoints (`src/api/admin_plugins.py`), with their types.
 *
 * Role: the only place of the Plugins page that talks to `/admin/plugins*` and
 * `/admin/plugin-market*`. Failures become a `PluginError` with the backend's
 * stable code, translated by `errorText`.
 */
import { apiBase } from "@/lib/api";
import { apiFetch } from "@/lib/api/headers";

/** Translation function, as returned by `useT`. */
export type Translate = (key: string, vars?: Record<string, string | number>) => string;

/** Which flow configures a server (`_server_kind` in the backend). */
export type ServerKind = "plugin" | "custom" | "preinstalled" | "system" | "connector" | "manual";

/** A plugin of the installation, as listed. */
export interface PluginItem {
  id: string;
  /** `installed`: from a catalog or a repository; `builtin`: shipped; `skill`: the organisation's own skills, also with servers; `server`: predates plugins. */
  kind: "installed" | "builtin" | "server" | "skill";
  name: string;
  description: string;
  i18n: { name?: Record<string, string>; description?: Record<string, string> };
  /** Runtime ids of its parts, as agents store them. */
  skills: string[];
  mcp_servers: string[];
  /** Tools that run inside AION (memory, web search). */
  native_tool_groups: string[];
  /** Servers every agent has anyway: shown, never assigned. */
  always_on: string[];
  server_kinds: ServerKind[];
  origin: { kind: string; marketplace?: string; name?: string; repo?: string; commit?: string; path?: string } | null;
  version: string | null;
  author: string | null;
  homepage: string | null;
  service_by: string | null;
  docs: string | null;
  /** Its files cannot be read: nothing of it is used. */
  damaged: boolean;
  /** Settings only the admin can give and has not. */
  missing_settings: string[];
  removable: boolean;
  /** Skills and servers can be added to it: not those shipped with AION. */
  extensible: boolean;
  /** Its name and description belong to the organisation. */
  own: boolean;
  /** Parts, among those above, that live in another plugin. */
  linked: { skills: string[]; mcp_servers: string[] };
  /** Parts that cannot be taken out of it. */
  fixed: { skills: string[]; mcp_servers: string[] };
  /** The caller may change every part of it. */
  manageable: boolean;
}

export interface PluginField {
  key: string;
  title: string;
  description: string;
  type: string;
  sensitive: boolean;
  required: boolean;
  default: string | null;
}

export interface SkillItem {
  slug: string;
  title: string;
  description: string;
  editable: boolean;
  /** It lives in another plugin. */
  linked: boolean;
}

export interface ServerItem {
  /** Null for a server AION cannot run (see `unsupported`). */
  slug: string | null;
  name: string;
  kind: ServerKind;
  transport: string;
  /** Command line or address; null for older servers, whose command may hold secrets. */
  target: string | null;
  unsupported: string | null;
  /** Its tools are given to every agent. */
  always_on?: boolean;
  /** It lives in another plugin. */
  linked?: boolean;
}

/** A plugin with its content; the settings only for `installed` ones. */
export interface PluginDetail extends PluginItem {
  skill_items: SkillItem[];
  native_items: { id: string; description: string }[];
  servers: ServerItem[];
  fields?: PluginField[];
  values?: Record<string, string>;
  mode?: "per_user" | "org_shared";
  /** Server name -> `oauth2` | `none`. */
  auth?: Record<string, string>;
  /** Secret settings with an organisation value. */
  secrets_set?: string[];
  unsupported_components?: string[];
  /** Plugins installed from inside this one, with their settings. */
  contents?: PluginDetail[];
}

/** What an admin chooses to put in a plugin, by runtime id. */
export interface PluginContent {
  /** Name and description count only for a plugin of the organisation. */
  name?: string;
  description?: string;
  skills: string[];
  mcp_servers: string[];
}

export interface MarketPlugin {
  name: string;
  display_name: string | null;
  description: string;
  description_i18n: Record<string, string>;
  category: string | null;
  author: string | null;
  homepage: string | null;
  version: string | null;
  tags: string[];
  source: { kind: "github"; repo: string; commit: string | null; path: string } | { kind: "unsupported"; reason: string };
}

/** A followed marketplace with its cached catalog. */
export interface MarketView {
  id: string;
  repo: string;
  builtin: boolean;
  catalog: { name?: string; fetched_at: number; plugins: MarketPlugin[] } | null;
  /** Code of the last failed refresh. */
  error: string | null;
}

/** A plugin downloaded but not installed yet. */
export interface Preview {
  staging_id: string;
  id: string;
  update: boolean;
  /** Plugin it will be added to; null for a plugin of its own. */
  parent: string | null;
  warnings: { code: string; items?: string[] }[];
  name: string;
  display_name: string | null;
  version: string | null;
  description: string;
  skills: { name: string; title: string; description: string }[];
  /** `env` and `headers`: `NAME=value` lines written by the plugin. */
  servers: { name: string; transport: string; target: string; env: string[]; headers: string[]; unsupported: string | null }[];
  fields: PluginField[];
  unsupported_components: string[];
}

/** A global agent, as far as this page needs it. */
export interface Agent {
  slug: string;
  name: string;
  skills: string[];
  mcp_servers: string[];
  native_tool_groups: string[];
  /** The caller may edit it. */
  manageable: boolean;
}

/** A refused operation: `code` is stable, `detail` the backend's English text. */
export class PluginError extends Error {
  constructor(
    readonly code: string,
    readonly detail = "",
    readonly agents: string[] = [],
    readonly plugins: string[] = [],
  ) {
    super(detail || code);
  }
}

async function call<T>(path: string, method = "GET", body?: unknown): Promise<T> {
  const form = body instanceof FormData;
  const res = await apiFetch(`${apiBase()}/admin/${path}`, {
    method,
    headers: body && !form ? { "Content-Type": "application/json" } : undefined,
    body: form ? body : body ? JSON.stringify(body) : undefined,
  });
  if (res.ok) return res.json();
  const detail = (await res.json().catch(() => null))?.detail;
  if (detail && typeof detail === "object" && detail.code) throw new PluginError(detail.code, detail.message, detail.agents, detail.plugins);
  throw new PluginError("http", typeof detail === "string" ? detail : `HTTP ${res.status}`);
}

const enc = encodeURIComponent;

export const pluginsApi = {
  list: () => call<{ items: PluginItem[]; can_install: boolean }>("plugins"),
  get: (id: string) => call<PluginDetail>(`plugins/${enc(id)}`),
  skill: (id: string, slug: string) => call<{ text: string }>(`plugins/${enc(id)}/skills/${enc(slug)}`),
  configure: (id: string, body: { mode?: string; values: Record<string, string | null> }) =>
    call<PluginDetail>(`plugins/${enc(id)}/config`, "PUT", body),
  setAgent: (id: string, agent: string, enabled: boolean, part?: string) =>
    call<Pick<Agent, "slug" | "skills" | "mcp_servers" | "native_tool_groups">>(`plugins/${enc(id)}/agents/${enc(agent)}`, "PUT", { enabled, part }),
  icons: (names: string[], market?: string) => call<Record<string, string>>("plugins/icons", "POST", { market, names }),
  agents: () => call<Agent[]>("profiles"),
  /** Removes a plugin and what lives in it; linked parts stay where they are. */
  remove: (id: string) => call<unknown>(`plugins/${enc(id)}`, "DELETE"),
  /** For who only manages skills: a plugin made of skills goes away with the last one. */
  removeSkills: async (skills: string[]) => {
    for (const s of skills) await call(`skills/${enc(s)}`, "DELETE");
  },
  create: (body: PluginContent) => call<PluginDetail>("plugins", "POST", body),
  setContent: (id: string, body: PluginContent) => call<PluginDetail>(`plugins/${enc(id)}/content`, "PUT", body),

  markets: () => call<MarketView[]>("plugin-market"),
  refreshMarkets: () => call<MarketView[]>("plugin-market/refresh", "POST"),
  addMarket: (repo: string) => call<MarketView>("plugin-market", "POST", { repo }),
  removeMarket: (id: string) => call<unknown>(`plugin-market/${enc(id)}`, "DELETE"),

  stage: (body: { market?: string; name?: string; link?: string; mcp?: string; plugin?: string }) => call<Preview>("plugin-market/stage", "POST", body),
  /** `plugin`: the plugin it will be added to. */
  stageFile: (file: File, plugin?: string) => {
    const form = new FormData();
    form.append("file", file);
    if (plugin) form.append("plugin", plugin);
    return call<Preview>("plugin-market/stage/upload", "POST", form);
  },
  stagedSkill: (sid: string, skill: string) => call<{ text: string }>(`plugin-market/stage/${enc(sid)}/skills/${enc(skill)}`),
  /** Best effort: the backend also drops abandoned previews by itself. */
  discard: (sid: string) => void call(`plugin-market/stage/${enc(sid)}`, "DELETE").catch(() => undefined),
  /** `acceptLocal`: the admin accepted that local servers run on the AION server. */
  install: (sid: string, acceptLocal: boolean) => call<PluginDetail>(`plugin-market/stage/${enc(sid)}/install`, "POST", { accept_local_code: acceptLocal }),
};

/** Codes with a message of their own (`admin_plugins.errors.*`). */
const KNOWN = new Set([
  "download_failed",
  "download_rate_limited",
  "download_too_large",
  "marketplace_builtin",
  "marketplace_exists",
  "marketplace_invalid",
  "marketplace_not_found",
  "plugin_builtin",
  "plugin_empty",
  "plugin_in_use",
  "plugin_import_stale",
  "plugin_invalid",
  "plugin_linked",
  "plugin_local_code_acceptance_required",
  "plugin_not_found",
  "plugin_server_conflict",
  "plugin_target_superadmin",
  "plugin_too_large",
  "plugin_unsafe_mcp",
  "plugin_unsafe_path",
  "skill_exists",
  "skill_not_found",
  "source_invalid",
  "source_unsupported",
]);

/** Text of a failure: translated for known codes, the backend's words otherwise. */
export function errorText(err: unknown, t: Translate): string {
  if (err instanceof PluginError && KNOWN.has(err.code)) {
    return t(`admin_plugins.errors.${err.code}`, { error: err.detail, agents: err.agents.join(", "), plugins: err.plugins.join(", ") });
  }
  return err instanceof Error ? err.message : String(err);
}

/** Reason a server cannot run here, from its `unsupported` code. */
export function unsupportedText(code: string, t: Translate): string {
  const kind = code.startsWith("unsupported_transport") ? "transport" : code.startsWith("reserved_env") ? "reserved_env" : code === "loopback" ? "loopback" : "other";
  return t(`admin_plugins.unsupported_server.${kind}`);
}

/** Reason a catalog entry cannot be installed. */
export function unavailableText(p: MarketPlugin, t: Translate): string {
  const reason = p.source.kind === "unsupported" ? p.source.reason : "invalid";
  const known = ["command", "npm", "pip", "host", "name", "desktop"];
  return t(`admin_plugins.unsupported_source.${known.includes(reason) ? reason : "invalid"}`);
}
