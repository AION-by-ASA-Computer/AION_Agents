import { USERS_PAGE_AREAS, type AdminArea } from "@/lib/auth/permissions";
import {
  ArchiveRestore,
  BarChart3,
  Database,
  Blocks,
  Bot,
  Clock,
  FolderKanban,
  FlaskConical,
  HeartPulse,
  LayoutDashboard,
  MessageCircle,
  Send,
  Puzzle,
  ScrollText,
  Settings,
  ShieldCheck,
  ThumbsUp,
  Users,
  type LucideIcon,
} from "lucide-react";

/**
 * Admin destinations, shared by the sidebar and the dashboard command bar.
 * Each page is governed by one or more admin permissions (Phase 6,
 * `src/access/admin_areas.py`): Profili `profiles`, Dataset `datasets`, Plugin `plugins`
 * (or the older `skills` / `mcp`; `/skills` and `/hub` redirect there), Progetti `projects`, Job pianificati `schedules`, the Osservabilità menu `observability`,
 * Utenti any of `accounts` / `groups` / `signin` (tabs filtered by the page),
 * Account di servizio `service_accounts`, Impostazioni `settings`, WhatsApp
 * `whatsapp`, Telegram `telegram`. Panoramica and Sicurezza have no
 * permission: every panel user sees them. The former Memoria page only
 * managed projects and became Progetti (`/memory` redirects to `/projects`).
 */
export type AdminNavItem = {
  id: string;
  href: string;
  icon: LucideIcon;
  /** i18n key for the label (admin_nav.*). */
  labelKey: string;
  /**
   * Admin permissions that open the page (any of them is enough);
   * absent = open to every panel user (dashboard, security).
   */
  areas?: AdminArea[];
  /** Shown to super-admins only (the backing routes are not delegable). */
  superadminOnly?: boolean;
};

export type AdminNavGroup = {
  id: string;
  /** i18n key for the group heading; null for the ungrouped top entry. */
  labelKey: string | null;
  items: AdminNavItem[];
};

export const ADMIN_NAV: AdminNavGroup[] = [
  {
    id: "home",
    labelKey: null,
    items: [{ id: "dashboard", href: "/", icon: LayoutDashboard, labelKey: "admin_nav.dashboard" }],
  },
  {
    id: "agents",
    labelKey: "admin_nav.groups.agents",
    items: [
      { id: "profiles", href: "/profiles", icon: Bot, labelKey: "admin_nav.profiles", areas: ["profiles"] },
      // Library datasets (PLAN_datasets.md): files, search test, agent links, index generations.
      { id: "datasets", href: "/datasets", icon: Database, labelKey: "admin_nav.datasets", areas: ["datasets"] },
      // Skills and MCP servers in one page; `skills` and `mcp` are the permissions given before plugins.
      { id: "plugins", href: "/plugins", icon: Blocks, labelKey: "admin_nav.plugins", areas: ["plugins", "skills", "mcp"] },
      // Shared workspaces (PLAN_projects.md): projects, members and limits.
      { id: "projects", href: "/projects", icon: FolderKanban, labelKey: "admin_nav.projects", areas: ["projects"] },
      { id: "schedules", href: "/schedules", icon: Clock, labelKey: "admin_nav.schedules", areas: ["schedules"] },
    ],
  },
  {
    id: "observability",
    labelKey: "admin_nav.groups.observability",
    items: [
      { id: "metrics", href: "/metrics", icon: BarChart3, labelKey: "admin_nav.metrics", areas: ["observability"] },
      { id: "feedback", href: "/feedback", icon: ThumbsUp, labelKey: "admin_nav.feedback", areas: ["observability"] },
      { id: "diagnostics", href: "/diagnostics", icon: FlaskConical, labelKey: "admin_nav.diagnostics", areas: ["observability"] },
      { id: "system", href: "/system", icon: HeartPulse, labelKey: "admin_nav.system", areas: ["observability"] },
    ],
  },
  {
    id: "access",
    labelKey: "admin_nav.groups.access",
    items: [
      { id: "users", href: "/users", icon: Users, labelKey: "admin_nav.users", areas: USERS_PAGE_AREAS },
      { id: "service-accounts", href: "/service-accounts", icon: Bot, labelKey: "admin_nav.service_accounts", areas: ["service_accounts"] },
      // Extensions: unmapped admin routes are super-admin only, so the entry is too.
      { id: "extensions", href: "/extensions", icon: Puzzle, labelKey: "admin_nav.extensions", superadminOnly: true },
      // Security scans and reports: open to every panel user.
      { id: "security", href: "/security", icon: ShieldCheck, labelKey: "admin_nav.security" },
      // Tamper-evident activity log (/admin/audit-chain*): super-admin only.
      { id: "audit", href: "/audit", icon: ScrollText, labelKey: "admin_nav.audit", superadminOnly: true },
    ],
  },
  {
    id: "platform",
    labelKey: "admin_nav.groups.platform",
    items: [
      { id: "backups", href: "/backups", icon: ArchiveRestore, labelKey: "admin_nav.backups", superadminOnly: true },
      // Settings (models, memory, SMTP, file server…) is a permission of its own ("Impostazioni").
      { id: "settings", href: "/settings", icon: Settings, labelKey: "admin_nav.settings", areas: ["settings"] },
      { id: "whatsapp", href: "/whatsapp", icon: MessageCircle, labelKey: "admin_nav.whatsapp", areas: ["whatsapp"] },
      { id: "telegram", href: "/telegram", icon: Send, labelKey: "admin_nav.telegram", areas: ["telegram"] },
    ],
  },
];

/**
 * Level of one nav item for a user: the best level among its permissions
 * (`level(area)`), `"write"` for items open to every panel user.
 */
export function itemLevel(item: AdminNavItem, level: (area: AdminArea) => "read" | "write" | null): "read" | "write" | null {
  if (!item.areas?.length) return "write";
  let best: "read" | "write" | null = null;
  for (const a of item.areas) {
    const l = level(a);
    if (l === "write") return "write";
    if (l) best = l;
  }
  return best;
}

/**
 * Menu filtered for one user: items with at least one granted permission
 * (or none needed), empty groups dropped.
 */
export function visibleNav(level: (area: AdminArea) => "read" | "write" | null, superadmin = false): AdminNavGroup[] {
  return ADMIN_NAV.map((g) => ({
    ...g,
    items: g.items.filter((i) => (superadmin || !i.superadminOnly) && itemLevel(i, level) !== null),
  })).filter(
    (g) => g.items.length > 0,
  );
}

/** Nav item that owns `pathname` (longest matching href), if any. */
export function navItemFor(pathname: string): AdminNavItem | undefined {
  return ADMIN_NAV.flatMap((g) => g.items)
    .filter((i) => i.href !== "/" && isNavActive(pathname, i.href))
    .sort((a, b) => b.href.length - a.href.length)[0];
}

export function isNavActive(pathname: string, href: string): boolean {
  if (href === "/") return pathname === "/";
  return pathname === href || pathname.startsWith(`${href}/`);
}
