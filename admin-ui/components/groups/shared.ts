/**
 * Shared types and helpers for the user-groups admin UI (Access → Users →
 * Groups, the "Access" dialog of the Users page and the group pickers of the
 * Users / Service accounts pages).
 *
 * Permission model (backend `src/api/admin_groups.py`, `src/access/`): rules
 * exist on two levels. For every single resource (profile, plugin, native
 * tool group, admin-panel permission, chat-ui feature) a group, and
 * also a single user, either allows it, denies it or says nothing.
 * - A **personal rule** of the user, when present, always decides.
 * - Otherwise the user may use the resource when at least one of their groups
 *   allows it and none denies it (deny wins between groups).
 * By default a user can do nothing. Groups are optional; at most one group is
 * the **default group** (`is_default`) that new accounts join. Super-admins
 * (role `admin`) and service accounts have no groups and no personal rules.
 *
 * Plugins hold skills and MCP servers together. Rules written on the single
 * parts before plugins existed stay valid and are read here as the state of the
 * plugin (`ruleView`); deciding on the plugin replaces them (`withRule`).
 */
import { getLocale } from "@/lib/i18n/i18n-store";

/** i18n namespace of the Groups page and dialogs. */
export const k = "admin_groups";

export type T = (key: string, vars?: Record<string, string | number>) => string;

/** Group as listed by `GET /admin/groups`. */
export interface Group {
  id: string;
  slug: string;
  name: string;
  description?: string | null;
  member_count: number;
  /** New accounts join this group automatically (at most one per tenant). */
  is_default?: boolean;
  /** Members holding the "groups" permission may edit this group (off by default). */
  members_can_edit?: boolean;
}

/** One item a group allows and another group of the same users denies (`GET /admin/access/conflicts`). */
export interface RuleConflict {
  resource_type: ResourceType;
  resource_id: string;
  allowed_by: string[];
  denied_by: string[];
  users: { id: string; identifier: string; display_name?: string | null }[];
}

/** A personal rule that reverses the outcome of the user's groups (`GET /admin/access/overrides`). */
export interface PersonalOverride {
  user: { id: string; identifier: string; display_name?: string | null };
  resource_type: ResourceType;
  resource_id: string;
  personal: "allow" | "deny";
  groups_state: "allowed" | "denied";
  allowed_by: string[];
  denied_by: string[];
}

/** Member row of `GET /admin/groups/{id}`. */
export interface GroupMember {
  id: string;
  identifier: string;
  display_name?: string | null;
  account_type?: string;
}

/** Stored rule of one resource type: ids the group allows and ids it denies. */
export interface StoredRule {
  allow: string[];
  deny: string[];
}

/** `GET /admin/groups/{id}`: group, members and rules (types with nothing are absent). */
export interface GroupDetail extends Group {
  members: GroupMember[];
  rules: Record<string, StoredRule>;
}

/** Resource types a group can have rules for (`EDITABLE_RESOURCE_TYPES` in `src/access/store.py`). */
export const RESOURCE_TYPES = ["profile", "dataset", "plugin", "skill", "mcp_server", "native_tool_group", "admin_section", "chat_feature"] as const;
export type ResourceType = (typeof RESOURCE_TYPES)[number];

/**
 * Tabs shared by the rule editor and the effective-access view
 * (Agenti · Plugin · Autorizzazioni). The "Plugin" tab also hosts the native
 * tools that no plugin holds (`optionsFor`), usually none.
 * Rules on the parts of a plugin have no tab: see `ruleView`. The "Autorizzazioni" tab (`authz`) shows the
 * admin-panel permissions (`admin_section`) and the chat-ui features
 * (`chat_feature`) as one table with two columns (`AuthzTable`). The label of
 * a tab comes from its first type (`types.<rt>.tab`).
 */
export const TABS: { id: string; types: ResourceType[] }[] = [
  { id: "profile", types: ["profile"] },
  { id: "dataset", types: ["dataset"] },
  { id: "plugin", types: ["plugin", "native_tool_group"] },
  { id: "authz", types: ["admin_section", "chat_feature"] },
];

/** One row of the "Autorizzazioni" table: a resource with its admin permission and/or chat feature. */
export interface AuthzRow {
  /** i18n id (`authz.<id>.name|admin|chat`). */
  id: string;
  /** `admin_section` id, absent = no admin permission for this resource ("—"). */
  admin?: string;
  /** `chat_feature` id, absent = no chat permission for this resource ("—"). */
  chat?: string;
  /** Older permission, replaced by another row: shown only where a rule on it exists. */
  legacy?: boolean;
}

/**
 * Rows of the "Autorizzazioni" table, grouped in sections (Agenti, Canali,
 * Utenti, Piattaforma). Order and ids mirror `AREAS` in
 * `src/access/admin_areas.py` and `CHAT_FEATURES` in `src/access/policy.py`;
 * catalogue ids missing here end up in an extra section (`AuthzTable`).
 */
export const AUTHZ_SECTIONS: { id: string; rows: AuthzRow[] }[] = [
  {
    id: "agents",
    rows: [
      { id: "profiles", admin: "profiles", chat: "private_profiles" },
      { id: "datasets", admin: "datasets" },
      { id: "skills", admin: "skills" },
      { id: "mcp", admin: "mcp" },
      { id: "plugins", admin: "plugins" },
      { id: "skills", admin: "skills", legacy: true },
      { id: "mcp", admin: "mcp", legacy: true },
      { id: "projects", admin: "projects", chat: "projects" },
      { id: "schedules", admin: "schedules", chat: "schedules" },
    ],
  },
  {
    id: "channels",
    rows: [
      { id: "whatsapp", admin: "whatsapp", chat: "whatsapp" },
      { id: "telegram", admin: "telegram", chat: "telegram" },
    ],
  },
  {
    id: "users",
    rows: [
      { id: "accounts", admin: "accounts" },
      { id: "groups", admin: "groups" },
      { id: "signin", admin: "signin" },
      { id: "service_accounts", admin: "service_accounts" },
      { id: "api_keys", chat: "api_keys" },
    ],
  },
  {
    id: "platform",
    rows: [
      { id: "settings", admin: "settings" },
      { id: "observability", admin: "observability" },
    ],
  },
];

/** Row of the table that holds an `admin_section` / `chat_feature` id, if mapped. */
function authzRowOf(rt: "admin_section" | "chat_feature", id: string): AuthzRow | undefined {
  const key = rt === "admin_section" ? "admin" : "chat";
  for (const s of AUTHZ_SECTIONS) for (const r of s.rows) if (r[key] === id) return r;
  return undefined;
}

/** One id that can go in a rule (`GET /admin/access/catalog`). */
export interface ResourceOption {
  id: string;
  name: string;
  description?: string;
  /** Plugins only: what they hold. */
  skills?: string[];
  mcp_servers?: string[];
  native_tool_groups?: string[];
  /** Plugins only: translations of the shipped ones. */
  i18n?: { name?: Record<string, string>; description?: Record<string, string> };
}

/** Existing ids per resource type, as returned by `GET /admin/access/catalog`. */
export type Catalog = Record<ResourceType, ResourceOption[]>;

/** Empty catalogue, used until `GET /admin/access/catalog` answers. */
export const EMPTY_CATALOG: Catalog = { profile: [], dataset: [], plugin: [], skill: [], mcp_server: [], native_tool_group: [], admin_section: [], chat_feature: [] };

/**
 * Options of one type as shown to the admin. Admin permissions and chat
 * features get their translated name and description from the row of the
 * "Autorizzazioni" table (`authz.<row>.name` + `.admin` / `.chat`; the backend
 * sends only ids); plugins get their name in the interface language; unmapped
 * ids and other types keep the catalogue's.
 */
export function optionsFor(catalog: Catalog, rt: ResourceType, t: T): ResourceOption[] {
  if (rt === "admin_section" || rt === "chat_feature") {
    return catalog[rt].map((o) => {
      const row = authzRowOf(rt, o.id);
      if (!row) return o;
      return { ...o, name: t(`${k}.authz.${row.id}.name`), description: t(`${k}.authz.${row.id}.${rt === "admin_section" ? "admin" : "chat"}`) };
    });
  }
  if (rt === "plugin") {
    const text = (texts: Record<string, string> | undefined, fallback?: string) => texts?.[getLocale()] ?? texts?.en ?? fallback;
    return catalog.plugin.map((o) => ({ ...o, name: text(o.i18n?.name, o.name) ?? o.id, description: text(o.i18n?.description, o.description) }));
  }
  if (rt === "native_tool_group") {
    const inPlugins = new Set(catalog.plugin.flatMap((o) => o.native_tool_groups ?? []));
    return catalog.native_tool_group.filter((o) => !inPlugins.has(o.id));
  }
  return catalog[rt];
}

/** State of one resource in a group: allowed, denied or not mentioned. */
export type RuleState = "allow" | "deny" | "none";

/** Editable rules of a group: per type, `{id: "allow" | "deny"}` (absent id = "none"). */
export type GroupRules = Record<ResourceType, Record<string, Exclude<RuleState, "none">>>;

/** Skills, MCP servers and native tool groups of a plugin as rule entries. */
const partsOf = (o: ResourceOption): [ResourceType, string][] => [
  ...(o.skills ?? []).map((id): [ResourceType, string] => ["skill", id]),
  ...(o.mcp_servers ?? []).map((id): [ResourceType, string] => ["mcp_server", id]),
  ...(o.native_tool_groups ?? []).map((id): [ResourceType, string] => ["native_tool_group", id]),
];

/**
 * State of one object in a rule set. For a plugin without a rule of its own the
 * older rules on its parts speak: the same one on every part counts as a rule
 * on the plugin, anything else is `mixed` (state "none", flagged in the row).
 */
export function ruleView(rules: GroupRules, rt: ResourceType, o: ResourceOption): { state: RuleState; mixed: boolean } {
  const own = rules[rt][o.id];
  if (own || rt !== "plugin") return { state: own ?? "none", mixed: false };
  const said = partsOf(o).map(([type, id]): RuleState => rules[type][id] ?? "none");
  const same = said.length > 0 && said.every((s) => s === said[0]);
  return { state: same ? said[0] : "none", mixed: !same && said.some((s) => s !== "none") };
}

/**
 * Sets the state of some objects of one type. Deciding on a plugin also drops
 * the older rules on its parts, so that what the editor shows is all there is.
 * `touched` lists the types to send when saving.
 */
export function withRule(rules: GroupRules, rt: ResourceType, ids: string[], state: RuleState, catalog: Catalog): { rules: GroupRules; touched: ResourceType[] } {
  const next = { ...rules, [rt]: { ...rules[rt] } };
  const touched = new Set<ResourceType>([rt]);
  for (const id of ids) {
    if (state === "none") delete next[rt][id];
    else next[rt][id] = state;
    const option = rt === "plugin" ? catalog.plugin.find((o) => o.id === id) : undefined;
    for (const [type, part] of option ? partsOf(option) : []) {
      if (!next[type][part]) continue;
      if (!touched.has(type)) next[type] = { ...next[type] };
      touched.add(type);
      delete next[type][part];
    }
  }
  return { rules: next, touched: [...touched] };
}

/** Number of objects whose rule differs; a plugin counts once, whatever its parts. */
export function countChanges(a: GroupRules, b: GroupRules, catalog: Catalog): number {
  let n = 0;
  const parts = new Set(catalog.plugin.flatMap(partsOf).map(([type, id]) => `${type}:${id}`));
  for (const rt of RESOURCE_TYPES) {
    // Every skill and server belongs to a plugin: counted there.
    if (rt === "skill" || rt === "mcp_server") continue;
    for (const o of catalog[rt]) {
      if (parts.has(`${rt}:${o.id}`)) continue;
      const keys: [ResourceType, string][] = [[rt, o.id], ...(rt === "plugin" ? partsOf(o) : [])];
      if (keys.some(([type, id]) => a[type][id] !== b[type][id])) n++;
    }
  }
  return n;
}

/** Stored rules (`GET /admin/groups/{id}`) -> editable per-id states. */
export function rulesFrom(stored: Record<string, StoredRule> | undefined | null): GroupRules {
  const out = {} as GroupRules;
  for (const rt of RESOURCE_TYPES) {
    const r = stored?.[rt];
    const states: Record<string, "allow" | "deny"> = {};
    for (const id of r?.allow ?? []) states[id] = "allow";
    // Deny wins also inside one group, mirroring the backend decision.
    for (const id of r?.deny ?? []) states[id] = "deny";
    out[rt] = states;
  }
  return out;
}

/**
 * Body of `PUT /admin/groups/{id}/rules` for the edited types: `{allow, deny}`
 * or `null` when nothing is left (clears the type). Ids missing from the
 * catalogue (removed profiles, uninstalled skills…) are dropped, because the
 * backend refuses unknown ids with 422.
 */
export function rulesPayload(rules: GroupRules, edited: Iterable<ResourceType>, catalog: Catalog): Record<string, StoredRule | null> {
  const out: Record<string, StoredRule | null> = {};
  for (const rt of edited) {
    const known = new Set(catalog[rt].map((o) => o.id));
    const allow: string[] = [];
    const deny: string[] = [];
    for (const [id, s] of Object.entries(rules[rt])) {
      if (!known.has(id)) continue;
      (s === "allow" ? allow : deny).push(id);
    }
    out[rt] = allow.length || deny.length ? { allow, deny } : null;
  }
  return out;
}

/** Outcome of the user's groups alone for one resource; `partial`: only some parts of a plugin. */
export type GroupsState = "allowed" | "denied" | "partial" | "none";

/** One resource with a personal rule or a group rule of the user (`effective-access`). */
export interface EffectiveItem {
  id: string;
  /** Final outcome. */
  state: "allowed" | "denied";
  /** `personal`: a personal rule decides; `groups`: the groups decide. */
  source?: "personal" | "groups";
  /** The user's own rule, `null` = inherit from the groups. */
  personal?: "allow" | "deny" | null;
  groups_state?: GroupsState;
  allowed_by: string[];
  denied_by: string[];
  /** The personal rule reverses what the groups alone would decide. */
  overrides?: boolean;
}

/** Effective access of one resource type. */
export interface EffectiveType {
  /** Usable ids; `null` = everything (super-admin). */
  allowed: string[] | null;
  items: EffectiveItem[];
}

/** `GET /admin/users/{id}/effective-access`. */
export interface EffectiveAccessResponse {
  user_id: string;
  superadmin: boolean;
  /** Service accounts: everything in chat, nothing in the admin panel, no rules. */
  service_account?: boolean;
  groups: Group[];
  access: Partial<Record<ResourceType, EffectiveType>>;
}

/** Loads `GET /admin/access/catalog`; on failure every list is empty. */
export async function fetchCatalog(fetcher: (url: string) => Promise<Response>, base: string): Promise<Catalog> {
  try {
    const res = await fetcher(`${base}/admin/access/catalog`);
    if (!res.ok) return EMPTY_CATALOG;
    const data = await res.json();
    return { ...EMPTY_CATALOG, ...(data.types || {}) };
  } catch {
    return EMPTY_CATALOG;
  }
}

/** Parsed error of a failed response: `detail.code`, a message and the raw object detail (e.g. `user_ids`). */
export interface ApiError {
  code: string;
  message: string;
  detail: Record<string, unknown> | null;
}

/** Error of a failed response (`detail.code`, `detail.message` or text). Reads the body once. */
export async function readError(res: Response): Promise<ApiError> {
  try {
    const data = await res.json();
    const d = data?.detail;
    if (d && typeof d === "object" && !Array.isArray(d)) {
      return { code: String(d.code || ""), message: String(d.message || d.code || res.status), detail: d as Record<string, unknown> };
    }
    return { code: typeof d === "string" ? d : "", message: String(d ?? res.status), detail: null };
  } catch {
    return { code: "", message: String(res.status), detail: null };
  }
}

/** Error thrown by the group helpers, carrying the parsed API error. */
export class GroupApiError extends Error {
  constructor(public readonly api: ApiError) {
    super(api.message);
  }
}

/** Throws a `GroupApiError` for a failed response (no-op on success). */
export async function ensureOk(res: Response): Promise<void> {
  if (!res.ok) throw new GroupApiError(await readError(res));
}

/** Membership / rule error codes the UI explains in plain words. */
const KNOWN_CODES = ["superadmin_no_groups", "service_account_no_rules", "group_not_found", "groups_permission_required"] as const;

/**
 * Readable message for the group / rule error codes of the backend:
 * `superadmin_no_groups`, `service_account_no_rules` (rules never apply to
 * these accounts), `group_not_found`, `groups_permission_required` (groups and
 * personal rules need the "groups" permission), plus the anti-escalation
 * `permission_denied` reasons `self` and `superadmin_target`.
 * Returns `null` for any other error, so callers fall back to their own text.
 */
export function groupErrorMessage(t: T, err: unknown): string | null {
  const api = err instanceof GroupApiError ? err.api : null;
  const code = api?.code || (err instanceof Error ? err.message : "");
  if (code === "permission_denied") {
    const reason = String(api?.detail?.reason || "");
    if (reason === "groups_permission_required") return t(`${k}.errors.groups_permission_required`);
    if (reason === "self" || reason === "superadmin_target") return t(`${k}.errors.${reason}`);
    return null;
  }
  if (!(KNOWN_CODES as readonly string[]).includes(code)) return null;
  return t(`${k}.errors.${code}`);
}

/**
 * State of one resource as the user gets it: the personal rule if any, else
 * the outcome of the groups. Mirrors `combine_rules` in
 * `src/access/principal.py`, so the editor shows the effect of an unsaved
 * personal rule straight away.
 */
export function effectiveState(personal: RuleState, groups: GroupsState): RuleState {
  if (personal !== "none") return personal;
  return groups === "allowed" ? "allow" : groups === "denied" ? "deny" : "none";
}

/** True when a personal rule reverses the outcome of the groups. */
export function isOverride(personal: RuleState, groups: GroupsState): boolean {
  return (personal === "allow" && groups === "denied") || (personal === "deny" && groups === "allowed");
}
