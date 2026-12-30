"use client";

/**
 * Rule editor of a user group (Agenti · Plugin · Autorizzazioni), used
 * by `GroupRulesDialog`, plus the small building blocks it shares with the
 * read-only effective-access view of `UserAccessDialog` (`TabBar`,
 * `CountBadges`, `StateControl`, `StateTile`, `EmptyNote`).
 *
 * Every list tab shows every object of the catalogue; each row has a 3-state
 * control Vietato | Nessuno | Concesso (deny always wins over allow in other
 * groups, see `shared.ts`). The "Plugin" tab shows two sections (plugins and
 * native tools). The "Autorizzazioni" tab is a table (`AuthzTable`) with one
 * row per resource and two columns, "Pannello admin" (`admin_section`) and
 * "Chat" (`chat_feature`), each cell the same 3-state control. A search box,
 * a "Solo impostati" filter and bulk actions on the visible rows (Concedi
 * tutti / Vieta tutti / Azzera; per column in "Autorizzazioni") help with
 * long lists such as plugins. Controlled component: the parent owns the rules.
 *
 * Visual language: state colours are semantic only (success = Concesso,
 * destructive = Vietato, neutral = Nessuno); selection (active tab, active
 * filter) uses the foreground colour, never the brand red, so red always
 * means "denied" in this editor.
 */

import { useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { ListFilter, SearchX, type LucideIcon } from "lucide-react";
import { cn } from "@/lib/cn";
import { SearchField } from "@/components/ui/SearchField";
import { AuthzIntro, AuthzTable, authzSections, columnIds, type AuthzType } from "./AuthzTable";
import { STATE_ICON, TAB_ICON, TYPE_ICON } from "./icons";
import { k, optionsFor, ruleView, TABS, type Catalog, type GroupRules, type ResourceOption, type ResourceType, type RuleState, type T } from "./shared";

/** Order of the segments: the negative state on the left, the positive on the right. */
const STATES: RuleState[] = ["deny", "none", "allow"];

/** Allowed (green) / denied (red) counters, shown in tab labels and section titles. */
export function CountBadges({ allow, deny, t }: { allow: number; deny: number; t: T }) {
  if (!allow && !deny) return null;
  return (
    <span className="inline-flex items-center gap-1">
      {allow > 0 && (
        <span
          title={t(`${k}.editor.allowed_count`, { count: allow })}
          className="inline-flex items-center gap-1 rounded-full bg-success/12 px-1.5 py-px text-[11px] font-semibold tabular-nums text-success"
        >
          <span aria-hidden className="h-1.5 w-1.5 rounded-full bg-current" />
          {allow}
        </span>
      )}
      {deny > 0 && (
        <span
          title={t(`${k}.editor.denied_count`, { count: deny })}
          className="inline-flex items-center gap-1 rounded-full bg-destructive/10 px-1.5 py-px text-[11px] font-semibold tabular-nums text-destructive"
        >
          <span aria-hidden className="h-1.5 w-1.5 rounded-full bg-current" />
          {deny}
        </span>
      )}
    </span>
  );
}

/**
 * Tab strip of the rules / effective-access views, with an indicator that
 * glides to the active tab (measured after layout, so it follows labels and
 * badges of any width and any locale).
 *
 * @param counts allowed / denied counters of a tab (badges next to the label)
 * @param idPrefix keeps tab ids unique when two strips are on the page
 */
export function TabBar({
  active,
  onSelect,
  counts,
  idPrefix,
  t,
}: {
  active: string;
  onSelect: (id: string) => void;
  counts: (tab: (typeof TABS)[number]) => { allow: number; deny: number };
  idPrefix: string;
  t: T;
}) {
  const listRef = useRef<HTMLDivElement>(null);
  const barRef = useRef<HTMLSpanElement>(null);

  // Move the indicator under the active tab after every render (badges can change its width).
  // Written straight to the DOM: no state, so no extra render per move.
  useLayoutEffect(() => {
    const tab = listRef.current?.querySelector<HTMLElement>(`[data-tab="${active}"]`);
    const bar = barRef.current;
    if (!tab || !bar) return;
    bar.style.width = `${tab.offsetWidth - 16}px`;
    bar.style.transform = `translateX(${tab.offsetLeft + 8}px)`;
    bar.style.opacity = "1";
  });

  /** Arrow keys move between tabs (WAI-ARIA tabs pattern). */
  const onKey = (e: KeyboardEvent<HTMLDivElement>) => {
    if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
    e.preventDefault();
    const i = TABS.findIndex((x) => x.id === active);
    const next = TABS[(i + (e.key === "ArrowRight" ? 1 : TABS.length - 1)) % TABS.length];
    onSelect(next.id);
    listRef.current?.querySelector<HTMLElement>(`[data-tab="${next.id}"]`)?.focus();
  };

  return (
    <div ref={listRef} role="tablist" aria-label={t(`${k}.editor.tabs_aria`)} onKeyDown={onKey} className="no-scrollbar relative flex shrink-0 gap-1 overflow-x-auto border-b border-border/60">
      {TABS.map((tab) => {
        const on = active === tab.id;
        const c = counts(tab);
        const Icon = TAB_ICON[tab.id];
        return (
          <button
            key={tab.id}
            type="button"
            role="tab"
            data-tab={tab.id}
            id={`${idPrefix}-tab-${tab.id}`}
            aria-selected={on}
            aria-controls={`${idPrefix}-panel`}
            tabIndex={on ? 0 : -1}
            onClick={() => onSelect(tab.id)}
            className={cn(
              "focus-ring inline-flex h-11 shrink-0 items-center gap-2 rounded-t-xl px-3 text-sm font-medium transition-colors duration-200",
              on ? "text-foreground" : "text-muted-foreground hover:bg-secondary/50 hover:text-foreground",
            )}
          >
            {Icon && <Icon className={cn("h-4 w-4 transition-opacity", on ? "opacity-100" : "opacity-70")} aria-hidden />}
            {t(`${k}.types.${tab.types[0]}.tab`)}
            <CountBadges allow={c.allow} deny={c.deny} t={t} />
          </button>
        );
      })}
      <span
        ref={barRef}
        aria-hidden
        className="pointer-events-none absolute bottom-0 left-0 h-0.5 rounded-full bg-foreground opacity-0 transition-[transform,width] duration-300 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none"
      />
    </div>
  );
}

/** Colours of each state: text, the sliding thumb and the control border. */
const STATE_TONE: Record<RuleState, { text: string; thumb: string; border: string }> = {
  deny: { text: "text-destructive", thumb: "bg-destructive/15 ring-destructive/35", border: "border-destructive/40" },
  none: { text: "text-foreground", thumb: "bg-secondary ring-border", border: "border-border" },
  allow: { text: "text-success", thumb: "bg-success/15 ring-success/35", border: "border-success/40" },
};

/**
 * Segmented Vietato | Nessuno | Concesso control of one row or cell. A tinted
 * thumb slides under the chosen segment and takes its colour, so a change is
 * seen as a movement rather than a recolour. Radio-group semantics: one tab
 * stop, arrow keys change the state.
 *
 * @param className width override (defaults to the full width of the parent)
 */
export function StateControl({
  value,
  onChange,
  label,
  disabled,
  inherit = false,
  className,
  t,
}: {
  value: RuleState;
  onChange: (s: RuleState) => void;
  label: string;
  disabled?: boolean;
  /** Personal rules: the middle segment reads "Eredita" (inherit from the groups) instead of "Nessuno". */
  inherit?: boolean;
  className?: string;
  t: T;
}) {
  const index = STATES.indexOf(value);
  const tone = STATE_TONE[value];

  const onKey = (e: KeyboardEvent<HTMLDivElement>) => {
    if (disabled) return;
    const step = e.key === "ArrowRight" || e.key === "ArrowDown" ? 1 : e.key === "ArrowLeft" || e.key === "ArrowUp" ? -1 : 0;
    if (!step) return;
    e.preventDefault();
    const next = STATES[Math.min(STATES.length - 1, Math.max(0, index + step))];
    onChange(next);
    e.currentTarget.querySelector<HTMLElement>(`[data-state="${next}"]`)?.focus();
  };

  return (
    <div
      role="radiogroup"
      aria-label={label}
      aria-disabled={disabled || undefined}
      onKeyDown={onKey}
      className={cn("relative grid w-full shrink-0 grid-cols-3 rounded-xl border bg-background p-0.5 transition-colors duration-200", tone.border, className)}
    >
      {/* Thumb: one third of the inner width, moved by whole segments. */}
      <span
        aria-hidden
        style={{ transform: `translateX(${index * 100}%)` }}
        className={cn(
          "pointer-events-none absolute inset-y-0.5 left-0.5 w-[calc((100%-0.25rem)/3)] rounded-[10px] shadow-[0_1px_2px_rgba(0,0,0,0.12)] ring-1 ring-inset",
          "transition-[transform,background-color,box-shadow] duration-300 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none",
          tone.thumb,
        )}
      />
      {STATES.map((s) => {
        const on = value === s;
        return (
          <button
            key={s}
            type="button"
            role="radio"
            data-state={s}
            aria-checked={on}
            tabIndex={on ? 0 : -1}
            disabled={disabled}
            onClick={() => onChange(s)}
            className={cn(
              "focus-ring relative inline-flex h-8 min-w-0 items-center justify-center whitespace-nowrap rounded-[10px] px-1 text-center text-xs transition-colors duration-200 disabled:cursor-not-allowed",
              on ? cn("font-semibold", STATE_TONE[s].text) : "font-medium text-muted-foreground enabled:hover:text-foreground",
            )}
          >
            {t(`${k}.state.${inherit && s === "none" ? "inherit" : s}`)}
          </button>
        );
      })}
    </div>
  );
}

/**
 * Icon tile of an object, tinted by its state: the row's identity at a glance
 * (what it is from the icon, how it is set from the colour).
 */
export function StateTile({ icon: Icon, state }: { icon: LucideIcon; state: RuleState }) {
  return (
    <span
      aria-hidden
      className={cn(
        "grid h-8 w-8 shrink-0 place-items-center rounded-xl ring-1 ring-inset transition-colors duration-300",
        state === "allow" && "bg-success/12 text-success ring-success/25",
        state === "deny" && "bg-destructive/12 text-destructive ring-destructive/25",
        state === "none" && "bg-secondary text-muted-foreground ring-border/70",
      )}
    >
      <Icon className="h-4 w-4" />
    </span>
  );
}

/** Empty / no-match message of a list or table, centred with an icon. */
export function EmptyNote({ text }: { text: string }) {
  return (
    <div className="flex flex-col items-center gap-2 rounded-2xl border border-dashed border-border/70 px-4 py-8 text-center text-sm text-muted-foreground">
      <SearchX className="h-5 w-5 opacity-70" aria-hidden />
      {text}
    </div>
  );
}

/** Allowed / denied counts of one type, ignoring ids no longer in the catalogue. */
export function countStates(rules: GroupRules, rt: ResourceType, catalog: Catalog, t: T): { allow: number; deny: number } {
  let allow = 0;
  let deny = 0;
  for (const o of optionsFor(catalog, rt, t)) {
    const s = ruleView(rules, rt, o).state;
    if (s === "allow") allow++;
    else if (s === "deny") deny++;
  }
  return { allow, deny };
}

/**
 * @param onSet sets the state of some ids of one type (one row or a bulk action)
 * @param readOnly shows the rules without letting the admin change them
 * @param inherit personal rules of one user (new-user wizard): "Nessuno" reads
 *   "Eredita", since an item without a personal rule follows the groups
 */
export function RulesTabs({
  rules,
  onSet,
  catalog,
  t,
  readOnly = false,
  inherit = false,
}: {
  rules: GroupRules;
  onSet: (rt: ResourceType, ids: string[], state: RuleState) => void;
  catalog: Catalog;
  t: T;
  readOnly?: boolean;
  inherit?: boolean;
}) {
  const [activeId, setActiveId] = useState<string>(TABS[0].id);
  const [query, setQuery] = useState("");
  const [onlySet, setOnlySet] = useState(false);
  const active = TABS.find((x) => x.id === activeId) ?? TABS[0];
  const authz = active.id === "authz";
  // Native tools outside every plugin get a section only when there are some.
  const types = useMemo(() => active.types.filter((rt) => rt !== "native_tool_group" || optionsFor(catalog, rt, t).length > 0), [active, catalog, t]);
  const multi = types.length > 1;

  // "Autorizzazioni" tab: table rows after search and "only set" (a row is set when any cell has a rule).
  // Rows of older permissions appear only while they have a rule.
  const authzView = useMemo(
    () => (authz ? authzSections(catalog, t, query, (r) => !(onlySet || r.legacy) || !!((r.admin && rules.admin_section[r.admin.id]) || (r.chat && rules.chat_feature[r.chat.id]))) : []),
    [authz, catalog, t, query, onlySet, rules],
  );

  // Rows shown per type of the active tab, after search and "only set" filter.
  const visible = useMemo(() => {
    const q = query.trim().toLowerCase();
    return types.map((rt) => {
      const rows = optionsFor(catalog, rt, t).filter((o) => {
        const v = ruleView(rules, rt, o);
        if (onlySet && v.state === "none" && !v.mixed) return false;
        return !q || [o.id, o.name, o.description].some((v) => (v || "").toLowerCase().includes(q));
      });
      return { rt, rows };
    });
  }, [types, catalog, t, rules, query, onlySet]);
  const visibleCount = visible.reduce((n, v) => n + v.rows.length, 0);
  const totalCount = active.types.reduce((n, rt) => n + optionsFor(catalog, rt, t).length, 0);

  const selectTab = (id: string) => {
    setActiveId(id);
    // Search and filter belong to the list being looked at.
    setQuery("");
    setOnlySet(false);
  };
  const bulk = (state: RuleState) => {
    for (const v of visible)
      if (v.rows.length)
        onSet(
          v.rt,
          v.rows.map((o) => o.id),
          state,
        );
  };
  /** Bulk action on one column of the "Autorizzazioni" table (visible rows only). */
  const bulkColumn = (rt: AuthzType, state: RuleState) => {
    const ids = columnIds(authzView, rt);
    if (ids.length) onSet(rt, ids, state);
  };

  const tabCounts = (tab: (typeof TABS)[number]) =>
    tab.types.reduce(
      (acc, rt) => {
        const c = countStates(rules, rt, catalog, t);
        return { allow: acc.allow + c.allow, deny: acc.deny + c.deny };
      },
      { allow: 0, deny: 0 },
    );

  return (
    // Fills the fixed-height GroupRulesDialog: only the list / table area scrolls.
    <div className="flex min-h-0 flex-1 flex-col gap-4">
      <TabBar active={active.id} onSelect={selectTab} counts={tabCounts} idPrefix="rules" t={t} />

      <div id="rules-panel" role="tabpanel" aria-labelledby={`rules-tab-${active.id}`} className="flex min-h-0 flex-1 flex-col gap-3">
        {/* Toolbar: search, "only set" filter, bulk actions on the visible rows (list tabs), counter. */}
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
          {!readOnly && !authz && <BulkGroup label={t(`${k}.editor.bulk_aria`)} disabled={!visibleCount} onBulk={bulk} t={t} />}
          {!authz && (
            <span className="ml-auto pl-1 text-xs tabular-nums text-muted-foreground">
              {t(`${k}.editor.shown`, {
                shown: visibleCount,
                total: totalCount,
              })}
            </span>
          )}
        </div>

        {authz ? (
          <>
            <AuthzIntro t={t} />
            {authzView.length === 0 ? (
              <EmptyNote text={t(`${k}.editor.${totalCount ? "no_match" : "empty"}`)} />
            ) : (
              // The table scrolls on its own; its column header is sticky (AuthzTable).
              <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain rounded-2xl">
                <AuthzTable
                  sections={authzView}
                  t={t}
                  header={readOnly ? undefined : (rt) => <ColumnBulk rt={rt} disabled={!columnIds(authzView, rt).length} onBulk={bulkColumn} t={t} />}
                  renderCell={(rt, cell, rowName) => (
                    <StateControl
                      value={rules[rt][cell.id] ?? "none"}
                      onChange={(s) => onSet(rt, [cell.id], s)}
                      label={`${rowName} · ${t(`${k}.authz.${rt === "admin_section" ? "col_admin" : "col_chat"}`)}`}
                      disabled={readOnly}
                      inherit={inherit}
                      t={t}
                    />
                  )}
                />
              </div>
            )}
          </>
        ) : (
          <div className="flex min-h-0 flex-1 flex-col gap-5 overflow-y-auto overscroll-contain">
            {visible.map(({ rt, rows }) => {
              const c = countStates(rules, rt, catalog, t);
              const Icon = TYPE_ICON[rt];
              return (
                <section key={rt} className="flex flex-col gap-2">
                  {multi && (
                    <h3 className="flex items-center gap-2 px-1 text-sm font-semibold">
                      <Icon className="h-4 w-4 text-muted-foreground" aria-hidden />
                      {t(`${k}.types.${rt}.title`)}
                      <CountBadges allow={c.allow} deny={c.deny} t={t} />
                    </h3>
                  )}
                  {catalog[rt].length === 0 ? (
                    <EmptyNote text={t(`${k}.editor.empty`)} />
                  ) : rows.length === 0 ? (
                    <EmptyNote text={t(`${k}.editor.no_match`)} />
                  ) : (
                    <ul className="divide-y divide-border/50 overflow-hidden rounded-2xl border border-border/70 bg-card">
                      {rows.map((o) => (
                        <RuleRow key={o.id} option={o} icon={Icon} {...ruleView(rules, rt, o)} onChange={(s) => onSet(rt, [o.id], s)} readOnly={readOnly} inherit={inherit} t={t} />
                      ))}
                    </ul>
                  )}
                </section>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}

/** One catalogue object: state-tinted icon tile, name and description, 3-state control. */
function RuleRow({ option, icon, state, mixed, onChange, readOnly, inherit, t }: { option: ResourceOption; icon: LucideIcon; state: RuleState; mixed: boolean; onChange: (s: RuleState) => void; readOnly: boolean; inherit: boolean; t: T }) {
  return (
    <li
      className={cn(
        "flex flex-col gap-3 px-4 py-3 transition-colors duration-300 sm:flex-row sm:items-center sm:justify-between",
        state === "deny" && "bg-destructive/[0.05]",
        state === "allow" && "bg-success/[0.05]",
        state === "none" && "hover:bg-secondary/40",
      )}
    >
      <span className="flex min-w-0 items-center gap-3">
        <StateTile icon={icon} state={state} />
        <span className="min-w-0">
          <span className="block truncate text-sm font-medium text-foreground">{option.name}</span>
          {option.description && <span className="mt-0.5 line-clamp-2 block text-xs leading-snug text-muted-foreground">{option.description}</span>}
          {mixed && <MixedNote t={t} />}
        </span>
      </span>
      <StateControl value={state} onChange={onChange} label={option.name} disabled={readOnly} inherit={inherit} className="sm:w-[16.5rem]" t={t} />
    </li>
  );
}

/** Note of a plugin only some parts of which have a rule, written before plugins existed. */
export function MixedNote({ t }: { t: T }) {
  return <span className="mt-0.5 block text-xs font-medium text-warning">{t(`${k}.editor.mixed`)}</span>;
}

/**
 * The three bulk actions, shared by the toolbar and the column headers. Same
 * order and icons as the segments of `StateControl` (Vietato · Nessuno ·
 * Concesso), so shortcuts and controls read the same way.
 */
const BULK: { state: RuleState; key: string; icon: LucideIcon; hover: string }[] = [
  { state: "deny", key: "deny_all", icon: STATE_ICON.deny, hover: "hover:bg-destructive/12 hover:text-destructive" },
  { state: "none", key: "clear", icon: STATE_ICON.none, hover: "hover:bg-secondary hover:text-foreground" },
  { state: "allow", key: "allow_all", icon: STATE_ICON.allow, hover: "hover:bg-success/12 hover:text-success" },
];

/** Bulk actions on the visible rows of a list tab: one segmented group with icon + label. */
function BulkGroup({ label, disabled, onBulk, t }: { label: string; disabled: boolean; onBulk: (s: RuleState) => void; t: T }) {
  return (
    <span role="group" aria-label={label} className="inline-flex h-10 items-center gap-0.5 rounded-xl border border-border bg-card p-0.5">
      {BULK.map((b) => (
        <button
          key={b.state}
          type="button"
          disabled={disabled}
          onClick={() => onBulk(b.state)}
          className={cn(
            "focus-ring inline-flex h-full items-center gap-1.5 rounded-[10px] px-2.5 text-xs font-medium text-muted-foreground transition-colors duration-200 disabled:pointer-events-none disabled:opacity-40",
            b.hover,
          )}
        >
          <b.icon className="h-3.5 w-3.5" aria-hidden />
          {t(`${k}.editor.${b.key}`)}
        </button>
      ))}
    </span>
  );
}

/** Compact icon-only bulk actions next to a column title of the "Autorizzazioni" table (visible cells only). */
function ColumnBulk({ rt, disabled, onBulk, t }: { rt: AuthzType; disabled: boolean; onBulk: (rt: AuthzType, s: RuleState) => void; t: T }) {
  const col = t(`${k}.authz.${rt === "admin_section" ? "col_admin" : "col_chat"}`);
  return (
    <span role="group" aria-label={t(`${k}.authz.bulk_aria`, { column: col })} className="inline-flex items-center gap-0.5 rounded-lg border border-border/70 bg-background p-0.5">
      {BULK.map((b) => {
        const name = `${t(`${k}.editor.${b.key}`)} · ${col}`;
        return (
          <button
            key={b.state}
            type="button"
            disabled={disabled}
            title={name}
            aria-label={name}
            onClick={() => onBulk(rt, b.state)}
            className={cn("focus-ring grid h-6 w-6 place-items-center rounded-md text-muted-foreground transition-colors duration-200 disabled:pointer-events-none disabled:opacity-40", b.hover)}
          >
            <b.icon className="h-3.5 w-3.5" aria-hidden />
          </button>
        );
      })}
    </span>
  );
}
