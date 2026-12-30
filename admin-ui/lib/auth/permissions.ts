/**
 * Admin-panel permission helpers (access control, Phase 6).
 *
 * The panel is split into fine-grained permissions ("areas" in the code, a
 * name kept from Phase 5). A granted permission is full access to what it
 * covers (`src/access/admin_areas.py`, route table = source of truth):
 * - `profiles`          page Profili (only the manageable profiles)
 * - `datasets`          page Dataset (library datasets and their documents)
 * - `plugins`           page Plugin (only the manageable plugins; installing and
 *                       removing them is super-admin only)
 * - `skills`, `mcp`     given before plugins: the same page, only the skills or
 *                       only the MCP servers
 * - `projects`          page Progetti (every project, its members and limits)
 * - `schedules`         page Job pianificati
 * - `whatsapp`          page WhatsApp
 * - `telegram`          page Telegram
 * - `accounts`          tab Account of the Users page
 * - `groups`            tab Gruppi of the Users page + assigning users to groups
 * - `signin`            tab Accesso (and Migrazione) of the Users page
 * - `service_accounts`  page Account di servizio
 * - `settings`          page Impostazioni
 * - `observability`     menu Osservabilità (metrics, feedback, diagnostics, system)
 * Panoramica (dashboard) and Sicurezza are open to everyone who may enter
 * the panel (at least one permission).
 *
 * Besides the admin permissions, groups grant chat-ui features
 * (`chat_feature`: private profiles, own scheduled jobs, WhatsApp and
 * Telegram linking, projects). They are edited in the same "Autorizzazioni" table of
 * the group rules (column "Chat") and are not used by the admin panel itself.
 *
 * `GET /auth/me` sends `admin_access` (may the user enter at all),
 * `admin_areas` (`{permission: "write"}`), `chat_features` and the flat
 * `permissions` list. These helpers turn them into UI decisions (gate, menu,
 * hidden controls). They are hints only: the backend checks every request.
 */

export type AdminArea =
  | "profiles"
  | "datasets"
  | "plugins"
  | "skills"
  | "mcp"
  | "projects"
  | "schedules"
  | "whatsapp"
  | "telegram"
  | "accounts"
  | "groups"
  | "signin"
  | "service_accounts"
  | "settings"
  | "observability";
export type AreaLevel = "read" | "write";
/** Every admin permission, in the backend order (`AREAS` in `src/access/admin_areas.py`). */
export const ADMIN_AREAS: AdminArea[] = [
  "profiles",
  "datasets",
  "plugins",
  "skills",
  "mcp",
  "projects",
  "schedules",
  "whatsapp",
  "telegram",
  "accounts",
  "groups",
  "signin",
  "service_accounts",
  "settings",
  "observability",
];

/** Permissions that open the Users page (each one shows its own tabs). */
export const USERS_PAGE_AREAS: AdminArea[] = ["accounts", "groups", "signin"];

/** Chat-ui features granted by groups (`CHAT_FEATURES` in `src/access/policy.py`). */
export type ChatFeature = "private_profiles" | "schedules" | "whatsapp" | "telegram" | "projects";
export const CHAT_FEATURES: ChatFeature[] = ["private_profiles", "schedules", "whatsapp", "telegram", "projects"];

/** The `/auth/me` fields the admin UI needs for access decisions. */
export type AdminAccessInfo = {
  user_id?: string;
  identifier?: string;
  roles?: string[];
  /** Flat `"<resource_type>:<id>:<action>"` list (super-admins get `*` ids). */
  permissions?: string[];
  admin_access?: boolean;
  admin_areas?: Partial<Record<AdminArea, AreaLevel>>;
  /** Chat-ui features the user may use (informative in the admin panel). */
  chat_features?: string[];
  /** Slugs of the user's groups (used to lock the groups they belong to). */
  groups?: string[];
};

/**
 * True if `permissions` grants `action` on `resourceType`/`resourceId`.
 * A `*` id matches any resource; `write` implies `read`; no `resourceId`
 * means "on at least one resource".
 */
export function hasPermission(
  permissions: readonly string[] | undefined,
  resourceType: string,
  action: string,
  resourceId?: string,
): boolean {
  const actions = action === "read" ? ["read", "write"] : [action];
  return (permissions ?? []).some((perm) => {
    const [rt, rid, act] = perm.split(":");
    if (rt !== resourceType || !actions.includes(act)) return false;
    return !resourceId || rid === "*" || rid === resourceId;
  });
}

/** Holder of the `admin` role (every permission, creates other admins). */
export function isSuperadmin(me: AdminAccessInfo | null | undefined): boolean {
  return !!me && Array.isArray(me.roles) && me.roles.includes("admin");
}

/**
 * May this user open the admin panel at all? Uses `admin_access` from the
 * backend; falls back to the role for backends that do not send it yet.
 */
export function canAccessAdmin(me: AdminAccessInfo): boolean {
  if (isSuperadmin(me)) return true;
  if (typeof me.admin_access === "boolean") return me.admin_access;
  return hasPermission(me.permissions, "admin_section", "read");
}

/** Level of one permission for this user (`null` = not granted; granted = `write`). */
export function areaLevel(me: AdminAccessInfo | null | undefined, area: AdminArea): AreaLevel | null {
  if (!me) return null;
  if (isSuperadmin(me)) return "write";
  return me.admin_areas?.[area] ?? null;
}

/**
 * Best level among several permissions (any of them is enough), `null` when
 * none is granted. Used by pages opened by more than one permission (Users).
 */
export function anyAreaLevel(me: AdminAccessInfo | null | undefined, areas: readonly AdminArea[]): AreaLevel | null {
  let best: AreaLevel | null = null;
  for (const a of areas) {
    const l = areaLevel(me, a);
    if (l === "write") return "write";
    if (l) best = l;
  }
  return best;
}

/**
 * May the user put `resourceId` of `resourceType` (`skill`, `mcp_server`,
 * `native_tool_group`) in a profile? Super-admins always; others only items
 * they may use themself (profile editor anti-escalation, `src/access/manage.py`).
 * Without user info (admin auth off) everything is allowed, as on the backend.
 */
export function canUseResource(me: AdminAccessInfo | null | undefined, resourceType: string, resourceId: string): boolean {
  if (!me || isSuperadmin(me)) return true;
  return hasPermission(me.permissions, resourceType, "use", resourceId);
}
