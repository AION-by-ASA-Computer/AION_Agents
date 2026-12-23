"use client";

/**
 * Current-user context for chat-ui.
 *
 * Single place that reads `GET /auth/me` and exposes the logged-in user, their
 * roles, groups and effective permissions to every component (sidebar, future
 * "My profiles" editor, integrations picker...). Before this, components
 * fetched `/auth/me` on their own and each derived `isAdmin` locally.
 *
 * Permissions are strings `<resource_type>:<resource_id>:<action>` computed by
 * the backend (`src/access/policy.py:effective_permissions`). They only drive
 * what the UI shows: the backend re-checks every request.
 *
 * Mounted in `app/layout.tsx` inside `AuthGate`. Reloads when the stored token
 * changes (login/logout, also detected on navigation) and on the
 * `aion-profile-updated` window event fired after the user edits their account.
 */

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { usePathname } from "next/navigation";

import { apiBase } from "@/lib/config";
import { getStoredToken } from "@/lib/auth/storage";
import { isDevicePath } from "@/lib/device-node/routes";

/** Subset of the `/auth/me` payload used by the UI. */
export type CurrentUser = {
  user_id?: string;
  identifier?: string;
  display_name?: string;
  email?: string;
  roles: string[];
  groups: string[];
  permissions: string[];
  /** May the user open the admin panel (Phase 5: super-admin, any area, or not "chat-ui only"). */
  admin_access?: boolean;
  /**
   * Chat-ui functions the user's groups allow (`src/access/policy.py:chat_features`):
   * ids of `CHAT_FEATURES` below. Missing on older backends (= everything allowed).
   */
  chat_features?: string[];
  metadata?: { avatar_url?: string; profile_color?: string; language?: string };
};

/**
 * Chat-ui functions gated by `chat_feature` group rules (Phase 6 of the access
 * plan). Mirrors `CHAT_FEATURES` in `src/access/policy.py`; the backend answers
 * `403 feature_not_allowed` when one is used without permission.
 */
export const CHAT_FEATURES = ["private_profiles", "schedules", "whatsapp", "telegram", "projects", "devices"] as const;
export type ChatFeature = (typeof CHAT_FEATURES)[number];

/**
 * True if `user` may use `feature`. Safe fallbacks: no user (auth disabled,
 * logged out, still loading) or a backend that does not send `chat_features`
 * allow everything, so the UI never hides a function the server would accept.
 */
export function chatFeatureAllowed(user: CurrentUser | null, feature: ChatFeature): boolean {
  if (!user || !Array.isArray(user.chat_features)) return true;
  return user.chat_features.includes(feature);
}

type CurrentUserContextValue = {
  /** `null` while loading, when logged out or when auth is disabled. */
  user: CurrentUser | null;
  loading: boolean;
  /** True if the user may open the admin panel (role or any admin permission). */
  isAdmin: boolean;
  /**
   * True for super-admins (`admin` role). Only they may delete memory notes
   * (decision D9 of PLAN_projects.md); `isAdmin` is broader (any admin permission).
   */
  isSuperadmin: boolean;
  /** Permission check mirroring `src.access.policy.can` (UI hint only). */
  can: (resourceType: string, action: string, resourceId?: string) => boolean;
  /** May the user use this chat-ui function (`chat_features`, UI hint only)? */
  hasFeature: (feature: ChatFeature) => boolean;
  /** Force a refetch of `/auth/me`. */
  reload: () => void;
};

const CurrentUserContext = createContext<CurrentUserContextValue | null>(null);

/**
 * True if `permissions` grants `action` on `resourceType`/`resourceId`.
 *
 * A `*` resource id in a permission matches any id; `write` implies `read`.
 * Without `resourceId` the check asks "on at least one resource".
 */
export function hasPermission(
  permissions: readonly string[],
  resourceType: string,
  action: string,
  resourceId?: string,
): boolean {
  const actions = action === "read" ? ["read", "write"] : [action];
  return permissions.some((perm) => {
    const [rt, rid, act] = perm.split(":");
    if (rt !== resourceType || !actions.includes(act)) return false;
    return !resourceId || rid === "*" || rid === resourceId;
  });
}

function normalize(data: Partial<CurrentUser> | null): CurrentUser | null {
  if (!data) return null;
  return {
    ...data,
    roles: Array.isArray(data.roles) ? data.roles : [],
    groups: Array.isArray(data.groups) ? data.groups : [],
    permissions: Array.isArray(data.permissions) ? data.permissions : [],
  };
}

export function CurrentUserProvider({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const [user, setUser] = useState<CurrentUser | null>(null);
  const [loading, setLoading] = useState(true);
  // Token of the last fetch: navigation after login/logout changes it without
  // a `storage` event (same tab), so we compare on every pathname change.
  const fetchedToken = useRef<string | null | undefined>(undefined);
  const requestSeq = useRef(0);

  const load = useCallback(() => {
    const token = getStoredToken();
    fetchedToken.current = token;
    const seq = ++requestSeq.current;
    if (!token) {
      setUser(null);
      setLoading(false);
      return;
    }
    setLoading(true);
    void fetch(`${apiBase()}/auth/me`, {
      headers: { Authorization: `Bearer ${token}` },
      cache: "no-store",
    })
      .then((res) => (res.ok ? res.json() : null))
      .then((data: Partial<CurrentUser> | null) => {
        if (seq === requestSeq.current) setUser(normalize(data));
      })
      .catch(() => {
        if (seq === requestSeq.current) setUser(null);
      })
      .finally(() => {
        if (seq === requestSeq.current) setLoading(false);
      });
  }, []);

  useEffect(() => {
    // The phone-device pages must not use the user's token at all.
    if (!isDevicePath(pathname) && fetchedToken.current !== getStoredToken()) load();
  }, [pathname, load]);

  useEffect(() => {
    window.addEventListener("aion-profile-updated", load);
    window.addEventListener("storage", load);
    return () => {
      window.removeEventListener("aion-profile-updated", load);
      window.removeEventListener("storage", load);
    };
  }, [load]);

  const value = useMemo<CurrentUserContextValue>(() => {
    const perms = user?.permissions ?? [];
    return {
      user,
      loading,
      // Backend decision when available (Phase 5), role / admin areas otherwise.
      isAdmin:
        !!user &&
        (typeof user.admin_access === "boolean"
          ? user.admin_access
          : user.roles.includes("admin") || hasPermission(perms, "admin_section", "read")),
      isSuperadmin: !!user && user.roles.includes("admin"),
      can: (resourceType, action, resourceId) =>
        hasPermission(perms, resourceType, action, resourceId),
      hasFeature: (feature) => chatFeatureAllowed(user, feature),
      reload: load,
    };
  }, [user, loading, load]);

  return <CurrentUserContext.Provider value={value}>{children}</CurrentUserContext.Provider>;
}

/** Access the current user; must be used under `CurrentUserProvider`. */
export function useCurrentUser(): CurrentUserContextValue {
  const ctx = useContext(CurrentUserContext);
  if (!ctx) throw new Error("useCurrentUser must be used inside CurrentUserProvider");
  return ctx;
}
