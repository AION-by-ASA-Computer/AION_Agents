"use client";

/**
 * Switch list of what a user may add to a private profile: plugins (skills, MCP
 * servers and native tools together, on and off as a whole), plus the native
 * tools that no plugin holds, as one list.
 * One row per plugin with its initial, name, description and switch, in the look
 * of AION Desktop (`.ag-r` in `components/poster/agents.css`); a search field and
 * "Solo attivi" sit on top. Used by the "Capacità" step of `AgentEditorDialog`.
 *
 * Profiles store the ids of the parts, so one written before plugins existed may
 * hold only some parts of a plugin: the row says so, and turning it on completes it.
 *
 * Items saved in the profile that the user may no longer use (an admin
 * revoked them) come from `unavailable`: they are listed first with a badge
 * and can only be switched off; the editor drops them on save anyway (the
 * backend ignores them at runtime). Controlled: the parent owns the lists.
 */

import { Search } from "lucide-react";
import { useMemo, useState } from "react";

import { colorFor, colorStyle } from "@/components/poster/look";
import {
  looseTools,
  partsToRemove,
  PROFILE_PARTS,
  type BuildingBlocks,
  type ProfilePart,
} from "@/lib/api/my-profiles";
import { getLocale } from "@/lib/i18n/i18n-store";
import { useT } from "@/lib/i18n/use-t";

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
  onChange,
}: {
  blocks: BuildingBlocks;
  lists: Lists;
  unavailable: Lists;
  onChange: (patch: Partial<Lists>) => void;
}) {
  const t = useT();
  const [query, setQuery] = useState("");
  const [onlyOn, setOnlyOn] = useState(false);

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
          (!onlyOn || r.on) &&
          (!q ||
            [r.name, r.description].some((v) =>
              (v || "").toLowerCase().includes(q),
            )),
      )
      .sort((x, y) => x.name.localeCompare(y.name));
    return [...revoked, ...shown];
  }, [blocks, lists, unavailable, query, onlyOn, onChange, t]);

  if (blocks.plugins.length + blocks.native_tool_groups.length === 0 && rows.length === 0) {
    return <p className="ag-none">{t("myProfilesPage.no_plugins")}</p>;
  }

  return (
    <>
      <div className="ag-abt">
        <label className="ag-find">
          <Search aria-hidden />
          <input
            type="search"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            // Enter searches nothing more: it must not submit the editor.
            onKeyDown={(e) => e.key === "Enter" && e.preventDefault()}
            placeholder={t("myProfilesPage.search_plugins")}
            aria-label={t("myProfilesPage.search_plugins")}
          />
        </label>
        <button type="button" className="ag-tg" aria-pressed={onlyOn} onClick={() => setOnlyOn((v) => !v)}>
          {t("agents_ui.only_on")}
        </button>
      </div>
      {rows.length === 0 ? <p className="ag-none">{t("myProfilesPage.no_match")}</p> : null}
      <ul className="ag-rows">
        {rows.map((it) => (
          <li key={it.key}>
            <button type="button" className="ag-r" role="checkbox" aria-checked={it.partial ? "mixed" : it.on} onClick={it.toggle}>
              <span className="l">
                <span className="ag-mg" style={colorStyle(colorFor(it.key))} aria-hidden>
                  {it.name.charAt(0).toUpperCase()}
                </span>
                <span>
                  <b>
                    {it.revoked ? <s>{it.name}</s> : it.name}
                    {it.revoked || it.partial ? (
                      <span className="ag-tag">{t(it.revoked ? "myProfilesPage.revoked_badge" : "myProfilesPage.partial_badge")}</span>
                    ) : null}
                  </b>
                  {it.description ? <small>{it.description}</small> : null}
                </span>
              </span>
              <span className="ag-sw" aria-hidden />
            </button>
          </li>
        ))}
      </ul>
    </>
  );
}
