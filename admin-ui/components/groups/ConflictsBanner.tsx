"use client";

/**
 * Warning banner of the Groups tab: permissions that one group allows and
 * another group of the same users denies (`GET /admin/access/conflicts`).
 * Deny always wins, so those users cannot use the item; the banner explains
 * that in plain words and, expanded, lists each conflict as a row: the
 * permission (with its panel / type), the groups that allow it, the groups
 * that deny it and the users affected, so the admin knows where to act.
 * Rendered by `GroupsPanel`, which loads the conflicts and refreshes them
 * after every rule change.
 */

import { useId, useState, type ReactNode } from "react";
import { Ban, Check, ChevronDown, TriangleAlert, UserRound } from "lucide-react";
import { cn } from "@/lib/cn";
import { Tag } from "@/components/ui/Tag";
import { TYPE_ICON } from "./icons";
import { k, optionsFor, type Catalog, type RuleConflict, type T } from "./shared";

/** Columns of the expanded list: permission, allowed by, denied by, users (from md up). */
const GRID = "md:grid-cols-[minmax(0,1.3fr)_minmax(0,1fr)_minmax(0,1fr)_minmax(0,1.2fr)]";

export function ConflictsBanner({ conflicts, catalog, t }: { conflicts: RuleConflict[]; catalog: Catalog; t: T }) {
  const [open, setOpen] = useState(false);
  const listId = useId();
  const n = conflicts.length;
  const cols = [t(`${k}.conflicts.col_permission`), t(`${k}.conflicts.col_allowed`), t(`${k}.conflicts.col_denied`), t(`${k}.conflicts.col_users`)];

  return (
    <section role="status" className="overflow-hidden rounded-2xl border border-warning/30 bg-warning/[0.06]">
      <div className="flex flex-col gap-3 px-4 py-3.5 sm:flex-row sm:items-start">
        <div className="flex min-w-0 flex-1 items-start gap-3">
          <span aria-hidden className="grid h-9 w-9 shrink-0 place-items-center rounded-xl bg-warning/15 text-warning ring-1 ring-inset ring-warning/30">
            <TriangleAlert className="h-4 w-4" />
          </span>
          <div className="min-w-0">
            <p className="text-sm font-semibold text-foreground">{t(`${k}.conflicts.title_${n === 1 ? "one" : "other"}`, { count: n })}</p>
            <p className="mt-0.5 max-w-[95ch] text-xs leading-relaxed text-muted-foreground">{t(`${k}.conflicts.subtitle`)}</p>
          </div>
        </div>
        <button
          type="button"
          aria-expanded={open}
          aria-controls={listId}
          onClick={() => setOpen((o) => !o)}
          className="focus-ring inline-flex h-8 shrink-0 items-center gap-1.5 self-start rounded-lg border border-warning/30 bg-card/60 px-2.5 text-xs font-medium text-foreground transition-colors duration-200 hover:bg-warning/10 sm:self-center"
        >
          {t(`${k}.conflicts.${open ? "hide" : "show"}`)}
          <ChevronDown className={cn("h-3.5 w-3.5 transition-transform duration-200", open && "rotate-180")} aria-hidden />
        </button>
      </div>

      {open && (
        <div id={listId} role="table" aria-label={t(`${k}.conflicts.title_${n === 1 ? "one" : "other"}`, { count: n })} className="border-t border-warning/20 bg-card/70">
          <div role="row" className={cn("hidden gap-4 border-b border-border/50 px-4 py-2 md:grid", GRID)}>
            {cols.map((c) => (
              <span key={c} role="columnheader" className="text-xs font-medium text-muted-foreground">
                {c}
              </span>
            ))}
          </div>
          {conflicts.map((c) => {
            const name = optionsFor(catalog, c.resource_type, t).find((o) => o.id === c.resource_id)?.name ?? c.resource_id;
            const Icon = TYPE_ICON[c.resource_type];
            return (
              <div key={`${c.resource_type}:${c.resource_id}`} role="row" className={cn("grid grid-cols-1 gap-x-4 gap-y-2.5 border-b border-border/40 px-4 py-3 last:border-b-0", GRID)}>
                {/* Permission: name plus its type / panel ("Pannello admin", "Chat", "Server MCP"…). */}
                <span role="rowheader" className="flex min-w-0 items-center gap-3">
                  <span aria-hidden className="grid h-8 w-8 shrink-0 place-items-center rounded-xl bg-secondary text-muted-foreground ring-1 ring-inset ring-border/70">
                    <Icon className="h-4 w-4" />
                  </span>
                  <span className="min-w-0">
                    <span className="block truncate text-sm font-medium text-foreground">{name}</span>
                    <span className="block truncate text-[11px] text-muted-foreground">{t(`${k}.types.${c.resource_type}.title`)}</span>
                  </span>
                </span>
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
                    <Tag key={u.id} tone="outline" icon={UserRound} title={u.identifier}>
                      {u.display_name || u.identifier}
                    </Tag>
                  ))}
                </Cell>
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
}

/** One cell of a conflict row: tags that wrap; on phones it carries its column label. */
function Cell({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div role="cell" className="flex min-w-0 flex-col gap-1 self-center">
      <span className="text-[11px] font-medium text-muted-foreground md:hidden">{label}</span>
      <span className="flex min-w-0 flex-wrap gap-1">{children}</span>
    </div>
  );
}
