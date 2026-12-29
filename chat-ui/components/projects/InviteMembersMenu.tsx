"use client";

/**
 * "Invita" drop-down of the project members section (owner and project admins).
 *
 * Opens a menu anchored to the button with the users the owner may invite
 * (`GET /v1/projects/<slug>/invitable-users`: existing, active, human users
 * not yet members). The owner filters by name / username / email, ticks one
 * or more people (or "Seleziona tutti" on the filtered list) and adds them in
 * one go, with the project role chosen in the footer ("Membro" or "Admin",
 * applied to the whole selection). The API adds one member per call, so the
 * selection is posted one by one; failed invites stay selected and are
 * reported, the others are added.
 *
 * Closes on outside click and Escape. `onAdded` lets the page reload members.
 */

import { useEffect, useMemo, useRef, useState } from "react";
import { Check, Search, UserPlus } from "lucide-react";

import {
  addMember,
  listInvitableUsers,
  type AssignableProjectRole,
  type InvitableUser,
} from "@/lib/api/projects";
import { useStoredToken, useStoredUserId } from "@/lib/auth/use-stored-auth";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";
import { PersonAvatar, primaryBtn, secondaryBtn } from "./project-ui";

/** Display name of an invitable user (falls back to the username). */
const labelOf = (u: InvitableUser) => u.display_name || u.identifier;

/** Square checkbox drawn in the AION style (the row itself is the control). */
function Tick({ checked, partial = false }: { checked: boolean; partial?: boolean }) {
  return (
    <span
      aria-hidden
      className={cn(
        "flex h-4 w-4 shrink-0 items-center justify-center rounded-[5px] border transition",
        checked || partial
          ? "border-zinc-900 bg-zinc-900 text-white dark:border-zinc-100 dark:bg-zinc-100 dark:text-zinc-900"
          : "border-border bg-background dark:border-white/25 dark:bg-zinc-900",
      )}
    >
      {checked ? <Check className="h-3 w-3" strokeWidth={3} /> : partial ? <span className="h-0.5 w-2 rounded bg-current" /> : null}
    </span>
  );
}

export function InviteMembersMenu({ slug, onAdded }: { slug: string; onAdded: () => void | Promise<void> }) {
  const t = useT();
  const userId = useStoredUserId();
  const token = useStoredToken();
  const [open, setOpen] = useState(false);
  const [users, setUsers] = useState<InvitableUser[] | null>(null);
  const [query, setQuery] = useState("");
  const [selected, setSelected] = useState<Set<string>>(new Set());
  // Project role given to every selected person (default: plain member).
  const [role, setRole] = useState<AssignableProjectRole>("member");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const rootRef = useRef<HTMLDivElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);

  // Fresh list every time the menu opens: members may have changed meanwhile.
  useEffect(() => {
    if (!open) return;
    let alive = true;
    listInvitableUsers(userId, slug, token)
      .then((list) => {
        if (alive) setUsers(list);
      })
      .catch((err) => {
        if (alive) {
          setUsers([]);
          setError(err instanceof Error ? err.message : String(err));
        }
      });
    searchRef.current?.focus();
    return () => {
      alive = false;
    };
  }, [open, userId, slug, token]);

  // Outside click and Escape close the menu (the selection is dropped).
  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) close();
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") close();
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  function close() {
    setOpen(false);
    setQuery("");
    setSelected(new Set());
    setRole("member");
    setError(null);
    setUsers(null);
  }

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    const list = users ?? [];
    if (!q) return list;
    return list.filter((u) =>
      [u.display_name, u.identifier, u.email].some((v) => v && v.toLowerCase().includes(q)),
    );
  }, [users, query]);

  const selectedInView = filtered.filter((u) => selected.has(u.user_id)).length;
  const allInView = filtered.length > 0 && selectedInView === filtered.length;

  const toggle = (id: string) =>
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  // "Seleziona tutti" acts on the filtered list only, so a search narrows it.
  const toggleAll = () =>
    setSelected((prev) => {
      const next = new Set(prev);
      if (allInView) filtered.forEach((u) => next.delete(u.user_id));
      else filtered.forEach((u) => next.add(u.user_id));
      return next;
    });

  const submit = async () => {
    if (selected.size === 0) return;
    setBusy(true);
    setError(null);
    const failed = new Set<string>();
    // One call per member (the API adds a single user); sequential to keep
    // the members list order and avoid racing the same project row.
    for (const id of selected) {
      try {
        await addMember(userId, slug, id, token, role);
      } catch {
        failed.add(id);
      }
    }
    setBusy(false);
    await onAdded();
    if (failed.size === 0) {
      close();
    } else {
      setSelected(failed);
      setUsers((prev) => (prev ?? []).filter((u) => failed.has(u.user_id) || !selected.has(u.user_id)));
      setError(t("projects_ws.invite_partial", { count: failed.size }));
    }
  };

  return (
    <div ref={rootRef} className="relative">
      <button
        type="button"
        className={secondaryBtn}
        aria-haspopup="dialog"
        aria-expanded={open}
        onClick={() => (open ? close() : setOpen(true))}
      >
        <UserPlus className="h-3.5 w-3.5" aria-hidden />
        {t("projects_ws.invite")}
      </button>

      {open ? (
        <div
          role="dialog"
          aria-label={t("projects_ws.invite_title")}
          className="absolute right-0 top-full z-40 mt-2 flex w-[min(22rem,calc(100vw-2rem))] flex-col overflow-hidden rounded-2xl border border-border/80 bg-popover text-popover-foreground shadow-[0_12px_32px_-8px_rgb(0_0_0/0.25)] animate-in fade-in zoom-in-95 duration-150 dark:border-white/10 dark:bg-[#18181b]"
        >
          <div className="border-b border-border/60 p-2 dark:border-white/10">
            <label className="flex items-center gap-2 rounded-xl bg-muted/60 px-3 py-2 dark:bg-zinc-900">
              <Search className="h-3.5 w-3.5 shrink-0 text-muted-foreground" aria-hidden />
              <input
                ref={searchRef}
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder={t("projects_ws.invite_search")}
                aria-label={t("projects_ws.invite_search")}
                className="min-w-0 flex-1 bg-transparent text-sm outline-none placeholder:text-muted-foreground/80"
              />
            </label>
          </div>

          {users === null ? (
            <p className="px-4 py-6 text-center text-xs text-muted-foreground">{t("projects_ws.loading")}</p>
          ) : users.length === 0 ? (
            <p className="px-4 py-6 text-center text-xs text-muted-foreground">{t("projects_ws.invite_none")}</p>
          ) : (
            <>
              {filtered.length > 1 ? (
                <button
                  type="button"
                  onClick={toggleAll}
                  className="focus-ring flex cursor-pointer items-center gap-3 border-b border-border/60 px-4 py-2.5 text-left text-xs font-semibold text-foreground transition hover:bg-muted/60 dark:border-white/10"
                >
                  <Tick checked={allInView} partial={!allInView && selectedInView > 0} />
                  {t("projects_ws.invite_select_all", { count: filtered.length })}
                </button>
              ) : null}
              <ul role="listbox" aria-multiselectable="true" className="max-h-72 overflow-y-auto py-1">
                {filtered.length === 0 ? (
                  <li className="px-4 py-6 text-center text-xs text-muted-foreground">{t("projects_ws.invite_no_match")}</li>
                ) : (
                  filtered.map((u) => {
                    const on = selected.has(u.user_id);
                    return (
                      <li key={u.user_id} role="option" aria-selected={on}>
                        <button
                          type="button"
                          onClick={() => toggle(u.user_id)}
                          className={cn(
                            "focus-ring flex w-full cursor-pointer items-center gap-3 px-4 py-2 text-left transition hover:bg-muted/60",
                            on && "bg-muted/40",
                          )}
                        >
                          <Tick checked={on} />
                          <PersonAvatar name={labelOf(u)} />
                          <span className="min-w-0 flex-1">
                            <span className="block truncate text-sm font-medium text-foreground">{labelOf(u)}</span>
                            <span className="block truncate text-[11px] text-muted-foreground">
                              {u.email || u.identifier}
                            </span>
                          </span>
                        </button>
                      </li>
                    );
                  })
                )}
              </ul>
            </>
          )}

          {error ? <p className="border-t border-border/60 px-4 py-2 text-xs text-destructive dark:border-white/10">{error}</p> : null}

          {/* Role of the invited people: segmented control, one role for the whole selection. */}
          <div className="border-t border-border/60 px-4 py-2.5 dark:border-white/10">
            <div className="flex items-center justify-between gap-3">
              <span className="text-xs font-medium text-muted-foreground">{t("projects_ws.invite_role")}</span>
              <div role="radiogroup" aria-label={t("projects_ws.invite_role")} className="inline-flex rounded-lg bg-muted/60 p-0.5 dark:bg-zinc-900">
                {(["member", "maintainer", "admin"] as const).map((r) => (
                  <button
                    key={r}
                    type="button"
                    role="radio"
                    aria-checked={role === r}
                    onClick={() => setRole(r)}
                    className={cn(
                      "focus-ring cursor-pointer rounded-md px-2 py-1 text-xs font-medium transition",
                      role === r
                        ? "bg-background text-foreground shadow-sm dark:bg-zinc-700"
                        : "text-muted-foreground hover:text-foreground",
                    )}
                  >
                    {t(
                      r === "admin"
                        ? "projects_ws.role_admin"
                        : r === "maintainer"
                          ? "projects_ws.role_maintainer"
                          : "projects_ws.role_member",
                    )}
                  </button>
                ))}
              </div>
            </div>
            {role === "admin" ? (
              <p className="mt-1.5 text-[11px] leading-snug text-muted-foreground">{t("projects_ws.invite_role_hint_admin")}</p>
            ) : role === "maintainer" ? (
              <p className="mt-1.5 text-[11px] leading-snug text-muted-foreground">{t("projects_ws.invite_role_hint_maintainer")}</p>
            ) : null}
          </div>

          <div className="flex items-center justify-between gap-2 border-t border-border/60 bg-muted/25 px-3 py-2.5 dark:border-white/10 dark:bg-zinc-900/60">
            <button type="button" className="focus-ring cursor-pointer rounded-lg px-2 py-1 text-xs text-muted-foreground hover:text-foreground" onClick={close}>
              {t("btn.cancel")}
            </button>
            <button type="button" className={primaryBtn} disabled={busy || selected.size === 0} onClick={() => void submit()}>
              <UserPlus className="h-3.5 w-3.5" aria-hidden />
              {busy
                ? t("projects_ws.invite_adding")
                : selected.size > 0
                  ? t("projects_ws.invite_add", { count: selected.size })
                  : t("projects_ws.invite")}
            </button>
          </div>
        </div>
      ) : null}
    </div>
  );
}
