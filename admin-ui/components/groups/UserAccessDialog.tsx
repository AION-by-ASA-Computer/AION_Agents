"use client";

/**
 * "Access" dialog of the Users page. Users have no personal rules: they
 * inherit everything from their groups. The dialog shows
 * - the user's groups, editable as chips (at least one group), or a single
 *   line for super-admins, who are in no group and have full access;
 * - the effective access per tab (Profili · Skill · MCP · Autorizzazioni),
 *   read-only: every object some group allows ("Concesso da …", green) or
 *   denies ("Vietato da …", red). Objects no group mentions are not usable
 *   and are only counted. "Autorizzazioni" is the same two-column table as
 *   the rule editor (`AuthzTable`: Pannello admin / Chat), one outcome per cell.
 * Changing the user's groups needs the "groups" permission (Phase 6): without
 * it the dialog is read-only.
 *
 * Self-contained: on open it loads `GET /admin/users/{id}/effective-access`
 * (groups included); on save it writes `PUT /admin/users/{id}/groups`, then
 * reloads the effective view and calls `onSaved` (the page refreshes its list).
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { Loader2, ShieldCheck, UserRoundCog } from "lucide-react";
import { apiBase } from "@/lib/api";
import { apiFetch } from "@/lib/api/headers";
import { cn } from "@/lib/cn";
import { Dialog } from "@/components/profiles/Dialog";
import { ghostBtn, solidBtn } from "@/components/ui/classes";
import { GroupPicker } from "./GroupPicker";
import { CountBadges, StateTile, TabBar } from "./RulesTabs";
import { STATE_ICON, TYPE_ICON } from "./icons";
import { AuthzIntro, AuthzTable, authzSections, type AuthzType } from "./AuthzTable";
import { ensureOk, groupErrorMessage, k, optionsFor, TABS, type Catalog, type EffectiveAccessResponse, type EffectiveItem, type Group, type ResourceType, type T } from "./shared";

type LoadState = "loading" | "ready" | "error";

/**
 * @param groups   every group of the tenant (`GET /admin/groups`)
 * @param catalog  names of the objects (`GET /admin/access/catalog`)
 * @param readOnly the caller lacks the "groups" permission: groups are only shown
 */
export function UserAccessDialog({
  userId,
  userName,
  groups,
  catalog,
  readOnly = false,
  t,
  onSaved,
  onError,
  onClose,
}: {
  userId: string;
  userName: string;
  groups: Group[];
  catalog: Catalog;
  readOnly?: boolean;
  t: T;
  onSaved: () => void;
  onError: (message: string) => void;
  onClose: () => void;
}) {
  const [state, setState] = useState<LoadState>("loading");
  const [busy, setBusy] = useState(false);
  const [data, setData] = useState<EffectiveAccessResponse | null>(null);
  const [groupIds, setGroupIds] = useState<string[]>([]);
  const [activeTab, setActiveTab] = useState<string>(TABS[0].id);
  // Latest error callback without re-running the load effect when the parent
  // passes a new inline function on every render.
  const onErrorRef = useRef(onError);
  useEffect(() => {
    onErrorRef.current = onError;
  }, [onError]);

  const base = `${apiBase()}/admin/users/${encodeURIComponent(userId)}`;

  /** Fetches groups + effective access (no state change, so the effect can apply it). */
  const fetchAccess = useCallback(async (): Promise<EffectiveAccessResponse> => {
    const res = await apiFetch(`${base}/effective-access`);
    await ensureOk(res);
    return res.json();
  }, [base]);

  /** Shows a loaded view and resets the group selection to the saved one. */
  const apply = (d: EffectiveAccessResponse) => {
    setData(d);
    setGroupIds((d.groups || []).map((g) => g.id));
  };

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const d = await fetchAccess();
        if (cancelled) return;
        setData(d);
        setGroupIds((d.groups || []).map((g) => g.id));
        setState("ready");
      } catch (err) {
        if (cancelled) return;
        setState("error");
        onErrorRef.current(err instanceof Error ? err.message : String(err));
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [fetchAccess]);

  const savedIds = (data?.groups || []).map((g) => g.id);
  const dirty = groupIds.length !== savedIds.length || groupIds.some((id) => !savedIds.includes(id));

  const save = async () => {
    setBusy(true);
    try {
      const res = await apiFetch(`${base}/groups`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ group_ids: groupIds }),
      });
      await ensureOk(res);
      apply(await fetchAccess());
      onSaved();
    } catch (err) {
      onError(groupErrorMessage(t, err) ?? (err instanceof Error ? err.message : String(err)));
    } finally {
      setBusy(false);
    }
  };

  /** Allowed / denied counts of a tab from the effective items. */
  const tabCounts = (tab: (typeof TABS)[number]) => {
    let allow = 0;
    let deny = 0;
    for (const rt of tab.types) {
      for (const it of data?.access[rt]?.items ?? []) {
        if (it.state === "denied") deny++;
        else allow++;
      }
    }
    return { allow, deny };
  };
  const active = TABS.find((x) => x.id === activeTab) ?? TABS[0];

  return (
    <Dialog
      title={t(`${k}.access.title`, { name: userName })}
      closeLabel={t(`${k}.access.close`)}
      onClose={onClose}
      className="max-w-4xl"
      icon={<UserRoundCog />}
      // Fixed height only when the long effective-access view is shown (not while loading or for super-admins).
      fill={state === "ready" && !!data && !data.superadmin}
    >
      {state === "loading" && (
        <div className="flex items-center justify-center gap-2 py-12 text-sm text-muted-foreground" role="status">
          <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
          {t(`${k}.access.loading`)}
        </div>
      )}
      {state === "error" && <p className="py-12 text-center text-sm text-destructive">{t(`${k}.access.load_failed`)}</p>}
      {state === "ready" && data && (
        <div className="flex min-h-0 flex-1 flex-col gap-5">
          {data.superadmin ? (
            <p className="flex items-center gap-3 rounded-2xl border border-success/25 bg-success/[0.06] px-4 py-3 text-sm">
              <span aria-hidden className="grid h-8 w-8 shrink-0 place-items-center rounded-xl bg-success/12 text-success ring-1 ring-inset ring-success/25">
                <ShieldCheck className="h-4 w-4" />
              </span>
              {t(`${k}.access.superadmin`)}
            </p>
          ) : (
            <>
              <section className="flex shrink-0 flex-col gap-2">
                <h3 id="access-groups-title" className="text-sm font-semibold">
                  {t(`${k}.access.groups`)}
                </h3>
                <GroupPicker groups={groups} value={groupIds} onChange={setGroupIds} invalid={groupIds.length === 0} disabled={readOnly} labelledBy="access-groups-title" t={t} />
                {groupIds.length === 0 && <p className="text-xs text-destructive">{t(`${k}.errors.group_pick`)}</p>}
              </section>

              {/* Only the tab panel scrolls inside the fixed-height dialog. */}
              <section className="flex min-h-0 flex-1 flex-col gap-3">
                <h3 className="text-sm font-semibold">
                  {t(`${k}.access.effective`)}
                  {dirty && <span className="ml-2 text-xs font-normal text-warning">{t(`${k}.access.unsaved`)}</span>}
                </h3>
                <TabBar active={active.id} onSelect={setActiveTab} counts={tabCounts} idPrefix="access" t={t} />
                <div id="access-panel" role="tabpanel" aria-labelledby={`access-tab-${active.id}`} className="flex min-h-0 flex-1 flex-col gap-5 overflow-y-auto overscroll-contain">
                  {active.id === "authz" ? (
                    <EffectiveAuthz data={data} catalog={catalog} t={t} />
                  ) : (
                    active.types.map((rt) => <EffectiveSection key={rt} rt={rt} items={data.access[rt]?.items ?? []} catalog={catalog} showTitle={active.types.length > 1} t={t} />)
                  )}
                </div>
              </section>
            </>
          )}

          <div className={cn("flex shrink-0 justify-end gap-2", !data.superadmin && "-mx-6 -mb-2 border-t border-border/60 px-6 pt-4")}>
            <button type="button" className={ghostBtn} onClick={onClose}>
              {t(`${k}.access.close`)}
            </button>
            {!data.superadmin && !readOnly && (
              <button type="button" className={solidBtn} disabled={busy || !dirty || groupIds.length === 0} onClick={() => void save()}>
                {busy && <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />}
                {busy ? t(`${k}.access.saving`) : t(`${k}.access.save`)}
              </button>
            )}
          </div>
        </div>
      )}
    </Dialog>
  );
}

/**
 * Effective access of one resource type: allowed objects (green) first, then
 * denied ones (red), each with the groups behind it, and how many objects of
 * the catalogue no group grants.
 */
function EffectiveSection({ rt, items, catalog, showTitle, t }: { rt: ResourceType; items: EffectiveItem[]; catalog: Catalog; showTitle: boolean; t: T }) {
  const names = new Map(optionsFor(catalog, rt, t).map((o) => [o.id, o.name]));
  const sorted = [...items].sort((a, b) => Number(a.state === "denied") - Number(b.state === "denied") || (names.get(a.id) || a.id).localeCompare(names.get(b.id) || b.id));
  const allowed = items.filter((i) => i.state === "allowed").length;
  const denied = items.length - allowed;
  // Catalogue objects that no group allows: the user cannot use them.
  const notGranted = Math.max(0, catalog[rt].length - allowed);
  const Icon = TYPE_ICON[rt];

  return (
    <section className="flex flex-col gap-2">
      {showTitle && (
        <h4 className="flex items-center gap-2 px-1 text-sm font-semibold">
          <Icon className="h-4 w-4 text-muted-foreground" aria-hidden />
          {t(`${k}.types.${rt}.title`)}
          <CountBadges allow={allowed} deny={denied} t={t} />
        </h4>
      )}
      {sorted.length === 0 ? (
        <p className="rounded-2xl border border-dashed border-border/70 px-4 py-6 text-center text-sm text-muted-foreground">{t(`${k}.access.nothing`)}</p>
      ) : (
        <ul className="divide-y divide-border/50 overflow-hidden rounded-2xl border border-border/70 bg-card">
          {sorted.map((it) => {
            const deny = it.state === "denied";
            return (
              <li key={it.id} className={cn("flex flex-col gap-2 px-4 py-3 sm:flex-row sm:items-center sm:justify-between", deny ? "bg-destructive/[0.05]" : "bg-success/[0.05]")}>
                <span className="flex min-w-0 items-center gap-3">
                  <StateTile icon={Icon} state={deny ? "deny" : "allow"} />
                  <span className="min-w-0 truncate text-sm font-medium text-foreground">{names.get(it.id) || it.id}</span>
                </span>
                <OutcomeChip item={it} t={t} />
              </li>
            );
          })}
        </ul>
      )}
      {notGranted > 0 && (
        <p className="px-1 text-xs text-muted-foreground">
          {t(`${k}.access.not_granted_${notGranted === 1 ? "one" : "other"}`, {
            count: notGranted,
          })}
        </p>
      )}
    </section>
  );
}

/**
 * Effective "Autorizzazioni" of the user: the table of the rule editor, read
 * only, each cell showing Concesso / Vietato with the groups behind it (or
 * "Non concesso" when no group mentions it).
 */
function EffectiveAuthz({ data, catalog, t }: { data: EffectiveAccessResponse; catalog: Catalog; t: T }) {
  const byType = (rt: AuthzType) => new Map((data.access[rt]?.items ?? []).map((it) => [it.id, it]));
  const items = {
    admin_section: byType("admin_section"),
    chat_feature: byType("chat_feature"),
  };
  return (
    <div className="flex flex-col gap-3">
      <AuthzIntro t={t} />
      <AuthzTable
        sections={authzSections(catalog, t)}
        t={t}
        renderCell={(rt, cell) => {
          const it = items[rt].get(cell.id);
          if (!it)
            return (
              <span className="inline-flex h-9 items-center gap-1.5 text-sm text-muted-foreground">
                <STATE_ICON.none className="h-3.5 w-3.5" aria-hidden />
                {t(`${k}.access.not_granted_cell`)}
              </span>
            );
          return <OutcomeChip item={it} block t={t} />;
        }}
      />
    </div>
  );
}

/**
 * Outcome of one object for the user: Concesso / Vietato with its icon and the
 * groups behind it, in the state colour of the rule editor.
 *
 * @param block full-width two-line variant used in the "Autorizzazioni" table cells
 */
function OutcomeChip({ item, block = false, t }: { item: EffectiveItem; block?: boolean; t: T }) {
  const deny = item.state === "denied";
  const Icon = STATE_ICON[deny ? "deny" : "allow"];
  const by = deny ? t(`${k}.access.denied_by`, { groups: item.denied_by.join(", ") }) : t(`${k}.access.allowed_by`, { groups: item.allowed_by.join(", ") });
  return (
    <span
      className={cn(
        "rounded-xl ring-1 ring-inset",
        deny ? "bg-destructive/[0.08] text-destructive ring-destructive/25" : "bg-success/[0.08] text-success ring-success/25",
        block ? "flex items-start gap-2 px-2.5 py-1.5" : "inline-flex shrink-0 items-center gap-1.5 self-start px-2.5 py-1 text-xs font-medium sm:self-auto",
      )}
    >
      <Icon className={cn("shrink-0", block ? "mt-0.5 h-3.5 w-3.5" : "h-3 w-3")} strokeWidth={2.5} aria-hidden />
      {block ? (
        <span className="flex min-w-0 flex-col">
          <span className="text-sm font-semibold">{t(`${k}.state.${deny ? "deny" : "allow"}`)}</span>
          <span className="text-[11px] leading-snug opacity-90">{by}</span>
        </span>
      ) : (
        by
      )}
    </span>
  );
}
