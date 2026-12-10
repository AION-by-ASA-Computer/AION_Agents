"use client";

/**
 * "Groups" tab of the Users page (Access → Users → Groups).
 *
 * A group bundles users (people only) and carries the
 * access rules of its members: for each profile, skill, MCP server, native
 * tool group, admin-panel permission and chat-ui feature it allows, denies or
 * says nothing; deny wins between groups, and by default nobody can do
 * anything. A user's personal rules (edited from the "Access" dialog) win
 * over the groups. Conflicts between groups and personal exceptions (rules
 * that reverse a group decision) are reachable from the "Verifica permessi"
 * button of the table toolbar (`AccessReview`), so they are never silent but
 * do not crowd the page when there are many.
 * Groups are optional. At most one group is the default group (star, warm
 * tint): new accounts join it. Group slugs are internal (derived by the
 * backend from the name) and never shown here.
 *
 * From this tab an admin lists, creates, renames and deletes groups, edits
 * members (`GroupMembersDialog`) and rules (`GroupRulesDialog`).
 * Backend: `/admin/groups*` (`src/api/admin_groups.py`). Rendered by
 * `app/users/page.tsx`, which owns the toast and refreshes its own data
 * (group chips, "Access" dialog) through `onChanged`.
 */

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Loader2,
  Lock,
  Pencil,
  Plus,
  ShieldCheck,
  Star,
  Trash2,
  UsersRound,
} from "lucide-react";
import { apiBase } from "@/lib/api";
import { apiFetch } from "@/lib/api/headers";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";
import { getLocale } from "@/lib/i18n/i18n-store";
import type { ToastState } from "@/components/PageToast";
import { ghostBtn, outlineBtn, solidBtn } from "@/components/ui/classes";
import { SearchField } from "@/components/ui/SearchField";
import { DeleteDialog } from "@/components/ui/ConfirmDialogs";
import {
  GroupFormDialog,
  type GroupFormValues,
} from "@/components/groups/GroupFormDialog";
import {
  GroupMembersDialog,
  type AccountOption,
} from "@/components/groups/GroupMembersDialog";
import { GroupRulesDialog } from "@/components/groups/GroupRulesDialog";
import { AccessReviewButton, AccessReviewDialog } from "@/components/groups/AccessReview";
import { Tag } from "@/components/ui/Tag";
import {
  useAdminAccess,
  useCanWrite,
  useIsSuperadmin,
} from "@/lib/auth/admin-access";
import {
  EMPTY_CATALOG,
  fetchCatalog,
  k,
  type PersonalOverride,
  type RuleConflict,
  ensureOk,
  groupErrorMessage,
  readError,
  rulesFrom,
  type Catalog,
  type Group,
  type GroupDetail,
  type StoredRule,
} from "@/components/groups/shared";

/** Columns: group, members, actions (table from md up). */
const GRID = "md:grid-cols-[minmax(0,1fr)_7rem_10rem]";
type ListState = "loading" | "ready" | "error";

/** Square action button of a row, labelled for screen readers and on hover. */
function IconAction({
  label,
  onClick,
  danger,
  children,
}: {
  label: string;
  onClick: () => void;
  danger?: boolean;
  children: React.ReactNode;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      title={label}
      aria-label={label}
      className={cn(
        "focus-ring inline-flex h-9 w-9 items-center justify-center rounded-xl text-muted-foreground transition-colors hover:bg-secondary hover:text-foreground",
        danger && "hover:bg-destructive/10 hover:text-destructive",
      )}
    >
      {children}
    </button>
  );
}

/** Empty state: explains what groups are for (no group exists yet). */
function EmptyState({
  t,
  onCreate,
}: {
  t: (key: string, vars?: Record<string, string | number>) => string;
  onCreate?: () => void;
}) {
  return (
    <div className="flex flex-col items-center rounded-3xl border border-dashed border-border px-6 py-16 text-center">
      <span
        aria-hidden
        className="flex h-11 w-11 items-center justify-center rounded-2xl bg-secondary text-muted-foreground"
      >
        <UsersRound className="h-5 w-5" />
      </span>
      <h2 className="mt-4 text-lg font-semibold tracking-[-0.015em]">
        {t(`${k}.empty.title`)}
      </h2>
      <p className="mt-1.5 max-w-[56ch] text-sm text-muted-foreground">
        {t(`${k}.empty.body`)}
      </p>
      {onCreate && (
        <button
          type="button"
          className={cn(solidBtn, "mt-7")}
          onClick={onCreate}
        >
          <Plus className="h-4 w-4" aria-hidden />
          {t(`${k}.add`)}
        </button>
      )}
    </div>
  );
}

/**
 * Group list with create / members / rules / rename / delete actions.
 *
 * @param onToast   shows a success or error message in the parent page's toast
 * @param onChanged called after any change to groups or memberships, so the
 *                  parent can reload what depends on them (user group chips,
 *                  the group list of the "Access" dialog)
 * @param onOpenUser opens the "Access" dialog of a user (personal exceptions list)
 * @param reloadKey  changes when the parent saved personal rules: reload the exceptions
 */
export function GroupsPanel({
  onToast,
  onChanged,
  onOpenUser,
  reloadKey,
}: {
  onToast: (toast: ToastState) => void;
  onChanged?: () => void;
  onOpenUser?: (userId: string) => void;
  reloadKey?: number;
}) {
  const t = useT();
  // Phase 6: the "groups" permission manages groups; without it (revoked
  // meanwhile) the list stays browsable but create / rename / delete are hidden
  // (members and rules open read-only; the backend refuses any change).
  const canWrite = useCanWrite("groups");
  const me = useAdminAccess();
  const isSuper = useIsSuperadmin();
  /**
   * A group the caller belongs to is read-only for them unless it lets its
   * members edit it (`members_can_edit`): otherwise they could grant
   * themself permissions. The backend refuses with `own_group` anyway.
   */
  const lockedForMe = (g: Group) =>
    !isSuper && !!me?.groups?.includes(g.slug) && !g.members_can_edit;
  const [groups, setGroups] = useState<Group[]>([]);
  // Items one group allows and another group of the same users denies.
  const [conflicts, setConflicts] = useState<RuleConflict[]>([]);
  // Personal rules that reverse what the user's groups decide.
  const [overrides, setOverrides] = useState<PersonalOverride[]>([]);
  // "Verifica permessi" dialog (conflicts + personal exceptions), closed by default.
  const [reviewOpen, setReviewOpen] = useState(false);
  const [listState, setListState] = useState<ListState>("loading");
  const [catalog, setCatalog] = useState<Catalog>(EMPTY_CATALOG);
  const [query, setQuery] = useState("");
  const [saving, setSaving] = useState(false);

  const [formGroup, setFormGroup] = useState<Group | "new" | null>(null);
  const [formError, setFormError] = useState<string | undefined>();
  const [membersOf, setMembersOf] = useState<{
    group: GroupDetail;
    accounts: AccountOption[];
  } | null>(null);
  const [rulesOf, setRulesOf] = useState<GroupDetail | null>(null);
  const [deleteGroup, setDeleteGroup] = useState<Group | null>(null);

  /** Error toast; known group errors get a plain explanation instead of the raw code. */
  const fail = useCallback(
    (key: string, err: unknown) =>
      onToast({
        message:
          groupErrorMessage(t, err) ??
          t(`${k}.toast.${key}`, {
            error: err instanceof Error ? err.message : String(err),
          }),
        variant: "error",
      }),
    [t, onToast],
  );

  const loadGroups = useCallback(async () => {
    try {
      const res = await apiFetch(`${apiBase()}/admin/groups`);
      if (!res.ok) throw new Error((await readError(res)).message);
      const data = await res.json();
      setGroups(data.items || []);
      setListState("ready");
      // Conflicts are informative: a failure just hides the banner.
      const [c, o] = await Promise.all([
        apiFetch(`${apiBase()}/admin/access/conflicts`),
        apiFetch(`${apiBase()}/admin/access/overrides`),
      ]);
      setConflicts(c.ok ? ((await c.json()).items ?? []) : []);
      setOverrides(o.ok ? ((await o.json()).items ?? []) : []);
    } catch (err) {
      setListState("error");
      fail("load_failed", err);
    }
  }, [fail]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- fetch on mount
    void loadGroups();
    // The catalogue only feeds the rules dialog: on failure its lists are empty.
    void fetchCatalog(apiFetch, apiBase()).then(setCatalog);
  }, [loadGroups]);

  // Personal rules saved from the "Access" dialog change the exceptions list.
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- refetch on parent signal
    if (reloadKey) void loadGroups();
  }, [reloadKey, loadGroups]);

  const rows = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return groups;
    return groups.filter((g) =>
      [g.name, g.description].some((v) => (v || "").toLowerCase().includes(q)),
    );
  }, [groups, query]);

  const pluralKey = (n: number) =>
    new Intl.PluralRules(getLocale()).select(n) === "one" ? "one" : "other";
  const plural = (n: number) => t(`${k}.count_${pluralKey(n)}`, { count: n });
  const membersLabel = (n: number) =>
    t(`${k}.members_count_${pluralKey(n)}`, { count: n });

  /** Group detail (members + rules), needed by the members and rules dialogs. */
  const fetchDetail = async (g: Group): Promise<GroupDetail> => {
    const res = await apiFetch(`${apiBase()}/admin/groups/${g.id}`);
    if (!res.ok) throw new Error((await readError(res)).message);
    return res.json();
  };

  const saveGroup = async (v: GroupFormValues) => {
    const editing = formGroup !== null && formGroup !== "new";
    setSaving(true);
    setFormError(undefined);
    try {
      const res = await apiFetch(
        editing
          ? `${apiBase()}/admin/groups/${(formGroup as Group).id}`
          : `${apiBase()}/admin/groups`,
        {
          method: editing ? "PATCH" : "POST",
          headers: { "Content-Type": "application/json" },
          // No slug: the backend derives it from the name and keeps it on edits.
          body: JSON.stringify({
            name: v.name,
            description: v.description,
            members_can_edit: v.membersCanEdit,
            // The backend clears the flag on the previous default group.
            is_default: v.isDefault,
          }),
        },
      );
      if (res.status === 409) {
        setFormError((await readError(res)).message);
        return;
      }
      await ensureOk(res);
      setFormGroup(null);
      onToast({
        message: t(`${k}.toast.${editing ? "updated" : "created"}`),
        variant: "success",
      });
      void loadGroups();
      onChanged?.();
    } catch (err) {
      fail("save_failed", err);
    } finally {
      setSaving(false);
    }
  };

  const openMembers = async (g: Group) => {
    try {
      const [detail, usersRes] = await Promise.all([
        fetchDetail(g),
        apiFetch(`${apiBase()}/admin/users`),
      ]);
      if (!usersRes.ok) throw new Error((await readError(usersRes)).message);
      const data = await usersRes.json();
      setMembersOf({ group: detail, accounts: data.users || [] });
    } catch (err) {
      fail("load_failed", err);
    }
  };

  const saveMembers = async (userIds: string[]) => {
    if (!membersOf) return;
    setSaving(true);
    try {
      const res = await apiFetch(
        `${apiBase()}/admin/groups/${membersOf.group.id}/members`,
        {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ user_ids: userIds }),
        },
      );
      await ensureOk(res);
      setMembersOf(null);
      onToast({ message: t(`${k}.toast.members_saved`), variant: "success" });
      void loadGroups();
      onChanged?.();
    } catch (err) {
      fail("save_failed", err);
    } finally {
      setSaving(false);
    }
  };

  const openRules = async (g: Group) => {
    try {
      setRulesOf(await fetchDetail(g));
    } catch (err) {
      fail("load_failed", err);
    }
  };

  /** Saves the edited types (`{type: {allow, deny} | null}`). */
  const saveRules = async (rules: Record<string, StoredRule | null>) => {
    if (!rulesOf) return;
    setSaving(true);
    try {
      const res = await apiFetch(
        `${apiBase()}/admin/groups/${rulesOf.id}/rules`,
        {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ rules }),
        },
      );
      if (!res.ok) throw new Error((await readError(res)).message);
      setRulesOf(null);
      onToast({ message: t(`${k}.toast.rules_saved`), variant: "success" });
      // Rules changed: refresh the conflicts banner.
      void loadGroups();
    } catch (err) {
      fail("save_failed", err);
    } finally {
      setSaving(false);
    }
  };

  const removeGroup = async () => {
    if (!deleteGroup) return;
    setSaving(true);
    try {
      const res = await apiFetch(
        `${apiBase()}/admin/groups/${deleteGroup.id}`,
        { method: "DELETE" },
      );
      await ensureOk(res);
      setDeleteGroup(null);
      onToast({ message: t(`${k}.toast.deleted`), variant: "success" });
      void loadGroups();
      onChanged?.();
    } catch (err) {
      fail("delete_failed", err);
    } finally {
      setSaving(false);
    }
  };

  const openCreate = () => {
    setFormError(undefined);
    setFormGroup("new");
  };

  return (
    <section aria-labelledby="groups-title" className="flex flex-col gap-4">
      <div className="flex flex-col gap-4 sm:flex-row sm:items-end">
        <div className="min-w-0 flex-1">
          <h2
            id="groups-title"
            className="text-lg font-semibold tracking-[-0.015em]"
          >
            {t(`${k}.title`)}
          </h2>
          <p className="mt-1 max-w-[70ch] text-sm text-muted-foreground">
            {t(`${k}.subtitle`)}
          </p>
        </div>
        {canWrite && listState === "ready" && groups.length > 0 && (
          <button type="button" className={solidBtn} onClick={openCreate}>
            <Plus className="h-4 w-4" aria-hidden />
            {t(`${k}.add`)}
          </button>
        )}
      </div>

      {listState === "loading" && (
        <div
          className="flex items-center gap-2 px-1 py-10 text-sm text-muted-foreground"
          role="status"
        >
          <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
          {t(`${k}.loading`)}
        </div>
      )}

      {listState === "error" && (
        <div className="flex flex-col items-start gap-3 px-1 py-10">
          <p className="text-sm text-destructive">{t(`${k}.error`)}</p>
          <button
            type="button"
            className={outlineBtn}
            onClick={() => {
              setListState("loading");
              void loadGroups();
            }}
          >
            {t(`${k}.retry`)}
          </button>
        </div>
      )}

      {listState === "ready" && groups.length === 0 && (
        <EmptyState t={t} onCreate={canWrite ? openCreate : undefined} />
      )}

      {listState === "ready" && groups.length > 0 && (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <div className="min-w-[14rem] flex-1 sm:max-w-sm">
              <SearchField
                value={query}
                onChange={setQuery}
                placeholder={t(`${k}.search`)}
              />
            </div>
            <span className="ml-auto text-sm tabular-nums text-muted-foreground">
              {query.trim()
                ? t(`${k}.count_filtered`, {
                    shown: rows.length,
                    total: groups.length,
                  })
                : plural(groups.length)}
            </span>
            <AccessReviewButton
              conflicts={conflicts.length}
              overrides={overrides.length}
              t={t}
              onClick={() => setReviewOpen(true)}
            />
          </div>

          <div className="rounded-3xl border border-border/70 bg-card">
            <div
              className={cn(
                "hidden items-center gap-4 border-b border-border/60 px-5 py-2 md:grid",
                GRID,
              )}
            >
              <span className="text-xs font-medium text-muted-foreground">
                {t(`${k}.cols.group`)}
              </span>
              <span className="text-xs font-medium text-muted-foreground">
                {t(`${k}.cols.members`)}
              </span>
              <span className="text-right text-xs font-medium text-muted-foreground">
                {t(`${k}.cols.actions`)}
              </span>
            </div>
            {rows.length === 0 ? (
              <div className="px-6 py-16 text-center">
                <p className="text-sm text-muted-foreground">
                  {t(`${k}.empty.search`)}
                </p>
                <button
                  type="button"
                  className={cn(ghostBtn, "mt-3")}
                  onClick={() => setQuery("")}
                >
                  {t(`${k}.empty.clear_filters`)}
                </button>
              </div>
            ) : (
              <ul className="overflow-hidden rounded-b-3xl">
                {rows.map((g) => (
                  <li
                    key={g.id}
                    className="border-b border-border/40 last:border-b-0"
                  >
                    {/* The default group gets a warm tint and a star: new accounts land here. */}
                    <div
                      className={cn(
                        "grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-4 gap-y-1 px-5 py-3 transition-colors",
                        g.is_default
                          ? "bg-warning/[0.06] hover:bg-warning/[0.1]"
                          : "hover:bg-secondary/40",
                        GRID,
                      )}
                    >
                      <div className="flex min-w-0 items-center gap-3">
                        <span
                          aria-hidden
                          className={cn(
                            "flex h-9 w-9 shrink-0 items-center justify-center rounded-xl ring-1 ring-inset",
                            g.is_default
                              ? "bg-warning/12 text-warning ring-warning/30"
                              : "bg-secondary text-muted-foreground ring-border/70",
                          )}
                        >
                          {g.is_default ? (
                            <Star className="h-4 w-4 fill-current" />
                          ) : (
                            <UsersRound className="h-4 w-4" />
                          )}
                        </span>
                        <div className="min-w-0">
                          <div className="flex min-w-0 items-center gap-2">
                            <span className="truncate text-sm font-medium">
                              {g.name}
                            </span>
                            {/* Tags: default group first, then whether the caller can change it. */}
                            {g.is_default && (
                              <Tag
                                tone="warning"
                                icon={Star}
                                title={t(`${k}.default_hint`)}
                              >
                                {t(`${k}.default_badge`)}
                              </Tag>
                            )}
                            {canWrite && lockedForMe(g) && (
                              <Tag
                                tone="warning"
                                icon={Lock}
                                title={t(`${k}.own_locked_hint`)}
                              >
                                {t(`${k}.own_locked`)}
                              </Tag>
                            )}
                          </div>
                          {g.description && (
                            <div
                              className="mt-0.5 truncate text-xs text-muted-foreground"
                              title={g.description}
                            >
                              {g.description}
                            </div>
                          )}
                        </div>
                      </div>
                      <div className="flex items-center justify-end gap-0.5 md:order-last">
                        <IconAction
                          label={t(`${k}.row.members`, { name: g.name })}
                          onClick={() => void openMembers(g)}
                        >
                          <UsersRound className="h-4 w-4" aria-hidden />
                        </IconAction>
                        <IconAction
                          label={t(`${k}.row.rules`, { name: g.name })}
                          onClick={() => void openRules(g)}
                        >
                          <ShieldCheck className="h-4 w-4" aria-hidden />
                        </IconAction>
                        {canWrite && !lockedForMe(g) && (
                          <>
                            <IconAction
                              label={t(`${k}.row.edit`, { name: g.name })}
                              onClick={() => setFormGroup(g)}
                            >
                              <Pencil className="h-4 w-4" aria-hidden />
                            </IconAction>
                            <IconAction
                              label={t(`${k}.row.delete`, { name: g.name })}
                              onClick={() => setDeleteGroup(g)}
                              danger
                            >
                              <Trash2 className="h-4 w-4" aria-hidden />
                            </IconAction>
                          </>
                        )}
                      </div>
                      <div className="col-span-2 pl-12 md:col-span-1 md:pl-0">
                        <span
                          className={cn(
                            "inline-flex items-center gap-1.5 text-sm tabular-nums",
                            g.member_count
                              ? "text-foreground"
                              : "text-muted-foreground",
                          )}
                        >
                          <UsersRound
                            className="h-3.5 w-3.5 text-muted-foreground"
                            aria-hidden
                          />
                          {membersLabel(g.member_count)}
                        </span>
                      </div>
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </>
      )}

      {formGroup && (
        <GroupFormDialog
          group={formGroup === "new" ? null : formGroup}
          currentDefault={
            groups.find(
              (g) =>
                g.is_default &&
                (formGroup === "new" || g.id !== formGroup.id),
            )?.name
          }
          busy={saving}
          formError={formError}
          t={t}
          onSubmit={(v) => void saveGroup(v)}
          onClose={() => !saving && setFormGroup(null)}
        />
      )}

      {membersOf && (
        <GroupMembersDialog
          groupName={membersOf.group.name}
          accounts={membersOf.accounts}
          initial={membersOf.group.members.map((m) => m.id)}
          busy={saving}
          readOnly={!canWrite || lockedForMe(membersOf.group)}
          t={t}
          onSave={(ids) => void saveMembers(ids)}
          onClose={() => !saving && setMembersOf(null)}
        />
      )}

      {rulesOf && (
        <GroupRulesDialog
          groupName={rulesOf.name}
          catalog={catalog}
          initialRules={rulesFrom(rulesOf.rules)}
          busy={saving}
          readOnly={!canWrite || lockedForMe(rulesOf)}
          t={t}
          onSave={(rules) => void saveRules(rules)}
          onClose={() => !saving && setRulesOf(null)}
        />
      )}

      {deleteGroup && (
        <DeleteDialog
          name={deleteGroup.name}
          busy={saving}
          ns={`${k}.delete`}
          t={t}
          onConfirm={() => void removeGroup()}
          onClose={() => !saving && setDeleteGroup(null)}
        />
      )}
      {reviewOpen && (
        <AccessReviewDialog
          conflicts={conflicts}
          overrides={overrides}
          catalog={catalog}
          // Open on the kind that needs a look: conflicts first, they block users.
          initialTab={conflicts.length > 0 || overrides.length === 0 ? "conflicts" : "overrides"}
          t={t}
          onClose={() => setReviewOpen(false)}
          onOpenUser={onOpenUser}
        />
      )}
    </section>
  );
}
