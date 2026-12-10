"use client";

/**
 * "Verifica permessi" of the Groups tab: one entry point for the two places
 * where a user's permissions do not follow the plain group rule.
 *
 * - Conflicts between groups (`GET /admin/access/conflicts`): one group
 *   allows an item, another group of the same users denies it; the deny wins.
 * - Personal exceptions (`GET /admin/access/overrides`): a personal rule of a
 *   user reverses what their groups decide; the personal rule wins.
 *
 * With many users and permissions both lists grow long and are mostly
 * legitimate, so they are not shown inline above the groups table (they would
 * push it down and read as errors). Instead `AccessReviewButton` sits in the
 * table toolbar with a count per kind, tinted only when something is there,
 * and opens `AccessReviewDialog`: two tabs, a search and the full lists.
 * Clicking a user opens their "Access" dialog (`onOpenUser`), where the rule
 * is changed. Rendered by `GroupsPanel`, which loads both lists and refreshes
 * them after every rule change.
 */

import { useId, useMemo, useState, type ReactNode } from "react";
import { ArrowLeft, Ban, Check, ListChecks, Replace, TriangleAlert, UserRound } from "lucide-react";
import { cn } from "@/lib/cn";
import { Dialog } from "@/components/profiles/Dialog";
import { SearchField } from "@/components/ui/SearchField";
import { Tag } from "@/components/ui/Tag";
import { TYPE_ICON } from "./icons";
import { k, optionsFor, type Catalog, type PersonalOverride, type RuleConflict, type T } from "./shared";

type Tab = "conflicts" | "overrides";

/** Toolbar button: label plus one small count per kind (hidden when zero). */
export function AccessReviewButton({ conflicts, overrides, t, onClick }: { conflicts: number; overrides: number; t: T; onClick: () => void }) {
  const clear = conflicts === 0 && overrides === 0;
  return (
    <button
      type="button"
      onClick={onClick}
      title={t(`${k}.review.button_hint`)}
      className="focus-ring inline-flex h-9 items-center gap-2 rounded-xl border border-border bg-card px-3 text-sm font-medium transition-colors hover:bg-secondary"
    >
      <ListChecks className="h-4 w-4 text-muted-foreground" aria-hidden />
      {t(`${k}.review.button`)}
      {clear ? (
        <Check className="h-3.5 w-3.5 text-success" aria-label={t(`${k}.review.all_clear`)} />
      ) : (
        <span className="flex items-center gap-1">
          {conflicts > 0 && (
            <CountPill tone="warning" icon={<TriangleAlert className="h-3 w-3" aria-hidden />} label={t(`${k}.review.conflicts_count`, { count: conflicts })}>
              {conflicts}
            </CountPill>
          )}
          {overrides > 0 && (
            <CountPill tone="neutral" icon={<Replace className="h-3 w-3" aria-hidden />} label={t(`${k}.review.overrides_count`, { count: overrides })}>
              {overrides}
            </CountPill>
          )}
        </span>
      )}
    </button>
  );
}

function CountPill({ tone, icon, label, children }: { tone: "warning" | "neutral"; icon: ReactNode; label: string; children: ReactNode }) {
  return (
    <span
      title={label}
      aria-label={label}
      className={cn(
        "inline-flex h-5 items-center gap-1 rounded-md px-1.5 text-xs font-semibold tabular-nums",
        tone === "warning" ? "bg-warning/15 text-warning" : "bg-secondary text-foreground",
      )}
    >
      {icon}
      {children}
    </span>
  );
}

/**
 * @param initialTab tab shown on open (the parent picks the one with content)
 * @param onOpenUser opens the "Access" dialog of a user; the review closes first
 */
export function AccessReviewDialog({
  conflicts,
  overrides,
  catalog,
  initialTab,
  t,
  onClose,
  onOpenUser,
}: {
  conflicts: RuleConflict[];
  overrides: PersonalOverride[];
  catalog: Catalog;
  initialTab: Tab;
  t: T;
  onClose: () => void;
  onOpenUser?: (userId: string) => void;
}) {
  const [tab, setTab] = useState<Tab>(initialTab);
  const [query, setQuery] = useState("");
  const panelId = useId();
  const nameOf = (type: string, id: string) => optionsFor(catalog, type as never, t).find((o) => o.id === id)?.name ?? id;
  const openUser = onOpenUser
    ? (id: string) => {
        onClose();
        onOpenUser(id);
      }
    : undefined;

  // Text search over permission name, users and groups of each row.
  const q = query.trim().toLowerCase();
  const hit = (...parts: (string | null | undefined)[]) => !q || parts.some((p) => (p || "").toLowerCase().includes(q));
  const shownConflicts = useMemo(
    () =>
      conflicts.filter((c) =>
        hit(nameOf(c.resource_type, c.resource_id), ...c.allowed_by, ...c.denied_by, ...c.users.flatMap((u) => [u.display_name, u.identifier])),
      ),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [conflicts, q, catalog],
  );
  const shownOverrides = useMemo(
    () =>
      overrides.filter((o) =>
        hit(nameOf(o.resource_type, o.resource_id), o.user.display_name, o.user.identifier, ...o.allowed_by, ...o.denied_by),
      ),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [overrides, q, catalog],
  );

  const tabs: { id: Tab; count: number; icon: ReactNode }[] = [
    { id: "conflicts", count: conflicts.length, icon: <TriangleAlert className="h-4 w-4" aria-hidden /> },
    { id: "overrides", count: overrides.length, icon: <Replace className="h-4 w-4" aria-hidden /> },
  ];
  const total = tab === "conflicts" ? conflicts.length : overrides.length;
  const shown = tab === "conflicts" ? shownConflicts.length : shownOverrides.length;

  return (
    <Dialog
      title={t(`${k}.review.title`)}
      description={t(`${k}.review.description`)}
      icon={<ListChecks />}
      closeLabel={t(`${k}.review.close`)}
      onClose={onClose}
      fill
      className="max-w-5xl"
    >
      <div role="tablist" aria-label={t(`${k}.review.title`)} className="flex shrink-0 gap-1 border-b border-border/60">
        {tabs.map((x) => {
          const on = tab === x.id;
          return (
            <button
              key={x.id}
              type="button"
              role="tab"
              aria-selected={on}
              aria-controls={panelId}
              onClick={() => setTab(x.id)}
              className={cn(
                "focus-ring relative -mb-px inline-flex items-center gap-2 border-b-2 px-3 pb-2.5 pt-1 text-sm transition-colors",
                on ? "border-foreground font-semibold text-foreground" : "border-transparent text-muted-foreground hover:text-foreground",
              )}
            >
              <span className={cn(x.id === "conflicts" && x.count > 0 ? "text-warning" : "text-muted-foreground")}>{x.icon}</span>
              {t(`${k}.review.tab_${x.id}`)}
              <span className={cn("rounded-md px-1.5 text-xs tabular-nums", x.id === "conflicts" && x.count > 0 ? "bg-warning/15 text-warning" : "bg-secondary text-muted-foreground")}>
                {x.count}
              </span>
            </button>
          );
        })}
      </div>

      {/* What this kind means and how to fix it: one line, always visible. */}
      <p className="mt-3 shrink-0 text-xs leading-relaxed text-muted-foreground">{t(`${k}.${tab}.subtitle`)}</p>

      {total > 0 && (
        <div className="mt-3 flex shrink-0 items-center gap-3">
          <div className="min-w-0 flex-1 sm:max-w-sm">
            <SearchField value={query} onChange={setQuery} placeholder={t(`${k}.review.search`)} />
          </div>
          {q && <span className="ml-auto text-xs tabular-nums text-muted-foreground">{t(`${k}.review.shown`, { shown, total })}</span>}
        </div>
      )}

      <div id={panelId} role="tabpanel" className="mt-3 min-h-0 flex-1 overflow-y-auto rounded-2xl border border-border/70">
        {total === 0 ? (
          <div className="flex h-full min-h-[10rem] flex-col items-center justify-center gap-2 px-6 text-center">
            <Check className="h-5 w-5 text-success" aria-hidden />
            <p className="text-sm text-muted-foreground">{t(`${k}.review.none_${tab}`)}</p>
          </div>
        ) : shown === 0 ? (
          <p className="px-4 py-6 text-sm text-muted-foreground">{t(`${k}.review.no_match`)}</p>
        ) : tab === "conflicts" ? (
          <ConflictRows items={shownConflicts} nameOf={nameOf} t={t} onOpenUser={openUser} />
        ) : (
          <OverrideRows items={shownOverrides} nameOf={nameOf} t={t} onOpenUser={openUser} />
        )}
      </div>
    </Dialog>
  );
}

/** Columns: permission, allowed by, denied by, users (from md up). */
const CONFLICT_GRID = "md:grid-cols-[minmax(0,1.3fr)_minmax(0,1fr)_minmax(0,1fr)_minmax(0,1.2fr)]";
/** Columns: user, permission, exception (personal rule vs groups). */
const OVERRIDE_GRID = "md:grid-cols-[minmax(0,1fr)_minmax(0,1.2fr)_minmax(0,1.6fr)]";

function ConflictRows({ items, nameOf, t, onOpenUser }: { items: RuleConflict[]; nameOf: (type: string, id: string) => string; t: T; onOpenUser?: (id: string) => void }) {
  const cols = [t(`${k}.conflicts.col_permission`), t(`${k}.conflicts.col_allowed`), t(`${k}.conflicts.col_denied`), t(`${k}.conflicts.col_users`)];
  return (
    <div role="table" aria-label={t(`${k}.review.tab_conflicts`)}>
      <HeaderRow cols={cols} grid={CONFLICT_GRID} />
      {items.map((c) => (
        <div key={`${c.resource_type}:${c.resource_id}`} role="row" className={cn("grid grid-cols-1 gap-x-4 gap-y-2.5 border-b border-border/40 px-4 py-3 last:border-b-0", CONFLICT_GRID)}>
          <PermissionCell type={c.resource_type} name={nameOf(c.resource_type, c.resource_id)} t={t} />
          <Cell label={cols[1]}>
            {c.allowed_by.map((g) => (
              <Tag key={g} tone="success" icon={Check}>
                {g}
              </Tag>
            ))}
          </Cell>
          <Cell label={cols[2]}>
            {c.denied_by.map((g) => (
              <Tag key={g} tone="danger" icon={Ban}>
                {g}
              </Tag>
            ))}
          </Cell>
          <Cell label={cols[3]}>
            {c.users.map((u) => (
              <UserLink key={u.id} id={u.id} name={u.display_name || u.identifier} t={t} onOpenUser={onOpenUser} />
            ))}
          </Cell>
        </div>
      ))}
    </div>
  );
}

/**
 * One row per exception, read left to right as a sentence: <user> has
 * <permission> <Concesso/Vietato> personally, overriding "<groups say>".
 * The groups' outcome is struck through and the row carries the same
 * "Sovrascrive i gruppi" marker as the Access dialog.
 */
function OverrideRows({ items, nameOf, t, onOpenUser }: { items: PersonalOverride[]; nameOf: (type: string, id: string) => string; t: T; onOpenUser?: (id: string) => void }) {
  const cols = [t(`${k}.overrides.col_user`), t(`${k}.overrides.col_permission`), t(`${k}.review.col_exception`)];
  return (
    <div role="table" aria-label={t(`${k}.review.tab_overrides`)}>
      <HeaderRow cols={cols} grid={OVERRIDE_GRID} />
      {items.map((o) => {
        const groups = o.groups_state === "denied" ? o.denied_by : o.allowed_by;
        return (
          <div key={`${o.user.id}:${o.resource_type}:${o.resource_id}`} role="row" className={cn("grid grid-cols-1 gap-x-4 gap-y-2.5 border-b border-border/40 px-4 py-3 last:border-b-0", OVERRIDE_GRID)}>
            <Cell label={cols[0]} header>
              <UserLink id={o.user.id} name={o.user.display_name || o.user.identifier} t={t} onOpenUser={onOpenUser} />
            </Cell>
            <PermissionCell type={o.resource_type} name={nameOf(o.resource_type, o.resource_id)} t={t} asCell />
            <Cell label={cols[2]}>
              <span className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
                {o.personal === "allow" ? (
                  <Tag tone="success" icon={Check}>
                    {t(`${k}.review.personal_allow`)}
                  </Tag>
                ) : (
                  <Tag tone="danger" icon={Ban}>
                    {t(`${k}.review.personal_deny`)}
                  </Tag>
                )}
                <ArrowLeft className="h-3.5 w-3.5 shrink-0 text-warning" aria-hidden />
                <span className="text-xs text-muted-foreground">
                  <span className="sr-only">{t(`${k}.review.instead_of`)} </span>
                  <span className="line-through decoration-muted-foreground/60">
                    {t(`${k}.access.${o.groups_state === "denied" ? "denied_by" : "allowed_by"}`, { groups: groups.join(", ") })}
                  </span>
                </span>
              </span>
            </Cell>
          </div>
        );
      })}
    </div>
  );
}

function HeaderRow({ cols, grid }: { cols: string[]; grid: string }) {
  return (
    <div role="row" className={cn("sticky top-0 z-10 hidden gap-4 border-b border-border/50 bg-card px-4 py-2 md:grid", grid)}>
      {cols.map((c) => (
        <span key={c} role="columnheader" className="text-xs font-medium text-muted-foreground">
          {c}
        </span>
      ))}
    </div>
  );
}

/** Permission name with its type ("Profilo", "Chat", "Server MCP"…). */
function PermissionCell({ type, name, t, asCell }: { type: string; name: string; t: T; asCell?: boolean }) {
  const Icon = TYPE_ICON[type as keyof typeof TYPE_ICON];
  return (
    <span role={asCell ? "cell" : "rowheader"} className="flex min-w-0 items-center gap-3 self-center">
      <span aria-hidden className="grid h-8 w-8 shrink-0 place-items-center rounded-xl bg-secondary text-muted-foreground ring-1 ring-inset ring-border/70">
        {Icon && <Icon className="h-4 w-4" />}
      </span>
      <span className="min-w-0">
        <span className="block truncate text-sm font-medium text-foreground">{name}</span>
        <span className="block truncate text-[11px] text-muted-foreground">{t(`${k}.types.${type}.title`)}</span>
      </span>
    </span>
  );
}

/** A user name that opens their "Access" dialog (plain tag without `onOpenUser`). */
function UserLink({ id, name, t, onOpenUser }: { id: string; name: string; t: T; onOpenUser?: (id: string) => void }) {
  if (!onOpenUser) {
    return (
      <Tag tone="outline" icon={UserRound}>
        {name}
      </Tag>
    );
  }
  return (
    <button
      type="button"
      onClick={() => onOpenUser(id)}
      title={t(`${k}.overrides.open_user`, { name })}
      className="focus-ring inline-flex max-w-full items-center gap-1.5 rounded-md text-sm text-foreground underline decoration-border underline-offset-4 transition-colors hover:decoration-foreground"
    >
      <UserRound className="h-3.5 w-3.5 shrink-0 text-muted-foreground" aria-hidden />
      <span className="truncate">{name}</span>
    </button>
  );
}

/** One cell of a row; on phones it carries its column label. */
function Cell({ label, children, header }: { label: string; children: ReactNode; header?: boolean }) {
  return (
    <div role={header ? "rowheader" : "cell"} className="flex min-w-0 flex-col gap-1 self-center">
      <span className="text-[11px] font-medium text-muted-foreground md:hidden">{label}</span>
      <span className="flex min-w-0 flex-wrap gap-1">{children}</span>
    </div>
  );
}
