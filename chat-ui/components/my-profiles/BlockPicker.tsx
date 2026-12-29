"use client";

/**
 * Switch list of what a user may add to a private profile: plugins (skills, MCP
 * servers and native tools together, on and off as a whole), plus the native
 * tools that no plugin holds, as one list.
 * Same look as the admin-ui profile editor: a switch, the name and a one-line
 * description per row. Search text and the "attached only" filter are owned by
 * the editor (`PickerToolbar`).
 *
 * Profiles store the ids of the parts, so one written before plugins existed may
 * hold only some parts of a plugin: the row says so, and turning it on completes it.
 *
 * Items saved in the profile that the user may no longer use (an admin
 * revoked them) come from `unavailable`: they are listed first with a badge
 * and can only be switched off; the editor drops them on save anyway (the
 * backend ignores them at runtime). Controlled: the parent owns the lists.
 */

import { useMemo } from "react";

import { cn } from "@/lib/cn";
import {
  looseTools,
  partsToRemove,
  PROFILE_PARTS,
  type BuildingBlocks,
  type ProfilePart,
} from "@/lib/api/my-profiles";
import { getLocale } from "@/lib/i18n/i18n-store";
import { useT } from "@/lib/i18n/use-t";

/** Visual switch (the whole row is the button), as in the admin-ui. */
function SwitchMark({ on, muted }: { on: boolean; muted?: boolean }) {
  return (
    <span
      aria-hidden
      className={cn(
        "relative h-5 w-9 shrink-0 rounded-full transition-colors duration-200",
        on ? "bg-foreground" : "bg-muted-foreground/30",
        muted && "opacity-60",
      )}
    >
      <span
        className={cn(
          "absolute left-0.5 top-0.5 h-4 w-4 rounded-full bg-background shadow-sm transition-transform duration-200 ease-out",
          on && "translate-x-4",
        )}
      />
    </span>
  );
}

type Lists = Record<ProfilePart, string[]>;

/** One row of the picker, already bound to what it toggles. */
type Row = {
  key: string;
  name: string;
  description?: string;
  revoked?: boolean;
  /** Only some parts of the plugin are in the profile. */
  partial?: boolean;
  on: boolean;
  toggle: () => void;
};

/**
 * @param lists       current selection of the draft
 * @param unavailable ids saved in the profile that the user may no longer use
 * @param onChange    receives only the lists that change
 */
export function BlockPicker({
  blocks,
  lists,
  unavailable,
  query,
  attachedOnly,
  onChange,
}: {
  blocks: BuildingBlocks;
  lists: Lists;
  unavailable: Lists;
  query: string;
  attachedOnly: boolean;
  onChange: (patch: Partial<Lists>) => void;
}) {
  const t = useT();

  const rows = useMemo(() => {
    const without = (list: string[], ids: string[]) =>
      list.filter((i) => !ids.includes(i));
    const revoked: Row[] = PROFILE_PARTS.flatMap((part) =>
      unavailable[part]
        .filter((id) => lists[part].includes(id))
        .map((id) => ({
          key: `${part}:${id}`,
          name: id,
          description: t("myProfilesPage.revoked_hint_short"),
          revoked: true,
          on: true,
          toggle: () => onChange({ [part]: without(lists[part], [id]) }),
        })),
    );

    const locale = getLocale();
    const text = (texts?: Record<string, string>) =>
      texts?.[locale] ?? texts?.en;
    const plugins: Row[] = blocks.plugins.map((p) => {
      const has = PROFILE_PARTS.flatMap((part) =>
        p[part].map((id) => lists[part].includes(id)),
      );
      const full = has.every(Boolean);
      const change = (list: string[], ids: string[]) =>
        full ? without(list, ids) : [...without(list, ids), ...ids];
      return {
        key: `plugin:${p.id}`,
        name: text(p.i18n?.name) ?? p.name,
        description: text(p.i18n?.description) ?? p.description,
        on: has.some(Boolean),
        partial: !full && has.some(Boolean),
        toggle: () => {
          const parts = full ? partsToRemove(lists, p, blocks.plugins) : p;
          onChange({
            skills: change(lists.skills, parts.skills),
            mcp_servers: change(lists.mcp_servers, parts.mcp_servers),
            native_tool_groups: change(
              lists.native_tool_groups,
              parts.native_tool_groups,
            ),
          });
        },
      };
    });
    const loose = looseTools(
      blocks.native_tool_groups.map((g) => g.id),
      blocks.plugins,
    );
    const tools = blocks.native_tool_groups.filter((g) => loose.includes(g.id));
    const native: Row[] = tools.map((g) => {
      const on = lists.native_tool_groups.includes(g.id);
      const rest = without(lists.native_tool_groups, [g.id]);
      return {
        key: `native:${g.id}`,
        name: g.name || g.id,
        description: g.description,
        on,
        toggle: () =>
          onChange({ native_tool_groups: on ? rest : [...rest, g.id] }),
      };
    });

    const q = query.trim().toLowerCase();
    // One alphabetical list: the user should not see where an item comes from.
    const shown = [...plugins, ...native]
      .filter(
        (r) =>
          (!attachedOnly || r.on) &&
          (!q ||
            [r.name, r.description].some((v) =>
              (v || "").toLowerCase().includes(q),
            )),
      )
      .sort((x, y) => x.name.localeCompare(y.name));
    return [...revoked, ...shown];
  }, [blocks, lists, unavailable, query, attachedOnly, onChange, t]);

  if (rows.length === 0) {
    const nothing =
      blocks.plugins.length + blocks.native_tool_groups.length === 0;
    return (
      <p className="py-10 text-center text-sm text-muted-foreground">
        {t(nothing ? "myProfilesPage.no_plugins" : "myProfilesPage.no_match")}
      </p>
    );
  }

  return (
    <ul className="divide-y divide-border/50 overflow-hidden rounded-2xl border border-border/70 bg-card">
      {rows.map((it) => (
        <li key={it.key}>
          <button
            type="button"
            role="checkbox"
            aria-checked={it.partial ? "mixed" : it.on}
            onClick={it.toggle}
            className="focus-ring flex w-full min-w-0 items-center gap-3.5 px-4 py-3 text-left transition-colors hover:bg-secondary/50 focus-visible:bg-secondary/50"
          >
            <SwitchMark on={it.on} muted={it.revoked || it.partial} />
            <span className="min-w-0 flex-1">
              <span className="flex items-center gap-2">
                <span
                  className={cn(
                    "truncate text-sm font-medium",
                    it.revoked && "line-through opacity-70",
                  )}
                >
                  {it.name}
                </span>
                {it.revoked || it.partial ? (
                  <span className="shrink-0 rounded-full bg-amber-500/15 px-2 py-0.5 text-[11px] font-medium text-amber-700 dark:text-amber-300">
                    {t(
                      it.revoked
                        ? "myProfilesPage.revoked_badge"
                        : "myProfilesPage.partial_badge",
                    )}
                  </span>
                ) : null}
              </span>
              {it.description ? (
                <span
                  className="mt-0.5 block truncate text-xs text-muted-foreground"
                  title={it.description}
                >
                  {it.description}
                </span>
              ) : null}
            </span>
          </button>
        </li>
      ))}
    </ul>
  );
}

/** Search field + "Tutte / Collegate" filter on top of a picker tab (as in the admin-ui). */
export function PickerToolbar({
  query,
  onQuery,
  attachedOnly,
  onAttachedOnly,
  placeholder,
}: {
  query: string;
  onQuery: (q: string) => void;
  attachedOnly: boolean;
  onAttachedOnly: (v: boolean) => void;
  placeholder: string;
}) {
  const t = useT();
  return (
    <div className="flex flex-col gap-2 sm:flex-row">
      <input
        type="search"
        value={query}
        onChange={(e) => onQuery(e.target.value)}
        placeholder={placeholder}
        className="h-10 w-full flex-1 rounded-xl border border-border/80 bg-background px-3 text-sm text-foreground outline-none transition placeholder:text-muted-foreground focus:border-zinc-400 focus:ring-2 focus:ring-zinc-400/20 dark:border-white/15 dark:bg-black/40 dark:focus:border-zinc-500"
      />
      <div
        role="group"
        aria-label={t("myProfilesPage.filter_aria")}
        className="inline-flex shrink-0 rounded-xl border border-border bg-background p-0.5"
      >
        {[
          { v: false, label: t("myProfilesPage.filter_all") },
          { v: true, label: t("myProfilesPage.filter_attached") },
        ].map((o) => (
          <button
            key={String(o.v)}
            type="button"
            aria-pressed={attachedOnly === o.v}
            onClick={() => onAttachedOnly(o.v)}
            className={cn(
              "focus-ring h-9 rounded-[10px] px-3.5 text-sm font-medium transition-colors",
              attachedOnly === o.v
                ? "bg-secondary text-foreground"
                : "text-muted-foreground hover:text-foreground",
            )}
          >
            {o.label}
          </button>
        ))}
      </div>
    </div>
  );
}
