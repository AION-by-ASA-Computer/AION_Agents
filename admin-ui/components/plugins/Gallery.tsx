"use client";

/**
 * Lists of the Plugins page: the first page (a few boxes per section) and the
 * "Show all" page of one section, with category filters for the catalogs.
 *
 * What is installed and what can be added must not look alike: installed plugins are
 * compact rows on a tinted shelf, with the agents that use them; the others are large
 * boxes with logo, description and the button to add them. Presentational, ported
 * from AION Desktop (`PluginGallery`, `PluginTiles`, `SectionPage`, `MarketSection`).
 */
import { ArrowRight, BadgeCheck, CircleCheck, TriangleAlert } from "lucide-react";
import { useEffect, useMemo, useState, type ReactNode } from "react";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";
import { agentColor } from "./AgentPicker";
import { unavailableText, type Agent, type PluginItem } from "./api";
import { EntryGlyph, PluginGlyph } from "./glyph";
import { AION_MARKET, categoriesOf, entryDescription, entryName, isInstallable, isSingleSkill, pluginName, plural, searchEntries, usage, usedIn, type MarketEntry } from "./logic";
import { Bar, Current, Loading, PAGE, Section, Spinner } from "./parts";

export type SectionId = "installed" | "verified" | "market";

/** Boxes per section on the first page: two rows on a wide window. */
const PREVIEW = 6;
/** Entries of a catalog shown before "Show more". */
const PAGE_SIZE = 24;
const MAX_CHIPS = 10;
/** Agent marks on an installed row; "+N" stands for the others. */
const MAX_MARKS = 3;

/** A connector that ships with AION: nothing to download, only to set up. */
export interface Connector {
  id: string;
  name: string;
  description: string;
  /** Button label key: `set_up`, or `install` for one not in the installation yet. */
  action: "set_up" | "install";
  open: () => void;
}

/** What the lists need, the same for the two pages. */
export interface GalleryData {
  /** Installed plugins that survive the search, the organisation's own first. */
  installed: PluginItem[];
  /** All of them, also those the search leaves out. */
  plugins: PluginItem[];
  connectors: Connector[];
  /** Entries of AION's catalog and of the other marketplaces. */
  verified: MarketEntry[];
  market: MarketEntry[];
  agents: Agent[];
  icons: Record<string, string>;
  iconOf: (p: PluginItem) => string | undefined;
  requestIcons: (keys: string[]) => void;
  isInstalled: (e: MarketEntry) => boolean;
  /** Entry being downloaded: its button spins and the others wait. */
  pending: string | null;
  onInstall: (e: MarketEntry) => void;
  onOpenEntry: (e: MarketEntry) => void;
  onOpen: (p: PluginItem) => void;
  /** Super-admins only: catalogs are not shown to the others. */
  canInstall: boolean;
}

function InstalledRow({ plugin: p, data }: { plugin: PluginItem; data: GalleryData }) {
  const t = useT();
  const using = data.agents.filter((a) => usage(a, p) !== "off");
  const users = usedIn(p, data.plugins);
  const problem = p.damaged ? "damaged" : p.missing_settings.length ? "needs_setup" : null;
  return (
    <li>
      <button type="button" onClick={() => data.onOpen(p)} className="pl-row">
        <PluginGlyph plugin={p} icon={data.iconOf(p)} />
        <span className="min-w-0 flex-1">
          <span className="block truncate text-[14px] font-semibold leading-tight">{pluginName(p)}</span>
          {problem ? (
            <span className="mt-1 flex items-center gap-1.5 text-xs text-amber-800 dark:text-amber-300">
              <TriangleAlert className="h-3.5 w-3.5" aria-hidden />
              {t(`admin_plugins.${problem}`)}
            </span>
          ) : (
            <span className="mt-1 block truncate text-xs text-muted-foreground">
              {using.length ? plural(t, "agents.count", using.length) : t("admin_plugins.agents.zero")}
              {p.skills.length > 0 && !isSingleSkill(p) ? ` · ${plural(t, "skills_count", p.skills.length)}` : null}
              {users.length ? ` · ${t("admin_plugins.used_in", { names: users.map(pluginName).join(", ") })}` : null}
            </span>
          )}
        </span>
        <span aria-hidden className="pl-marks">
          {using.slice(0, MAX_MARKS).map((a) => (
            <span key={a.slug} style={agentColor(a.slug)} className="text-[11px] font-bold">
              {a.name.charAt(0).toUpperCase()}
            </span>
          ))}
          {using.length > MAX_MARKS ? <span className="more">+{using.length - MAX_MARKS}</span> : null}
        </span>
      </button>
    </li>
  );
}

const Shelf = ({ plugins, data }: { plugins: PluginItem[]; data: GalleryData }) => (
  <ul className="pl-shelf">
    {plugins.map((p) => (
      <InstalledRow key={p.id} plugin={p} data={data} />
    ))}
  </ul>
);

/** The name is a button stretched over the box; `action` sits above it, as a separate target. */
function Box({ glyph, name, verified, byline, description, action, onOpen }: { glyph: ReactNode; name: string; verified: boolean; byline?: string; description: string; action: ReactNode; onOpen: () => void }) {
  const t = useT();
  return (
    <li className="pl-box">
      <span aria-hidden className="pl-ghost">
        {glyph}
      </span>
      <span className="pl-logo">{glyph}</span>
      <h3 className="mt-4 flex items-center gap-1.5 text-[16px] font-semibold leading-tight tracking-[-0.01em]">
        <button type="button" onClick={onOpen} className="pl-hit truncate text-left">
          {name}
        </button>
        {verified ? <BadgeCheck className="h-4 w-4 shrink-0 text-primary" aria-label={t("admin_plugins.verified.badge")} /> : null}
      </h3>
      <p className="mt-1.5 line-clamp-3 text-[13.5px] leading-normal text-muted-foreground">{description}</p>
      <div className="mt-auto flex min-h-8 items-center justify-between gap-3 pt-4">
        <span className="min-w-0 truncate text-xs text-muted-foreground first-letter:uppercase">{byline}</span>
        <span className="relative z-[1] shrink-0">{action}</span>
      </div>
    </li>
  );
}

function ConnectorBox({ connector: c }: { connector: Connector }) {
  const t = useT();
  return (
    <Box
      glyph={<EntryGlyph name={c.id} />}
      name={c.name}
      verified
      byline={t("admin_plugins.builtin")}
      description={c.description}
      onOpen={c.open}
      action={
        <button type="button" onClick={c.open} className="pl-btn" aria-label={`${t(`admin_plugins.${c.action}`)}: ${c.name}`}>
          {t(`admin_plugins.${c.action}`)}
        </button>
      }
    />
  );
}

function EntryBox({ entry, data }: { entry: MarketEntry; data: GalleryData }) {
  const t = useT();
  const p = entry.plugin;
  const verified = entry.market === AION_MARKET;
  return (
    <Box
      glyph={<EntryGlyph name={p.name} icon={data.icons[entry.key]} />}
      name={entryName(p)}
      verified={verified}
      byline={[verified ? null : p.author, p.category].filter(Boolean).join(" · ")}
      description={entryDescription(p)}
      onOpen={() => data.onOpenEntry(entry)}
      action={
        data.isInstalled(entry) ? (
          <span className="inline-flex h-8 items-center gap-1.5 text-[13px] font-medium text-emerald-800 dark:text-emerald-300">
            <CircleCheck className="h-4 w-4" aria-hidden />
            {t("admin_plugins.installed_badge")}
          </span>
        ) : isInstallable(p) ? (
          <button type="button" onClick={() => data.onInstall(entry)} disabled={data.pending !== null} className="pl-btn" aria-label={`${t("admin_plugins.install")}: ${entryName(p)}`}>
            {data.pending === entry.key ? <Spinner /> : null}
            {t("admin_plugins.install")}
          </button>
        ) : (
          <span title={unavailableText(p, t)} className="inline-flex h-8 cursor-help items-center text-[13px] text-muted-foreground">
            {t("admin_plugins.unavailable")}
          </span>
        )
      }
    />
  );
}

/** "Show all" next to a section title. */
function ShowAll({ title, total, onClick }: { title: string; total: number; onClick: () => void }) {
  const t = useT();
  if (total <= PREVIEW) return null;
  return (
    <button type="button" onClick={onClick} aria-label={`${t("admin_plugins.show_all")}: ${title} (${total})`} className="pl-all">
      {t("admin_plugins.show_all")}
      <span className="tabular-nums text-muted-foreground">{total}</span>
      <ArrowRight aria-hidden />
    </button>
  );
}

/** First page. While searching, the sections without a match disappear. */
export function Gallery({ data, searching, loading, notices, onShowAll }: { data: GalleryData; searching: boolean; loading: boolean; notices: ReactNode; onShowAll: (s: SectionId) => void }) {
  const t = useT();
  const { installed, connectors, verified, market, isInstalled, requestIcons } = data;
  // What is still to install comes first: the rest is on the shelf above.
  const picked = useMemo(() => {
    const pick = (list: MarketEntry[], n: number) => [...list.filter((e) => !isInstalled(e) && isInstallable(e.plugin)), ...list.filter((e) => isInstalled(e) || !isInstallable(e.plugin))].slice(0, Math.max(0, n));
    return { verified: pick(verified, PREVIEW - connectors.length), market: pick(market, PREVIEW) };
  }, [verified, market, connectors.length, isInstalled]);
  useEffect(() => requestIcons([...picked.verified, ...picked.market].map((e) => e.key)), [picked, requestIcons]);

  const total = connectors.length + verified.length;
  return (
    <>
      {installed.length > 0 ? (
        <Section title={t("admin_plugins.installed.title")} aside={<ShowAll title={t("admin_plugins.installed.title")} total={installed.length} onClick={() => onShowAll("installed")} />}>
          <Shelf plugins={installed.slice(0, PREVIEW)} data={data} />
        </Section>
      ) : null}
      {notices}
      {total > 0 ? (
        <Section title={t("admin_plugins.verified.title")} lead={t("admin_plugins.verified.lead")} aside={<ShowAll title={t("admin_plugins.verified.title")} total={total} onClick={() => onShowAll("verified")} />}>
          <ul className="pl-grid">
            {connectors.slice(0, PREVIEW).map((c) => (
              <ConnectorBox key={c.id} connector={c} />
            ))}
            {picked.verified.map((e) => (
              <EntryBox key={e.key} entry={e} data={data} />
            ))}
          </ul>
        </Section>
      ) : null}
      {data.canInstall && (market.length > 0 || !searching) ? (
        <Section title={t("admin_plugins.market.title")} lead={t("admin_plugins.market.lead")} aside={<ShowAll title={t("admin_plugins.market.title")} total={market.length} onClick={() => onShowAll("market")} />}>
          {market.length > 0 ? (
            <ul className="pl-grid">
              {picked.market.map((e) => (
                <EntryBox key={e.key} entry={e} data={data} />
              ))}
            </ul>
          ) : loading ? (
            <Loading>{t("admin_plugins.market.loading")}</Loading>
          ) : (
            <p className="text-[13.5px] text-muted-foreground">{t("admin_plugins.market.none")}</p>
          )}
        </Section>
      ) : null}
    </>
  );
}

/** Whole catalog: category chips, boxes a page at a time. */
function Catalog({ entries, before, query, data, empty }: { entries: MarketEntry[]; before: Connector[]; query: string; data: GalleryData; empty: ReactNode }) {
  const t = useT();
  const [category, setCategory] = useState<string | null>(null);
  const [limit, setLimit] = useState(PAGE_SIZE);
  const categories = useMemo(() => categoriesOf(entries).slice(0, MAX_CHIPS), [entries]);
  const searching = query.trim() !== "";
  // A category that vanished with a refresh must not leave the page empty.
  const chosen = !searching && category && categories.includes(category) ? category : null;
  const found = useMemo(() => searchEntries(entries, query).filter((e) => !chosen || e.plugin.category === chosen), [entries, query, chosen]);
  const shown = useMemo(() => found.slice(0, limit), [found, limit]);
  const { requestIcons } = data;
  useEffect(() => requestIcons(shown.map((e) => e.key)), [shown, requestIcons]);
  const first = chosen ? [] : before;
  return (
    <>
      {searching || categories.length < 2 ? null : (
        <div role="group" aria-label={t("admin_plugins.market.categories")} className="mb-5 flex flex-wrap gap-1.5">
          {[null, ...categories].map((c) => (
            <button
              key={c ?? "*"}
              type="button"
              aria-pressed={chosen === c}
              onClick={() => {
                setCategory(c);
                setLimit(PAGE_SIZE);
              }}
              className={cn("focus-ring h-8 cursor-pointer rounded-full px-3.5 text-[13px] font-medium capitalize transition-colors", chosen === c ? "bg-foreground text-background" : "bg-foreground/[0.06] text-foreground/80 hover:bg-foreground/10")}
            >
              {c ?? t("admin_plugins.market.all")}
            </button>
          ))}
        </div>
      )}
      {first.length + shown.length === 0 ? (
        empty
      ) : (
        <ul className="pl-grid">
          {first.map((c) => (
            <ConnectorBox key={c.id} connector={c} />
          ))}
          {shown.map((e) => (
            <EntryBox key={e.key} entry={e} data={data} />
          ))}
        </ul>
      )}
      {found.length > shown.length ? (
        <div className="mt-6 flex justify-center">
          <button type="button" onClick={() => setLimit((n) => n + PAGE_SIZE)} className="pl-btn">
            {t("admin_plugins.market.more", { count: found.length - shown.length })}
          </button>
        </div>
      ) : null}
    </>
  );
}

/** True for what the organisation added by itself, outside the catalogs. */
export const isOwn = (p: PluginItem) =>
  p.kind === "skill" || (p.kind === "installed" ? p.origin?.kind !== "market" : p.kind === "server" && p.server_kinds.some((k) => k === "custom" || k === "manual"));

/** "Show all" page of one section; `search` is the gallery's field, filtering this section only. */
export function SectionPage({ section, data, query, search, tools, notices, onBack }: { section: SectionId; data: GalleryData; query: string; search: ReactNode; tools: ReactNode; notices: ReactNode; onBack: () => void }) {
  const t = useT();
  const title = t(`admin_plugins.${section}.title`);
  const empty = <p role="status" className="text-[13.5px] text-muted-foreground">{t("admin_plugins.search_empty", { q: query.trim() })}</p>;
  const groups = [
    { key: "own", plugins: data.installed.filter(isOwn) },
    { key: "others", plugins: data.installed.filter((p) => !isOwn(p)) },
  ].filter((g) => g.plugins.length > 0);
  return (
    <>
      <Bar onBack={onBack} actions={tools}>
        <Current>{title}</Current>
      </Bar>
      <div className={cn(PAGE, "pb-20 pt-8")}>
        <header className="mb-6 flex flex-wrap items-end justify-between gap-x-6 gap-y-4">
          <div className="min-w-0 flex-1 basis-[320px]">
            <h1 className="text-[24px] font-bold tracking-[-0.025em]">{title}</h1>
            {section === "installed" ? null : <p className="mt-1 max-w-[68ch] text-[14px] text-muted-foreground">{t(`admin_plugins.${section}.lead`)}</p>}
          </div>
          <div className="w-full sm:w-[300px]">{search}</div>
        </header>
        {notices}
        {section !== "installed" ? (
          <Catalog entries={section === "verified" ? data.verified : data.market} before={section === "verified" ? data.connectors : []} query={query} data={data} empty={empty} />
        ) : groups.length === 0 ? (
          empty
        ) : (
          groups.map((g) => (
            <Section key={g.key} title={t(`admin_plugins.installed.${g.key}`)} count={g.plugins.length}>
              <Shelf plugins={g.plugins} data={data} />
            </Section>
          ))
        )}
      </div>
    </>
  );
}
