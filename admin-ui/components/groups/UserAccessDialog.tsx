"use client";

/**
 * "Access" dialog of the Users page: the groups of one user and their
 * **personal permissions**, which win over the groups.
 *
 * - Groups: toggle chips (optional: a user may be in no group). Super-admins
 *   and service accounts get a single explanatory line instead, because rules
 *   never apply to them.
 * - Permissions, per tab (Agenti · Plugin · Autorizzazioni): every
 *   object of the catalogue with a Vietato | Eredita | Concesso control for
 *   the personal rule, the outcome of the groups under the name ("Concesso da
 *   Vendite") and the resulting state as the row tint. When the personal rule
 *   reverses the groups, the group outcome is struck through and a
 *   "Sovrascrive i gruppi" tag marks the row, so exceptions are never silent.
 *   The outcome is recomputed live while editing (`effectiveState`, same rule
 *   as the backend `combine_rules`).
 * Without the "groups" permission, or on the caller's own account, the dialog
 * is read-only (the backend refuses those writes anyway).
 *
 * Self-contained: on open it loads `GET /admin/users/{id}/effective-access`;
 * on save it writes `PUT /admin/users/{id}/groups` and/or
 * `PUT /admin/users/{id}/rules` (only what changed), reloads the view and
 * calls `onSaved` (the page refreshes its list).
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Bot, ListFilter, Loader2, Replace, ShieldCheck, UserRound, UserRoundCog } from "lucide-react";
import { apiBase } from "@/lib/api";
import { apiFetch } from "@/lib/api/headers";
import { cn } from "@/lib/cn";
import { Dialog } from "@/components/profiles/Dialog";
import { SearchField } from "@/components/ui/SearchField";
import { Tag } from "@/components/ui/Tag";
import { ghostBtn, solidBtn } from "@/components/ui/classes";
import { GroupPicker } from "./GroupPicker";
import { EmptyNote, MixedNote, StateControl, StateTile, TabBar } from "./RulesTabs";
import { STATE_ICON, TYPE_ICON } from "./icons";
import { AuthzIntro, AuthzTable, authzSections, type AuthzType } from "./AuthzTable";
import {
  effectiveState,
  ensureOk,
  groupErrorMessage,
  isOverride,
  k,
  optionsFor,
  RESOURCE_TYPES,
  rulesPayload,
  ruleView,
  TABS,
  withRule,
  type Catalog,
  type EffectiveAccessResponse,
  type EffectiveItem,
  type Group,
  type GroupRules,
  type GroupsState,
  type ResourceOption,
  type ResourceType,
  type RuleState,
  type T,
} from "./shared";

type LoadState = "loading" | "ready" | "error";

/** Group outcome of one object: what the groups alone decide and which groups. */
interface GroupOutcome {
  state: GroupsState;
  allowedBy: string[];
  deniedBy: string[];
}

const NO_GROUPS: GroupOutcome = { state: "none", allowedBy: [], deniedBy: [] };

/** Personal rules of the loaded view as editable states (absent id = "Eredita"). */
function personalFrom(d: EffectiveAccessResponse): GroupRules {
  const out = {} as GroupRules;
  for (const rt of RESOURCE_TYPES) {
    const states: Record<string, "allow" | "deny"> = {};
    for (const it of d.access[rt]?.items ?? []) if (it.personal) states[it.id] = it.personal;
    out[rt] = states;
  }
  return out;
}

/** Group outcomes of the loaded view, per type and id. */
function outcomesFrom(d: EffectiveAccessResponse): Record<ResourceType, Map<string, GroupOutcome>> {
  const out = {} as Record<ResourceType, Map<string, GroupOutcome>>;
  for (const rt of RESOURCE_TYPES) {
    out[rt] = new Map(
      (d.access[rt]?.items ?? []).map((it: EffectiveItem) => [
        it.id,
        {
          state: it.groups_state ?? (it.denied_by.length ? "denied" : it.allowed_by.length ? "allowed" : "none"),
          allowedBy: it.allowed_by,
          deniedBy: it.denied_by,
        },
      ]),
    );
  }
  return out;
}

const sameRules = (a: Record<string, string>, b: Record<string, string>) => {
  const ka = Object.keys(a);
  return ka.length === Object.keys(b).length && ka.every((id) => a[id] === b[id]);
};

/**
 * @param groups   every group of the tenant (`GET /admin/groups`)
 * @param catalog  names of the objects (`GET /admin/access/catalog`)
 * @param readOnly the caller lacks the "groups" permission or this is their own
 *                 account: groups and personal rules are only shown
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
  const [personal, setPersonal] = useState<GroupRules | null>(null);
  const [activeTab, setActiveTab] = useState<string>(TABS[0].id);
  const [query, setQuery] = useState("");
  const [onlySet, setOnlySet] = useState(false);
  // Latest error callback without re-running the load effect when the parent
  // passes a new inline function on every render.
  const onErrorRef = useRef(onError);
  useEffect(() => {
    onErrorRef.current = onError;
  }, [onError]);

  const base = `${apiBase()}/admin/users/${encodeURIComponent(userId)}`;

  /** Fetches groups + personal rules + group outcomes (no state change, so the effect can apply it). */
  const fetchAccess = useCallback(async (): Promise<EffectiveAccessResponse> => {
    const res = await apiFetch(`${base}/effective-access`);
    await ensureOk(res);
    return res.json();
  }, [base]);

  /** Shows a loaded view and resets the edits to the saved state. */
  const apply = (d: EffectiveAccessResponse) => {
    setData(d);
    setGroupIds((d.groups || []).map((g) => g.id));
    setPersonal(personalFrom(d));
  };

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const d = await fetchAccess();
        if (cancelled) return;
        setData(d);
        setGroupIds((d.groups || []).map((g) => g.id));
        setPersonal(personalFrom(d));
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

  const saved = useMemo(() => (data ? personalFrom(data) : null), [data]);
  const outcomes = useMemo(() => (data ? outcomesFrom(data) : null), [data]);
  const savedIds = (data?.groups || []).map((g) => g.id);
  const groupsDirty = groupIds.length !== savedIds.length || groupIds.some((id) => !savedIds.includes(id));
  const editedTypes = personal && saved ? RESOURCE_TYPES.filter((rt) => !sameRules(personal[rt], saved[rt])) : [];
  const dirty = groupsDirty || editedTypes.length > 0;
  const noRules = !!data && (data.superadmin || !!data.service_account);

  const setRule = (rt: ResourceType, id: string, s: RuleState) => setPersonal((prev) => prev && withRule(prev, rt, [id], s, catalog).rules);

  const save = async () => {
    if (!personal) return;
    setBusy(true);
    try {
      if (groupsDirty) {
        const res = await apiFetch(`${base}/groups`, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ group_ids: groupIds }),
        });
        await ensureOk(res);
      }
      if (editedTypes.length) {
        const res = await apiFetch(`${base}/rules`, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ rules: rulesPayload(personal, editedTypes, catalog) }),
        });
        await ensureOk(res);
      }
      apply(await fetchAccess());
      onSaved();
    } catch (err) {
      onError(groupErrorMessage(t, err) ?? (err instanceof Error ? err.message : String(err)));
    } finally {
      setBusy(false);
    }
  };

  /** Resulting state of one object: personal rule first, else the groups. */
  const view = (rt: ResourceType, id: string) => {
    const option = catalog[rt].find((o) => o.id === id) ?? { id, name: id };
    const { state: p, mixed } = personal ? ruleView(personal, rt, option) : { state: "none" as const, mixed: false };
    const g = outcomes?.[rt].get(id) ?? NO_GROUPS;
    return { p, mixed, g, eff: effectiveState(p, g.state), over: isOverride(p, g.state) };
  };

  /** Usable (green) / denied (red) counts of a tab, as the user would get them. */
  const tabCounts = (tab: (typeof TABS)[number]) => {
    let allow = 0;
    let deny = 0;
    for (const rt of tab.types)
      for (const o of optionsFor(catalog, rt, t)) {
        const e = view(rt, o.id).eff;
        if (e === "allow") allow++;
        else if (e === "deny") deny++;
      }
    return { allow, deny };
  };
  /** An object "is set" when a personal rule or a group rule mentions it. */
  const isSet = (rt: ResourceType, id: string) => {
    const v = view(rt, id);
    return v.p !== "none" || v.mixed || v.g.state !== "none";
  };

  const active = TABS.find((x) => x.id === activeTab) ?? TABS[0];
  const selectTab = (id: string) => {
    setActiveTab(id);
    setQuery("");
    setOnlySet(false);
  };

  return (
    <Dialog
      title={t(`${k}.access.title`, { name: userName })}
      closeLabel={t(`${k}.access.close`)}
      onClose={onClose}
      className="max-w-4xl"
      icon={<UserRoundCog />}
      // Fixed height only for the long editor (not while loading or for accounts without rules).
      fill={state === "ready" && !!data && !noRules}
    >
      {state === "loading" && (
        <div className="flex items-center justify-center gap-2 py-12 text-sm text-muted-foreground" role="status">
          <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
          {t(`${k}.access.loading`)}
        </div>
      )}
      {state === "error" && <p className="py-12 text-center text-sm text-destructive">{t(`${k}.access.load_failed`)}</p>}
      {state === "ready" && data && personal && (
        <div className="flex min-h-0 flex-1 flex-col gap-5">
          {noRules ? (
            <p className="flex items-center gap-3 rounded-2xl border border-success/25 bg-success/[0.06] px-4 py-3 text-sm">
              <span aria-hidden className="grid h-8 w-8 shrink-0 place-items-center rounded-xl bg-success/12 text-success ring-1 ring-inset ring-success/25">
                {data.superadmin ? <ShieldCheck className="h-4 w-4" /> : <Bot className="h-4 w-4" />}
              </span>
              {t(`${k}.access.${data.superadmin ? "superadmin" : "service_account"}`)}
            </p>
          ) : (
            <>
              <section className="flex shrink-0 flex-col gap-2">
                <h3 id="access-groups-title" className="text-sm font-semibold">
                  {t(`${k}.access.groups`)}
                </h3>
                <GroupPicker groups={groups} value={groupIds} onChange={setGroupIds} disabled={readOnly} labelledBy="access-groups-title" t={t} />
                {groupIds.length === 0 && <p className="text-xs text-muted-foreground">{t(`${k}.access.no_groups`)}</p>}
              </section>

              {/* Only the tab panel scrolls inside the fixed-height dialog. */}
              <section className="flex min-h-0 flex-1 flex-col gap-3">
                <div className="flex flex-col gap-0.5">
                  <h3 className="text-sm font-semibold">
                    {t(`${k}.access.permissions`)}
                    {groupsDirty && <span className="ml-2 text-xs font-normal text-warning">{t(`${k}.access.groups_unsaved`)}</span>}
                  </h3>
                  <p className="max-w-[80ch] text-xs text-muted-foreground">{t(`${k}.access.permissions_hint`)}</p>
                </div>
                <TabBar active={active.id} onSelect={selectTab} counts={tabCounts} idPrefix="access" t={t} />
                <div className="flex shrink-0 flex-wrap items-center gap-2">
                  <div className="min-w-[12rem] flex-1">
                    <SearchField value={query} onChange={setQuery} placeholder={t(`${k}.editor.search`)} />
                  </div>
                  <button
                    type="button"
                    aria-pressed={onlySet}
                    onClick={() => setOnlySet((v) => !v)}
                    className={cn(
                      "focus-ring inline-flex h-10 items-center gap-1.5 rounded-xl border px-3 text-xs font-medium transition-colors duration-200",
                      onlySet ? "border-foreground bg-foreground text-background" : "border-border bg-card text-muted-foreground hover:border-foreground/25 hover:text-foreground",
                    )}
                  >
                    <ListFilter className="h-3.5 w-3.5" aria-hidden />
                    {t(`${k}.editor.only_set`)}
                  </button>
                </div>
                <div id="access-panel" role="tabpanel" aria-labelledby={`access-tab-${active.id}`} className="flex min-h-0 flex-1 flex-col gap-5 overflow-y-auto overscroll-contain">
                  {active.id === "authz" ? (
                    <PersonalAuthz catalog={catalog} query={query} onlySet={onlySet} isSet={isSet} view={view} onSet={setRule} readOnly={readOnly} t={t} />
                  ) : (
                    active.types.map((rt) => {
                      const q = query.trim().toLowerCase();
                      const options = optionsFor(catalog, rt, t);
                      // Native tools outside every plugin: usually none.
                      if (rt === "native_tool_group" && options.length === 0) return null;
                      const rows = options.filter((o) => (!onlySet || isSet(rt, o.id)) && (!q || [o.id, o.name, o.description].some((v) => (v || "").toLowerCase().includes(q))));
                      return <PersonalSection key={rt} rt={rt} rows={rows} total={options.length} showTitle={active.types.length > 1} view={view} onSet={setRule} readOnly={readOnly} t={t} />;
                    })
                  )}
                </div>
              </section>
            </>
          )}

          <div className={cn("flex shrink-0 items-center justify-end gap-2", !noRules && "-mx-6 -mb-2 border-t border-border/60 px-6 pt-4")}>
            {dirty && !readOnly && <span className="mr-auto text-xs text-warning">{t(`${k}.access.unsaved`)}</span>}
            <button type="button" className={ghostBtn} onClick={onClose}>
              {t(`${k}.access.close`)}
            </button>
            {!noRules && !readOnly && (
              <button type="button" className={solidBtn} disabled={busy || !dirty} onClick={() => void save()}>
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

type ViewFn = (rt: ResourceType, id: string) => { p: RuleState; mixed: boolean; g: GroupOutcome; eff: RuleState; over: boolean };

/** One resource type of a list tab: a row per catalogue object (after search / filter). */
function PersonalSection({
  rt,
  rows,
  total,
  showTitle,
  view,
  onSet,
  readOnly,
  t,
}: {
  rt: ResourceType;
  rows: ResourceOption[];
  total: number;
  showTitle: boolean;
  view: ViewFn;
  onSet: (rt: ResourceType, id: string, s: RuleState) => void;
  readOnly: boolean;
  t: T;
}) {
  const Icon = TYPE_ICON[rt];
  return (
    <section className="flex flex-col gap-2">
      {showTitle && (
        <h4 className="flex items-center gap-2 px-1 text-sm font-semibold">
          <Icon className="h-4 w-4 text-muted-foreground" aria-hidden />
          {t(`${k}.types.${rt}.title`)}
        </h4>
      )}
      {total === 0 ? (
        <EmptyNote text={t(`${k}.editor.empty`)} />
      ) : rows.length === 0 ? (
        <EmptyNote text={t(`${k}.editor.no_match`)} />
      ) : (
        <ul className="divide-y divide-border/50 overflow-hidden rounded-2xl border border-border/70 bg-card">
          {rows.map((o) => {
            const v = view(rt, o.id);
            return (
              <li
                key={o.id}
                className={cn(
                  "flex flex-col gap-3 px-4 py-3 transition-colors duration-300 sm:flex-row sm:items-center sm:justify-between",
                  v.eff === "deny" && "bg-destructive/[0.05]",
                  v.eff === "allow" && "bg-success/[0.05]",
                  v.eff === "none" && "hover:bg-secondary/40",
                )}
              >
                <span className="flex min-w-0 items-center gap-3">
                  <StateTile icon={Icon} state={v.eff} />
                  <span className="min-w-0">
                    <span className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
                      <span className="truncate text-sm font-medium text-foreground">{o.name}</span>
                      <RuleSourceTag p={v.p} over={v.over} t={t} />
                    </span>
                    <GroupOutcomeLine outcome={v.g} struck={v.over} t={t} />
                    {v.mixed && <MixedNote t={t} />}
                  </span>
                </span>
                <StateControl value={v.p} onChange={(s) => onSet(rt, o.id, s)} label={o.name} disabled={readOnly} inherit className="sm:w-[16.5rem]" t={t} />
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}

/**
 * "Autorizzazioni" tab: the two-column table of the rule editor, each cell
 * the personal control with the group outcome under it.
 */
function PersonalAuthz({
  catalog,
  query,
  onlySet,
  isSet,
  view,
  onSet,
  readOnly,
  t,
}: {
  catalog: Catalog;
  query: string;
  onlySet: boolean;
  isSet: (rt: ResourceType, id: string) => boolean;
  view: ViewFn;
  onSet: (rt: ResourceType, id: string, s: RuleState) => void;
  readOnly: boolean;
  t: T;
}) {
  // Rows of older permissions appear only while they have a rule.
  const sections = authzSections(catalog, t, query, (r) => !(onlySet || r.legacy) || !!((r.admin && isSet("admin_section", r.admin.id)) || (r.chat && isSet("chat_feature", r.chat.id))));
  if (sections.length === 0) return <EmptyNote text={t(`${k}.editor.no_match`)} />;
  return (
    <div className="flex flex-col gap-3">
      <AuthzIntro t={t} />
      <AuthzTable
        sections={sections}
        t={t}
        renderCell={(rt: AuthzType, cell, rowName) => {
          const v = view(rt, cell.id);
          return (
            <span className="flex w-full flex-col gap-1.5">
              <StateControl
                value={v.p}
                onChange={(s) => onSet(rt, cell.id, s)}
                label={`${rowName} · ${t(`${k}.authz.${rt === "admin_section" ? "col_admin" : "col_chat"}`)}`}
                disabled={readOnly}
                inherit
                t={t}
              />
              <span className="flex flex-wrap items-center gap-x-2 gap-y-1 px-0.5">
                <GroupOutcomeLine outcome={v.g} struck={v.over} t={t} />
                <RuleSourceTag p={v.p} over={v.over} t={t} />
              </span>
            </span>
          );
        }}
      />
    </div>
  );
}

/**
 * What the groups alone decide, under the object's name: "Concesso da
 * Vendite", "Concesso in parte da Vendite" (plugins with older rules on single
 * parts), "Vietato da Stagisti" or "Nessun gruppo lo concede". Struck
 * through when a personal rule reverses it, so the override reads as a
 * correction of something visible rather than a silent change.
 */
function GroupOutcomeLine({ outcome, struck, t }: { outcome: GroupOutcome; struck: boolean; t: T }) {
  const tone = outcome.state === "allowed" ? "allow" : outcome.state === "denied" ? "deny" : "none";
  const Icon = STATE_ICON[tone];
  const text =
    outcome.state === "allowed"
      ? t(`${k}.access.allowed_by`, { groups: outcome.allowedBy.join(", ") })
      : outcome.state === "denied"
        ? t(`${k}.access.denied_by`, { groups: outcome.deniedBy.join(", ") })
        : outcome.state === "partial"
          ? t(`${k}.access.partial_by`, { groups: outcome.allowedBy.join(", ") })
          : t(`${k}.access.groups_none`);
  return (
    <span
      className={cn(
        "mt-0.5 flex min-w-0 items-center gap-1 text-xs leading-snug",
        struck ? "text-muted-foreground line-through decoration-muted-foreground/70" : tone === "allow" ? "text-success" : tone === "deny" ? "text-destructive" : "text-muted-foreground",
      )}
    >
      <Icon className="h-3 w-3 shrink-0" strokeWidth={2.5} aria-hidden />
      <span className="truncate">{text}</span>
    </span>
  );
}

/**
 * Marker of a personal rule: "Sovrascrive i gruppi" (warning tone, it is an
 * exception the admin should notice) when it reverses the groups, a quiet
 * "Personale" when it only confirms or adds to them; nothing when inherited.
 */
function RuleSourceTag({ p, over, t }: { p: RuleState; over: boolean; t: T }) {
  if (p === "none") return null;
  return over ? (
    <Tag tone="warning" icon={Replace} title={t(`${k}.access.override_hint`)}>
      {t(`${k}.access.override`)}
    </Tag>
  ) : (
    <Tag tone="role" icon={UserRound} title={t(`${k}.access.personal_hint`)}>
      {t(`${k}.access.personal`)}
    </Tag>
  );
}
