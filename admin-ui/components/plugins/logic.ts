/**
 * Pure rules of the Plugins page: which agents use a plugin, names in the user's
 * language, catalog search and categories, and the outline of a skill's text.
 *
 * Role: keeps the components free of list logic. Ported from AION Desktop
 * (`ui/src/screens/plugins/{market-catalog,skill-outline}.ts`).
 */
import { getLocale } from "@/lib/i18n/i18n-store";
import type { MarketPlugin, MarketView, PluginItem, Translate } from "./api";

/** AION's own catalog: its entries are listed under "Verified by AION". */
export const AION_MARKET = "aion-plugins";
/** Anthropic's public catalog, shown with a neutral name. */
export const PUBLIC_MARKET = "claude-plugins-official";

/** Catalogs older than this are read again when the page opens. */
const STALE_AFTER_SECONDS = 24 * 3600;

// ── agents

/** True when `list` (ids of an agent, possibly `sql_*` patterns) contains `id`. */
function includes(list: readonly string[], id: string): boolean {
  return list.some((x) => x === id || (x.includes("*") && new RegExp(`^${x.split("*").map((s) => s.replace(/[.+?^${}()|[\]\\]/g, "\\$&")).join(".*")}$`).test(id)));
}

/** The lists an agent stores, and what a plugin is made of. */
export type Parts = Pick<PluginItem, "skills" | "mcp_servers" | "native_tool_groups">;
export const PARTS = ["skills", "mcp_servers", "native_tool_groups"] as const satisfies readonly (keyof Parts)[];

/** What a new agent starts with (each can be turned off): AION's own tools, the memory and the web. */
const STARTERS = ["aion", "mnemos", "web_search"];
export const starterPlugins = (plugins: PluginItem[]) => plugins.filter((p) => p.kind === "builtin" && STARTERS.includes(p.id));

/**
 * How much of `plugin` an agent uses. Agents store plain ids of the parts, so
 * one configured before plugins may have only some of them (`partial`).
 *
 * @param part look at this skill, server or native tool group only
 */
export function usage(agent: Parts, plugin: Parts, part?: string): "on" | "partial" | "off" {
  const parts = PARTS.flatMap((key) => plugin[key].filter((i) => !part || i === part).map((i) => includes(agent[key] ?? [], i)));
  if (!parts.some(Boolean)) return "off";
  return parts.every(Boolean) ? "on" : "partial";
}

/**
 * What an agent loses when `plugin` is turned off. A part can be in several plugins:
 * it stays when another plugin, wholly on and with something more than this one, needs
 * it. When that would keep everything, all goes: a switch must do something.
 * Same rule as `parts_to_remove` in `src/plugins/catalog.py`.
 */
export function partsToRemove(agent: Parts, plugin: PluginItem, plugins: PluginItem[]): Parts {
  const within = (p: Parts, q: Parts) => PARTS.every((key) => p[key].every((i) => q[key].includes(i)));
  const needing = plugins.filter((p) => p.id !== plugin.id && usage(agent, p) === "on" && !within(p, plugin));
  const gone = Object.fromEntries(PARTS.map((key) => [key, plugin[key].filter((i) => !needing.some((p) => p[key].includes(i)))])) as unknown as Parts;
  return PARTS.some((key) => gone[key].length) ? gone : plugin;
}

const hasLinks = (p: Pick<PluginItem, "linked">) => p.linked.skills.length + p.linked.mcp_servers.length > 0;

/** A plugin that is just one skill of the organisation: its page is the text of the skill. */
export const isSingleSkill = (p: Pick<PluginItem, "kind" | "skills" | "mcp_servers" | "linked">) => p.kind === "skill" && p.skills.length === 1 && !p.mcp_servers.length && !hasLinks(p);

/** Only skills that live in it: who manages skills can remove it. */
export const isOnlySkills = (p: PluginItem) => p.kind === "skill" && p.skills.length > 0 && !p.mcp_servers.length && !hasLinks(p);

/** The plugin a skill or server lives in, among those that show it. */
export const homeOf = (plugins: PluginItem[], key: "skills" | "mcp_servers", id: string) => plugins.find((p) => p[key].includes(id) && !p.linked[key].includes(id));

/** Plugins that use a part living in `p`. */
export const usedIn = (p: PluginItem, plugins: PluginItem[]) =>
  plugins.filter((x) => x.id !== p.id && (["skills", "mcp_servers"] as const).some((key) => x.linked[key].some((i) => p[key].includes(i) && !p.linked[key].includes(i))));

// ── texts

/** `texts` in the interface language, then English, then `fallback`. */
export const localized = (texts: Record<string, string> | undefined, fallback: string) => texts?.[getLocale()] ?? texts?.en ?? fallback;

export const pluginName = (p: PluginItem) => localized(p.i18n?.name, p.name);
export const pluginDescription = (p: PluginItem) => localized(p.i18n?.description, p.description);
export const entryName = (p: MarketPlugin) => p.display_name?.trim() || p.name;
export const entryDescription = (p: MarketPlugin) => localized(p.description_i18n, p.description);

/** Native tool groups with a name of their own; another one shows its id. */
const NATIVE = new Set(["mnemos", "web_research", "deep_research", "sql_query_memory"]);
export const nativeName = (id: string, t: Translate) => (NATIVE.has(id) ? t(`admin_plugins.native.${id}`) : id);
/** What a native tool group does; `fallback` for the unknown ones. */
export const nativeText = (id: string, t: Translate, fallback = "") => (NATIVE.has(id) ? t(`admin_profiles.tools.native_${id}`) : fallback);

/** Text with a number; the i18n store picks `<key>_one` or `<key>_other`. */
export const plural = (t: Translate, key: string, count: number) => t(`admin_plugins.${key}`, { count });

export const shortCommit = (sha: string) => sha.slice(0, 7);

/** Name of a marketplace: the two built-in ones have a label of their own. */
export function marketLabel(id: string, name: string | undefined, t: Translate): string {
  if (id === AION_MARKET) return t("admin_plugins.verified.title");
  return id === PUBLIC_MARKET ? t("admin_plugins.market.public_name") : (name ?? id);
}

// ── catalog

/** A catalog entry with its marketplace; `key` is `<marketplace>/<name>`. */
export interface MarketEntry {
  market: string;
  plugin: MarketPlugin;
  key: string;
}

export const entriesOf = (markets: MarketView[]): MarketEntry[] =>
  markets.flatMap((m) => (m.catalog?.plugins ?? []).map((plugin) => ({ market: m.id, plugin, key: `${m.id}/${plugin.name}` })));

export const isInstallable = (p: MarketPlugin) => p.source.kind !== "unsupported";

/** The installed plugin a catalog entry stands for: same marketplace and name. */
export const installedOf = (e: MarketEntry, plugins: PluginItem[]) =>
  plugins.find((p) => p.origin?.marketplace === e.market && p.origin.name === e.plugin.name);

/** True when the catalog has another version than the installed one (another commit, for plugins without versions). */
export function hasUpdate(p: PluginItem, e: MarketEntry): boolean {
  if (p.version && e.plugin.version) return p.version !== e.plugin.version;
  const source = e.plugin.source;
  return source.kind === "github" && !!source.commit && !!p.origin?.commit && source.commit !== p.origin.commit;
}

export const isStale = (markets: MarketView[]) => markets.some((m) => !m.catalog || Date.now() / 1000 - m.catalog.fetched_at > STALE_AFTER_SECONDS);

/** Lower-case, trimmed text without accents, for searching. */
const norm = (s: string) => s.toLowerCase().normalize("NFKD").replace(/\p{M}/gu, "").trim();

/** True when one of `texts` contains the query (an empty query matches). */
export const matches = (query: string, texts: (string | null | undefined)[]) => {
  const q = norm(query);
  return !q || texts.some((s) => s && norm(s).includes(q));
};

export const searchEntries = (entries: MarketEntry[], query: string) =>
  entries.filter(({ plugin: p }) => matches(query, [p.name, p.display_name, p.description, entryDescription(p), p.category, p.author, ...p.tags]));

export const searchPlugins = (plugins: PluginItem[], query: string) =>
  plugins.filter((p) => matches(query, [p.id, pluginName(p), pluginDescription(p), ...PARTS.flatMap((key) => p[key])]));

/** Categories, most populated first. */
export function categoriesOf(entries: MarketEntry[]): string[] {
  const counts = new Map<string, number>();
  for (const { plugin } of entries) if (plugin.category) counts.set(plugin.category, (counts.get(plugin.category) ?? 0) + 1);
  return [...counts.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0])).map(([c]) => c);
}

// ── skill text

/** Text without the frontmatter and the title, both already on the page. */
export const skillBody = (text: string) => text.replace(/^\uFEFF?---\r?\n[\s\S]*?\r?\n---\r?\n?/, "").replace(/^\s*# [^\n]*\n+/, "");

const plainHeading = (text: string) =>
  text
    .replace(/\[([^\]]*)\]\([^)]*\)/g, "$1")
    .replace(/[*_`~]/g, "")
    .trim();

/** Element id of a `##` heading, shared by the text and its outline. */
export const headingAnchor = (text: string) =>
  `skill-${
    plainHeading(text)
      .toLowerCase()
      .replace(/[^\p{Letter}\p{Number}]+/gu, "-")
      .replace(/^-+|-+$/g, "") || "section"
  }`;

/** The `##` headings, skipping fenced code (a `## comment` in a sample is not a section). */
export function skillOutline(body: string): { text: string; id: string }[] {
  const items = new Map<string, string>();
  let fence: string | null = null;
  for (const line of body.split("\n")) {
    const mark = /^\s{0,3}(```|~~~)/.exec(line)?.[1];
    if (mark) fence = fence === null ? mark : fence === mark ? null : fence;
    if (mark || fence) continue;
    const heading = /^##\s+(.+?)\s*#*\s*$/.exec(line)?.[1];
    if (heading && !items.has(headingAnchor(heading))) items.set(headingAnchor(heading), plainHeading(heading));
  }
  return [...items].map(([id, text]) => ({ id, text }));
}
