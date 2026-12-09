/**
 * Shared types and helpers for the user-groups admin UI (Access → Users →
 * Groups, the "Access" dialog of the Users page and the group pickers of the
 * Users / Service accounts pages).
 *
 * Permission model (backend `src/api/admin_groups.py`, `src/access/`):
 * rules belong to groups only. For every single resource (profile, skill,
 * MCP server, native tool group, admin-panel permission, chat-ui feature) a
 * group either allows it, denies it or says nothing. A user may use a resource when at least one of
 * their groups allows it and none denies it (deny always wins); by default a
 * user can do nothing. Super-admins (role `admin`) are in no group and have
 * everything. Every other account belongs to at least one group; the system
 * group "Nuovi utenti" (`is_system`) cannot be deleted.
 */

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
  /** The default group "Nuovi utenti": not deletable, slug fixed. */
  is_system?: boolean;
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
export const RESOURCE_TYPES = ["profile", "skill", "mcp_server", "native_tool_group", "admin_section", "chat_feature"] as const;
export type ResourceType = (typeof RESOURCE_TYPES)[number];

/**
 * Tabs shared by the rule editor and the effective-access view
 * (Profili · Skill · MCP · Autorizzazioni). The "MCP" tab hosts both MCP
 * servers and native tools (for the admin they are the same kind of thing:
 * tools the agent can call). The "Autorizzazioni" tab (`authz`) shows the
 * admin-panel permissions (`admin_section`) and the chat-ui features
 * (`chat_feature`) as one table with two columns (`AuthzTable`). The label of
 * a tab comes from its first type (`types.<rt>.tab`).
 */
export const TABS: { id: string; types: ResourceType[] }[] = [
  { id: "profile", types: ["profile"] },
  { id: "skill", types: ["skill"] },
  { id: "mcp", types: ["mcp_server", "native_tool_group"] },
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
      { id: "skills", admin: "skills" },
      { id: "mcp", admin: "mcp" },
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
}

/** Existing ids per resource type, as returned by `GET /admin/access/catalog`. */
export type Catalog = Record<ResourceType, ResourceOption[]>;

/** Empty catalogue, used until `GET /admin/access/catalog` answers. */
export const EMPTY_CATALOG: Catalog = { profile: [], skill: [], mcp_server: [], native_tool_group: [], admin_section: [], chat_feature: [] };

/**
 * Options of one type as shown to the admin. Admin permissions and chat
 * features get their translated name and description from the row of the
 * "Autorizzazioni" table (`authz.<row>.name` + `.admin` / `.chat`; the backend
 * sends only ids); unmapped ids and other types keep the catalogue's.
 */
export function optionsFor(catalog: Catalog, rt: ResourceType, t: T): ResourceOption[] {
  if (rt === "admin_section" || rt === "chat_feature") {
    return catalog[rt].map((o) => {
      const row = authzRowOf(rt, o.id);
      if (!row) return o;
      return { ...o, name: t(`${k}.authz.${row.id}.name`), description: t(`${k}.authz.${row.id}.${rt === "admin_section" ? "admin" : "chat"}`) };
    });
  }
  return catalog[rt];
}

/** State of one resource in a group: allowed, denied or not mentioned. */
export type RuleState = "allow" | "deny" | "none";

/** Editable rules of a group: per type, `{id: "allow" | "deny"}` (absent id = "none"). */
export type GroupRules = Record<ResourceType, Record<string, Exclude<RuleState, "none">>>;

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

/** One resource some group of the user allows or denies (`effective-access`). */
export interface EffectiveItem {
  id: string;
  state: "allowed" | "denied";
  allowed_by: string[];
  denied_by: string[];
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

/** Membership / group error codes the UI explains in plain words. */
const KNOWN_CODES = ["group_required", "superadmin_no_groups", "group_not_found", "system_group", "groups_permission_required"] as const;

/**
 * Readable message for the group-related error codes of the backend:
 * `group_required` (some users would be left without a group; `user_ids`
 * gives how many), `superadmin_no_groups`, `group_not_found`, `system_group`,
 * `groups_permission_required` (assigning groups needs the "groups" permission).
 * Returns `null` for any other error, so callers fall back to their own text.
 *
 * @param names optional id -> display name, to list the users concerned
 */
export function groupErrorMessage(t: T, err: unknown, names?: Map<string, string>): string | null {
  const api = err instanceof GroupApiError ? err.api : null;
  const code = api?.code || (err instanceof Error ? err.message : "");
  if (!(KNOWN_CODES as readonly string[]).includes(code)) return null;
  if (code === "group_required") {
    const ids = Array.isArray(api?.detail?.user_ids) ? (api!.detail!.user_ids as string[]) : [];
    // No ids: the request itself had no group (user create / user groups).
    if (ids.length === 0) return t(`${k}.errors.group_pick`);
    const listed = names ? ids.map((id) => names.get(id)).filter(Boolean) : [];
    const base = t(`${k}.errors.group_required_${ids.length === 1 ? "one" : "other"}`, { count: ids.length });
    return listed.length ? `${base} ${listed.join(", ")}` : base;
  }
  return t(`${k}.errors.${code}`);
}
