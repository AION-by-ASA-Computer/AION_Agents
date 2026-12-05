"use client";

/**
 * React context with the signed-in user's admin-panel access (Phase 6 permissions).
 *
 * Filled once by `AdminAuthGate` from `GET /auth/me` and read by the sidebar
 * (menu filtered by permission), `AppShell` (page gate) and
 * pages that hide write controls (`useAreaLevel`, `useCanWrite`). The backend
 * re-checks every request; this only shapes the UI.
 */

import { createContext, useContext, type ReactNode } from "react";
import { usePathname } from "next/navigation";
import { navItemFor } from "@/lib/admin-nav";
import { anyAreaLevel, areaLevel, isSuperadmin, type AdminAccessInfo, type AdminArea, type AreaLevel } from "./permissions";

const AdminAccessContext = createContext<AdminAccessInfo | null>(null);

export function AdminAccessProvider({ me, children }: { me: AdminAccessInfo | null; children: ReactNode }) {
  return <AdminAccessContext.Provider value={me}>{children}</AdminAccessContext.Provider>;
}

/** The `/auth/me` access fields (`null` while unknown or with admin auth off). */
export function useAdminAccess(): AdminAccessInfo | null {
  return useContext(AdminAccessContext);
}

/**
 * Level of a permission for the current user. With no user info (dev escape
 * hatch `AION_ADMIN_PASSWORD_AUTH=0`) everything is writable, as on the backend.
 */
export function useAreaLevel(area: AdminArea): AreaLevel | null {
  const me = useAdminAccess();
  if (!me) return "write";
  return areaLevel(me, area);
}

/** True if the user holds the admin permission `area` (granted = full access). */
export function useCanWrite(area: AdminArea): boolean {
  return useAreaLevel(area) === "write";
}

/**
 * Permissions that open the current page (from the nav item that owns the
 * URL), `undefined` on pages open to every panel user (dashboard, memory,
 * security).
 */
export function usePageAreas(): AdminArea[] | undefined {
  const pathname = usePathname() || "/";
  return navItemFor(pathname)?.areas;
}

/**
 * True if the user may change things on the current page: one of the page's
 * permissions (pages without permissions are writable by every panel user).
 * Components shared by pages of different permissions should pass their
 * permission to `useCanWrite` instead.
 */
export function usePageCanWrite(): boolean {
  const areas = usePageAreas();
  const me = useAdminAccess();
  if (!me || !areas?.length) return true;
  return anyAreaLevel(me, areas) === "write";
}

/**
 * Renders `children` only when the user may write: with the permission
 * `area` if given, else with one of the current page's permissions. Use it
 * around create / edit / delete / save controls (the backend refuses the
 * writes anyway with 403).
 */
export function WriteOnly({ area, children }: { area?: AdminArea; children: ReactNode }) {
  const pageCanWrite = usePageCanWrite();
  const me = useAdminAccess();
  const allowed = area ? !me || areaLevel(me, area) === "write" : pageCanWrite;
  return allowed ? <>{children}</> : null;
}

/** Renders `children` only for super-admins (or with admin auth off): e.g. installing MCP servers. */
export function SuperadminOnly({ children }: { children: ReactNode }) {
  return useIsSuperadmin() ? <>{children}</> : null;
}

/** True for super-admins (or with admin auth off). */
export function useIsSuperadmin(): boolean {
  const me = useAdminAccess();
  return !me || isSuperadmin(me);
}
