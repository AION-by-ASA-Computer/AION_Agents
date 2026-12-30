"use client";

/**
 * Choice of what is in a plugin: creates one out of installed parts, or changes the
 * content (and, for a plugin of the organisation, the name) of an existing one.
 *
 * Lists every skill and MCP server of every plugin of the installation. Choosing a part
 * never moves it: it is used here too. Taking out one that lives here gives it a
 * plugin of its own (`src/plugins/compose.py`). Used by `PluginsPage`, super-admins only.
 */
import { Blocks, Search } from "lucide-react";
import { useMemo, useState } from "react";
import { Dialog } from "@/components/profiles/Dialog";
import { ghostBtn, inputCls, solidBtn } from "@/components/ui/classes";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";
import { errorText, pluginsApi, type PluginDetail, type PluginItem } from "./api";
import { homeOf, matches, pluginName } from "./logic";

const KINDS = ["skills", "mcp_servers"] as const;
type Kind = (typeof KINDS)[number];
type Chosen = Record<Kind, string[]>;

interface Part {
  id: string;
  label: string;
  /** Name of the plugin it lives in. */
  home: string;
}

/** Skills or servers of all plugins, once each, by name. */
function partsOf(plugins: PluginItem[], kind: Kind): Part[] {
  const ids = [...new Set(plugins.flatMap((p) => p[kind]))];
  return ids
    .map((id) => {
      const home = homeOf(plugins, kind, id);
      const name = home ? pluginName(home) : "";
      // The only server of a plugin is known by the name of the plugin; a skill of an
      // installed plugin is stored as `<plugin>__<skill>`.
      const only = kind === "mcp_servers" && home && home[kind].length === 1;
      return { id, home: name, label: only ? name : (id.split("__").pop() ?? id) };
    })
    .sort((a, b) => a.label.localeCompare(b.label));
}

/** @param plugin the plugin to change; a new one without */
export function ComposeDialog({ plugin, plugins, onSaved, onClose }: { plugin?: PluginItem; plugins: PluginItem[]; onSaved: (p: PluginDetail) => void; onClose: () => void }) {
  const t = useT();
  const [name, setName] = useState(plugin ? pluginName(plugin) : "");
  const [description, setDescription] = useState(plugin?.description ?? "");
  const [chosen, setChosen] = useState<Chosen>({ skills: plugin?.skills ?? [], mcp_servers: plugin?.mcp_servers ?? [] });
  const [query, setQuery] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const named = !plugin || plugin.own;

  // What is already in comes first. Decided once: a row must not move when it is chosen.
  const [first] = useState(chosen);
  const lists = useMemo(
    () =>
      KINDS.map((kind) => {
        const parts = partsOf(plugins, kind);
        const inside = (p: Part) => first[kind].includes(p.id);
        return { kind, parts: [...parts.filter(inside), ...parts.filter((p) => !inside(p))] };
      }),
    [plugins, first],
  );
  const found = lists.map(({ kind, parts }) => ({ kind, parts: parts.filter((p) => matches(query, [p.label, p.id, p.home])) })).filter((l) => l.parts.length);

  const toggle = (kind: Kind, id: string) => setChosen((c) => ({ ...c, [kind]: c[kind].includes(id) ? c[kind].filter((x) => x !== id) : [...c[kind], id] }));
  const save = async () => {
    setBusy(true);
    setError(null);
    try {
      const body = { ...chosen, ...(named ? { name: name.trim(), description: description.trim() } : {}) };
      onSaved(await (plugin ? pluginsApi.setContent(plugin.id, body) : pluginsApi.create(body)));
    } catch (e) {
      setError(errorText(e, t));
      setBusy(false);
    }
  };

  return (
    <Dialog
      title={plugin ? t("admin_plugins.compose.title_edit", { name: pluginName(plugin) }) : t("admin_plugins.add.create")}
      description={t("admin_plugins.compose.lead")}
      icon={<Blocks />}
      closeLabel={t("admin_plugins.cancel")}
      onClose={onClose}
      className="max-w-2xl"
      fill
    >
      <form
        className="flex min-h-0 flex-1 flex-col gap-4"
        onSubmit={(e) => {
          e.preventDefault();
          void save();
        }}
      >
        {named ? (
          <div className="grid shrink-0 gap-4 sm:grid-cols-2">
            <label className="flex flex-col gap-1.5">
              <span className="text-sm font-medium">{t("admin_plugins.mcp.name")}</span>
              <input autoFocus={!plugin} className={inputCls} value={name} maxLength={120} onChange={(e) => setName(e.target.value)} />
            </label>
            <label className="flex flex-col gap-1.5">
              <span className="text-sm font-medium">{t("admin_plugins.compose.description")}</span>
              <input className={inputCls} value={description} maxLength={1000} onChange={(e) => setDescription(e.target.value)} />
            </label>
          </div>
        ) : null}
        <label className="flex h-10 shrink-0 items-center gap-2.5 rounded-xl bg-secondary px-3 text-muted-foreground focus-within:ring-2 focus-within:ring-ring">
          <Search className="h-4 w-4 shrink-0" aria-hidden />
          <input
            type="search"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            // Enter in the search must not save the plugin.
            onKeyDown={(e) => e.key === "Enter" && e.preventDefault()}
            placeholder={t("admin_plugins.compose.search")}
            aria-label={t("admin_plugins.compose.search")}
            className="min-w-0 flex-1 bg-transparent text-sm text-foreground outline-none placeholder:text-muted-foreground"
          />
        </label>
        <div className="min-h-0 flex-1 space-y-5 overflow-y-auto">
          {found.map(({ kind, parts }) => (
            <fieldset key={kind}>
              <legend className="mb-2 text-[13px] font-semibold">
                {t(`admin_plugins.${kind === "skills" ? "skills" : "servers"}.title`)} <span className="font-normal tabular-nums text-muted-foreground">{t("admin_plugins.compose.chosen", { count: chosen[kind].length })}</span>
              </legend>
              <ul className="divide-y divide-border rounded-2xl border border-border">
                {parts.map((p) => {
                  const fixed = plugin?.fixed[kind].includes(p.id) ?? false;
                  return (
                    <li key={p.id}>
                      <label className={cn("flex items-center gap-3 px-4 py-2.5", fixed ? "opacity-70" : "cursor-pointer")}>
                        <input type="checkbox" className="h-4 w-4 shrink-0" checked={fixed || chosen[kind].includes(p.id)} disabled={fixed} onChange={() => toggle(kind, p.id)} />
                        <span className="min-w-0 flex-1">
                          <span className="block truncate text-[13px] font-medium" title={p.id}>
                            {p.label}
                          </span>
                          <span className="block truncate text-xs text-muted-foreground">{fixed ? t("admin_plugins.compose.fixed") : p.home}</span>
                        </span>
                      </label>
                    </li>
                  );
                })}
              </ul>
            </fieldset>
          ))}
          {found.length ? null : <p className="text-sm text-muted-foreground">{t("admin_plugins.search_empty", { q: query.trim() })}</p>}
        </div>
        {plugin ? <p className="shrink-0 text-xs text-muted-foreground">{t("admin_plugins.compose.hint")}</p> : null}
        {error ? (
          <p role="alert" className="shrink-0 text-sm text-destructive [overflow-wrap:anywhere]">
            {error}
          </p>
        ) : null}
        <div className="flex shrink-0 justify-end gap-2">
          <button type="button" className={ghostBtn} onClick={onClose} disabled={busy}>
            {t("admin_plugins.cancel")}
          </button>
          <button type="submit" className={solidBtn} disabled={busy || (named && !name.trim())}>
            {t(plugin ? "admin_plugins.settings.save" : "admin_plugins.compose.create")}
          </button>
        </div>
      </form>
    </Dialog>
  );
}
