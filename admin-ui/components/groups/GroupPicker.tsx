"use client";

/**
 * Group multi-select as toggle chips, used wherever an account's groups are
 * chosen: create-user form (Users page), service account form, the "Access"
 * dialog of a user and `UserGroupsDialog`. The system group "Nuovi utenti"
 * is marked with a small "Sistema" tag. Controlled component: the parent owns
 * the selected ids and enforces the "at least one group" rule.
 */

import { cn } from "@/lib/cn";
import { k, type Group, type T } from "./shared";

/**
 * @param groups   every group of the tenant (`GET /admin/groups`)
 * @param value    selected group ids
 * @param invalid  paints the chips' frame red (e.g. no group chosen yet)
 * @param disabled read-only display of the selection
 */
export function GroupPicker({
  groups,
  value,
  onChange,
  invalid,
  disabled,
  labelledBy,
  t,
}: {
  groups: Group[];
  value: string[];
  onChange: (ids: string[]) => void;
  invalid?: boolean;
  disabled?: boolean;
  labelledBy?: string;
  t: T;
}) {
  if (groups.length === 0) return <p className="text-sm text-muted-foreground">{t(`${k}.picker.no_groups`)}</p>;
  const toggle = (id: string) => onChange(value.includes(id) ? value.filter((x) => x !== id) : [...value, id]);
  return (
    <div role="group" aria-labelledby={labelledBy} className={cn("flex flex-wrap gap-1.5 rounded-xl", invalid && "ring-1 ring-destructive/50 ring-offset-4 ring-offset-card")}>
      {groups.map((g) => {
        const on = value.includes(g.id);
        return (
          <button
            key={g.id}
            type="button"
            aria-pressed={on}
            disabled={disabled}
            onClick={() => toggle(g.id)}
            title={g.description || undefined}
            className={cn(
              "focus-ring inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-sm transition-colors disabled:cursor-not-allowed",
              on ? "border-foreground/40 bg-secondary font-medium text-foreground" : "border-border text-muted-foreground enabled:hover:bg-secondary/60",
            )}
          >
            {g.name}
            {g.is_system && <span className="rounded-full bg-background px-1.5 text-[10px] font-medium uppercase tracking-wide text-muted-foreground">{t(`${k}.system_badge`)}</span>}
          </button>
        );
      })}
    </div>
  );
}
