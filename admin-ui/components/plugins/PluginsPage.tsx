"use client";

/**
 * Plugins page of the admin panel (`/plugins`): the former Skill page and MCP Hub in
 * one place, with the marketplace of AION Desktop.
 *
 * Role: owns the data (plugins, agents, catalogs), what is open and the dialogs. Three
 * levels, one at a time: `Gallery`, `SectionPage` ("Show all"), and a detail page
 * (`PluginReader`, `MarketEntryView` or `SkillEditor`). The lists stay mounted, hidden,
 * under a detail page, so filters and scroll position survive.
 *
 * New servers are installed only as plugins; those installed before keep working and
 * are listed as plugins, with their own dialogs (`LegacyDialogs`, state in `useHub`).
 */
import { Blocks, FilePlus2, FileUp, FolderGit2, PackagePlus, RefreshCw, Search, Server, Store } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { McpIntegrityBanner } from "@/components/McpIntegrityBanner";
import { serverStatus, useHub } from "@/components/hub/useHub";
import { downloadSkill } from "@/components/skills/useSkills";
import { cn } from "@/lib/cn";
import { useCanWrite } from "@/lib/auth/admin-access";
import { useT } from "@/lib/i18n/use-t";
import { AddMenu, type AddItem } from "./AddMenu";
import { errorText, PluginError, pluginsApi, type Agent, type MarketView, type PluginDetail, type PluginItem, type Preview } from "./api";
import { ComposeDialog } from "./ComposeDialog";
import { InstallDialog, LinkDialog, MarketsDialog, McpDialog, RemoveDialog, type Target } from "./dialogs";
import { Gallery, isOwn, SectionPage, type Connector, type GalleryData, type SectionId } from "./Gallery";
import { LegacyDialogs } from "./LegacyDialogs";
import { AION_MARKET, entriesOf, hasUpdate, homeOf, installedOf, isInstallable, isSingleSkill, marketLabel, matches, pluginName, searchEntries, searchPlugins, usage, usedIn, type MarketEntry } from "./logic";
import { MarketEntryView } from "./MarketEntryView";
import { Loading, PAGE, Problem, scrollerOf } from "./parts";
import { PluginReader } from "./PluginReader";
import { SkillEditor } from "./SkillEditor";
import { useMarket } from "./use-market";
import "./plugins.css";

/** The detail page on top of the lists. */
type Detail = { kind: "plugin"; id: string; skill?: string } | { kind: "entry"; entry: MarketEntry } | { kind: "editor"; skill: string | null; into?: Target };

/** Curated connectors whose catalog plugin has another name. */
const SAME_AS: Record<string, string> = { mssql: "sqlserver" };
/** Name without separators: connectors use `_`, catalogs `-`. */
const bare = (name: string) => name.toLowerCase().replace(/[^a-z0-9]/g, "");

export function PluginsPage() {
  const t = useT();
  const hub = useHub();
  const skillsArea = useCanWrite("skills");
  const pluginsArea = useCanWrite("plugins");
  const canSkills = skillsArea || pluginsArea;

  const [plugins, setPlugins] = useState<PluginItem[] | null>(null);
  const [agents, setAgents] = useState<Agent[]>([]);
  const [canInstall, setCanInstall] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [detail, setDetail] = useState<Detail | null>(null);
  const [section, setSection] = useState<SectionId | null>(null);
  const [query, setQuery] = useState("");
  const [dialog, setDialog] = useState<"link" | "mcp" | "sources" | "create" | "content" | null>(null);
  /** Plugin the open dialog, or the chosen file, adds to; none on the first page. */
  const [into, setInto] = useState<Target | undefined>();
  const [preview, setPreview] = useState<Preview | null>(null);
  const [removing, setRemoving] = useState<PluginItem | null>(null);
  const [uploading, setUploading] = useState(false);
  /** Entry being downloaded, by key. */
  const [pending, setPending] = useState<string | null>(null);
  const market = useMarket(canInstall);
  const { requestIcons, icons, markets } = market;
  const root = useRef<HTMLDivElement>(null);
  const file = useRef<HTMLInputElement>(null);
  /** Scroll position of the gallery and of the section page. */
  const scrolls = useRef({ gallery: 0, section: 0 });

  const { setToast } = hub;
  const fail = useCallback((e: unknown) => setToast({ message: errorText(e, t), variant: "error" }), [setToast, t]);
  const say = (message: string) => setToast({ message, variant: "success" });

  /** Read plugins and agents again; called on mount and after every change. */
  const load = useCallback(async () => {
    try {
      const [list, agentList] = await Promise.all([pluginsApi.list(), pluginsApi.agents()]);
      setPlugins(list.items);
      setCanInstall(list.can_install);
      setAgents(agentList);
      setLoadError(null);
      return list.items;
    } catch (e) {
      setLoadError(errorText(e, t));
      return null;
    }
  }, [t]);
  useEffect(() => {
    // State is written only after the awaited calls.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [load]);

  // The settings dialog of an older server closed: its name may have changed.
  const editing = hub.editing !== null;
  const wasEditing = useRef(false);
  useEffect(() => {
    if (wasEditing.current && !editing) void load();
    wasEditing.current = editing;
  }, [editing, load]);

  useEffect(() => requestIcons((plugins ?? []).filter((p) => p.kind === "installed").map((p) => p.id)), [plugins, requestIcons]);

  // ── navigation

  const scrollTo = (top: number) => requestAnimationFrame(() => scrollerOf(root.current)?.scrollTo({ top }));
  const remember = () => {
    if (!detail) scrolls.current[section ? "section" : "gallery"] = scrollerOf(root.current)?.scrollTop ?? 0;
  };
  const open = (d: Detail) => {
    remember();
    setDetail(d);
  };
  const back = () => {
    setDetail(null);
    scrollTo(scrolls.current[section ? "section" : "gallery"]);
  };
  /** A plugin of one own skill opens on the text of the skill. */
  const pluginDetail = (p: Pick<PluginItem, "id" | "kind" | "skills" | "mcp_servers" | "linked">, skill?: string): Detail => ({ kind: "plugin", id: p.id, skill: skill ?? (isSingleSkill(p) ? p.skills[0] : undefined) });

  // ── actions

  /** Downloads or reads a plugin and opens its preview. */
  const stage = async (job: Promise<Preview>) => {
    try {
      setPreview(await job);
    } catch (e) {
      fail(e);
    }
  };
  const stageEntry = async (e: MarketEntry) => {
    setInto(undefined);
    setPending(e.key);
    await stage(pluginsApi.stage({ market: e.market, name: e.plugin.name }));
    setPending(null);
  };
  const upload = async (f: File) => {
    setUploading(true);
    await stage(pluginsApi.stageFile(f, into?.id));
    setUploading(false);
  };
  const installed = async (p: PluginDetail) => {
    setPreview(null);
    say(into ? t("admin_plugins.into.done", { name: into.name }) : t("admin_plugins.installed_done", { name: p.name }));
    hub.refreshAll();
    await load();
    remember();
    setDetail(pluginDetail(p));
  };
  const remove = async (p: PluginItem) => {
    if (canInstall) await pluginsApi.remove(p.id);
    else {
      // Skill by skill: check first, or the plugin could be left with half of them.
      const users = (await pluginsApi.agents()).filter((a) => usage(a, p) !== "off");
      if (users.length) throw new PluginError("plugin_in_use", "", users.map((a) => a.name));
      await pluginsApi.removeSkills(p.skills);
    }
    setRemoving(null);
    say(t("admin_plugins.removed_done", { name: pluginName(p) }));
    hub.refreshAll();
    await load();
    back();
  };
  /** Plugin created, or its content changed. */
  const composed = async (p: PluginDetail) => {
    setDialog(null);
    say(t(dialog === "create" ? "admin_plugins.compose.created" : "admin_plugins.compose.saved", { name: p.name }));
    await load();
    remember();
    setDetail(pluginDetail(p));
  };
  const refreshAll = async () => {
    hub.refreshAll();
    const [list, catalogs] = await Promise.all([load(), canInstall ? market.refresh() : []]);
    if (list && catalogs) say(t("admin_plugins.refreshed"));
    else setToast({ message: t("admin_plugins.refresh_failed"), variant: "error" });
  };

  // ── lists

  /** Connectors shipped with AION still without the organisation's app: listed as things to set up. */
  const waiting = useMemo(() => hub.rows.filter((r) => r.connector?.preinstalled && serverStatus(r) === "oauth"), [hub.rows]);
  const entries = useMemo(() => entriesOf(markets ?? []), [markets]);
  const connectors = useMemo((): Connector[] => {
    const text = (v: unknown) => String(v ?? "");
    const toSetUp = waiting.map(
      (r): Connector => ({
        id: text(r.connector?.id),
        name: text(r.connector?.title) || r.name,
        description: text(r.connector?.description),
        action: "set_up",
        open: () => void hub.openConfig(r.name, r.config as Record<string, unknown>),
      }),
    );
    if (!canInstall || !markets || !hub.installedLoaded) return toSetUp;
    // Curated connectors no catalog plugin stands for yet.
    const covered = new Set(entries.filter((e) => isInstallable(e.plugin)).map((e) => bare(e.plugin.name)));
    const others = hub.featured.filter((c) => {
      const row = c as Record<string, unknown>;
      return !row.preinstalled && !hub.findInstalledCatalog(c) && !covered.has(SAME_AS[c.id] ?? bare(c.id));
    });
    return [
      ...toSetUp,
      ...others.map((c): Connector => {
        const row = c as Record<string, unknown>;
        return {
          id: c.id,
          name: text(row.title) || c.id,
          description: text(row.description),
          action: "install",
          open: () => void hub.installFromCatalog(c.id, row).then((ok) => ok && void load()),
        };
      }),
    ];
  }, [waiting, canInstall, markets, entries, hub, load]);

  const shown = useMemo(() => {
    const hidden = new Set(waiting.map((r) => r.name));
    // The name its catalog gives it ("ClickUp"), the same before and after installing.
    const names = new Map(entries.map((e) => [e.key, e.plugin.display_name]));
    const list = (plugins ?? [])
      .filter((p) => !(p.mcp_servers.length === 1 && !p.skills.length && hidden.has(p.mcp_servers[0])))
      .map((p) => ({ ...p, name: names.get(`${p.origin?.marketplace}/${p.origin?.name}`) || p.name }));
    return searchPlugins([...list.filter(isOwn), ...list.filter((p) => !isOwn(p))], query);
  }, [plugins, waiting, entries, query]);
  const isInstalled = useCallback((e: MarketEntry) => installedOf(e, plugins ?? []) !== undefined, [plugins]);
  const verified = useMemo(() => entries.filter((e) => e.market === AION_MARKET), [entries]);
  const others = useMemo(() => entries.filter((e) => e.market !== AION_MARKET), [entries]);
  const found = {
    installed: shown,
    connectors: connectors.filter((c) => matches(query, [c.name, c.description, c.id])),
    verified: searchEntries(verified, query),
    market: searchEntries(others, query),
  };
  const data: GalleryData = {
    ...found,
    plugins: plugins ?? [],
    agents,
    icons,
    iconOf: (p) => icons[p.id],
    requestIcons,
    isInstalled,
    pending,
    onInstall: (e) => void stageEntry(e),
    onOpenEntry: (entry) => {
      const p = installedOf(entry, plugins ?? []);
      open(p ? pluginDetail(p) : { kind: "entry", entry });
    },
    onOpen: (p) => open(pluginDetail(p)),
    canInstall,
  };

  const current = detail?.kind === "plugin" ? plugins?.find((p) => p.id === detail.id) : undefined;
  const update = current && entries.find((e) => installedOf(e, [current]) && isInstallable(e.plugin) && hasUpdate(current, e));

  // ── view

  /** Entries of the menu "Add", the same in a plugin; `create` is added on the first page. */
  const addItems: AddItem[] = [
    ...(canInstall
      ? [
          { id: "link", icon: FolderGit2 },
          { id: "file", icon: FileUp },
          { id: "mcp", icon: Server },
        ]
      : []),
    ...(canInstall && hub.customConfig?.enabled ? [{ id: "package", icon: PackagePlus }] : []),
    ...(canSkills ? [{ id: "skill", icon: FilePlus2 }] : []),
  ];
  /** Starts what was chosen there: inside `target`, or as a plugin of its own. */
  const add = (id: string, target?: Target) => {
    setInto(target);
    if (id === "file") file.current?.click();
    else if (id === "package") hub.setCustomUploadOpen(true);
    else if (id === "skill") open({ kind: "editor", skill: null, into: target });
    else setDialog(id as "link" | "mcp" | "create");
  };
  const search = (
    <label className="flex h-10 w-full items-center gap-2.5 rounded-[13px] bg-foreground/[0.06] px-3.5 text-muted-foreground transition-colors focus-within:bg-foreground/[0.04] focus-within:ring-2 focus-within:ring-ring">
      <Search className="h-4 w-4 shrink-0" aria-hidden />
      <input
        type="search"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        placeholder={t("admin_plugins.search")}
        aria-label={t("admin_plugins.search")}
        className="min-w-0 flex-1 bg-transparent text-[14px] text-foreground outline-none placeholder:text-muted-foreground"
      />
    </label>
  );
  const tools = (
    <>
      <button type="button" onClick={() => void refreshAll()} disabled={market.refreshing} className="pl-btn tall">
        <RefreshCw className={cn(market.refreshing && "motion-safe:animate-spin")} aria-hidden />
        {t("admin_plugins.refresh")}
      </button>
      {canInstall ? (
        <button type="button" onClick={() => setDialog("sources")} disabled={!markets} title={t("admin_plugins.sources.lead")} className="pl-btn tall">
          <Store aria-hidden />
          {t("admin_plugins.sources.button")}
        </button>
      ) : null}
    </>
  );
  /** Catalogs that could not be read; the last copy, if any, stays visible. */
  const failures = (list: MarketView[]) =>
    list
      .filter((m) => m.error)
      .map((m) => (
        <p key={m.id} role="status" className="mb-4 rounded-2xl bg-amber-500/12 px-4 py-3 text-[13px] text-amber-900 dark:text-amber-100">
          {t("admin_plugins.market.refresh_failed", { name: marketLabel(m.id, m.catalog?.name, t), error: errorText(new PluginError(m.error ?? ""), t) })}
        </p>
      ));
  const integrity = canInstall ? (
    <McpIntegrityBanner
      className="mb-6"
      onRepaired={() => {
        hub.refreshAll();
        void load();
      }}
    />
  ) : null;

  let page = null;
  if (detail?.kind === "editor") {
    page = (
      <SkillEditor
        name={detail.skill}
        into={detail.into}
        onSaved={async (name) => {
          say(t("admin_skills.toast.saved"));
          const owner = homeOf((await load()) ?? [], "skills", name);
          if (owner) setDetail(pluginDetail(owner, name));
          else back();
        }}
        onClose={() => {
          const owner = detail.into ? plugins?.find((p) => p.id === detail.into?.id) : detail.skill ? homeOf(plugins ?? [], "skills", detail.skill) : undefined;
          if (owner) setDetail(pluginDetail(owner, detail.skill ?? undefined));
          else back();
        }}
      />
    );
  } else if (detail?.kind === "entry") {
    page = <MarketEntryView entry={detail.entry} icon={icons[detail.entry.key]} agents={agents} onBack={back} onInstalled={(p) => void installed(p)} />;
  } else if (detail && current) {
    page = (
      <PluginReader
        plugin={shown.find((p) => p.id === current.id) ?? current}
        skill={detail.skill}
        icon={icons[current.id]}
        agents={agents}
        hub={hub}
        updatable={!!update}
        updating={pending !== null}
        onUpdate={() => update && void stageEntry(update)}
        onBack={back}
        onOpenSkill={(skill) => setDetail({ kind: "plugin", id: current.id, skill })}
        onEditSkill={(skill) => setDetail({ kind: "editor", skill })}
        onExportSkill={(skill) => void downloadSkill(skill).catch(fail)}
        onRemove={() => setRemoving(current)}
        addItems={current.extensible && current.manageable && !current.damaged ? addItems : []}
        onAdd={(id) => add(id, { id: current.id, name: pluginName(current) })}
        adding={uploading}
        onCompose={canInstall && current.extensible && !current.damaged ? () => setDialog("content") : undefined}
        users={usedIn(current, plugins ?? []).map(pluginName)}
        onAgentChanged={(saved) => setAgents((list) => list.map((a) => (a.slug === saved.slug ? saved : a)))}
        onChanged={() => void load()}
      />
    );
  }
  const searching = query.trim() !== "";
  const nothing = searching && Object.values(found).every((list) => list.length === 0);
  const pageKey = detail && page ? (detail.kind === "entry" ? detail.entry.key : detail.kind === "editor" ? `edit/${detail.skill}` : `${detail.id}/${detail.skill ?? ""}`) : null;

  return (
    <>
      {/* `@container`: the narrow rules follow this page's width, not the window's. */}
      <div ref={root} className="@container">
        {page ? (
          <div key={pageKey} className="plugins-view">
            {page}
          </div>
        ) : null}
        {section && plugins ? (
          <div className={page ? "hidden" : undefined}>
            <SectionPage
              key={section}
              section={section}
              data={data}
              query={query}
              search={search}
              tools={tools}
              notices={section === "installed" ? integrity : failures((markets ?? []).filter((m) => (m.id === AION_MARKET) === (section === "verified")))}
              onBack={() => {
                setSection(null);
                scrollTo(scrolls.current.gallery);
              }}
            />
          </div>
        ) : null}
        <div className={page || section ? "hidden" : cn(PAGE, "plugins-view pb-16 pt-2")}>
          <header className="mb-9">
            <div className="flex flex-wrap items-end gap-x-6 gap-y-4">
              <div className="min-w-0 flex-1 basis-[300px]">
                <h1 className="text-2xl font-semibold tracking-[-0.02em] sm:text-[28px]">{t("admin_plugins.title")}</h1>
                <p className="mt-1 max-w-[62ch] text-sm text-muted-foreground">{t("admin_plugins.lead")}</p>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                {tools}
                <AddMenu items={canInstall ? [{ id: "create", icon: Blocks }, ...addItems] : addItems} busy={uploading} onSelect={(id) => add(id)} />
              </div>
            </div>
            <div className="mt-5">{search}</div>
          </header>
          {loadError ? (
            <Problem onRetry={() => void load()}>{loadError}</Problem>
          ) : !plugins ? (
            <Loading>{t("admin_plugins.loading")}</Loading>
          ) : nothing ? (
            <p role="status" className="text-[13.5px] text-muted-foreground">
              {t("admin_plugins.search_empty", { q: query.trim() })}
            </p>
          ) : (
            <Gallery
              data={data}
              searching={searching}
              loading={markets === null || market.refreshing}
              notices={
                <div className="mt-8 empty:hidden">
                  {integrity}
                  {failures(markets ?? [])}
                </div>
              }
              onShowAll={(s) => {
                remember();
                setSection(s);
              }}
            />
          )}
        </div>
      </div>

      <input
        ref={file}
        type="file"
        accept=".zip,.skill,.md"
        hidden
        aria-hidden
        onChange={(e) => {
          const chosen = e.target.files?.[0];
          e.target.value = ""; // the same file can be chosen again
          if (chosen) void upload(chosen);
        }}
      />
      {dialog === "link" || dialog === "mcp"
        ? (() => {
            const StageDialog = dialog === "link" ? LinkDialog : McpDialog;
            return (
              <StageDialog
                into={into}
                onStaged={(p) => {
                  setDialog(null);
                  setPreview(p);
                }}
                onClose={() => setDialog(null)}
              />
            );
          })()
        : null}
      {dialog === "sources" && markets ? <MarketsDialog markets={markets} onChanged={market.setMarkets} onClose={() => setDialog(null)} /> : null}
      {dialog === "create" || (dialog === "content" && current) ? (
        <ComposeDialog plugin={dialog === "content" ? current : undefined} plugins={plugins ?? []} onSaved={(p) => void composed(p)} onClose={() => setDialog(null)} />
      ) : null}
      {preview ? (
        <InstallDialog
          preview={preview}
          into={into}
          agents={agents}
          onInstalled={(p) => void installed(p)}
          onClose={() => {
            pluginsApi.discard(preview.staging_id);
            setPreview(null);
          }}
        />
      ) : null}
      {removing ? <RemoveDialog name={pluginName(removing)} skill={isSingleSkill(removing)} linked={removing.linked.skills.length + removing.linked.mcp_servers.length > 0} onConfirm={() => remove(removing)} onClose={() => setRemoving(null)} /> : null}
      <LegacyDialogs hub={hub} into={into?.id} onChanged={() => void load()} />
    </>
  );
}
