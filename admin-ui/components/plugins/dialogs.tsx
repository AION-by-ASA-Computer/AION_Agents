"use client";

/**
 * Dialogs of the Plugins page: GitHub link, MCP server by hand, marketplaces, the
 * confirmation before an install and the one before a removal.
 *
 * Everything new goes through the same preview (`Preview`): the backend stages the
 * files, `InstallDialog` shows exactly what they contain and only then installs them.
 */
import { AlertTriangle, FolderGit2, PackagePlus, Server, Store, Trash2 } from "lucide-react";
import { useState, type FormEvent, type ReactNode } from "react";
import { Dialog } from "@/components/profiles/Dialog";
import { dangerBtn, ghostBtn, inputCls, solidBtn } from "@/components/ui/classes";
import { cn } from "@/lib/cn";
import { useCanWrite } from "@/lib/auth/admin-access";
import { useT } from "@/lib/i18n/use-t";
import { errorText, pluginsApi, type Agent, type MarketView, type PluginDetail, type Preview, type Translate } from "./api";
import { marketLabel, plural, PUBLIC_MARKET } from "./logic";
import { Spinner } from "./parts";
import { ServerHead } from "./ServerList";

/** Runs an async action with its busy flag and error text. */
function useAction() {
  const t = useT();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const run = async (action: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (e) {
      setError(errorText(e, t));
    } finally {
      setBusy(false);
    }
  };
  return { t, busy, error, run };
}

const ErrorLine = ({ text }: { text: string | null }) =>
  text ? (
    <p role="alert" className="text-sm text-destructive [overflow-wrap:anywhere]">
      {text}
    </p>
  ) : null;

/** Cancel and confirm buttons at the foot of a form. */
function Buttons({ busy, disabled, label, onClose, danger = false }: { busy: boolean; disabled?: boolean; label: string; onClose: () => void; danger?: boolean }) {
  const t = useT();
  return (
    <div className="flex justify-end gap-2">
      <button type="button" className={ghostBtn} onClick={onClose} disabled={busy}>
        {t("admin_plugins.cancel")}
      </button>
      <button type="submit" className={danger ? dangerBtn : solidBtn} disabled={busy || disabled}>
        {busy ? <Loading /> : null}
        {label}
      </button>
    </div>
  );
}

const Loading = () => (
  <span className="[&>svg]:h-3.5 [&>svg]:w-3.5">
    <Spinner />
  </span>
);

const onSubmit = (action: () => void) => (e: FormEvent) => {
  e.preventDefault();
  action();
};

/** The plugin something is added to; without one it becomes a plugin of its own. */
export type Target = Pick<PluginDetail, "id" | "name">;

interface StageProps {
  into?: Target;
  onStaged: (p: Preview) => void;
  onClose: () => void;
}

/** Title of a dialog, with the plugin it adds to. */
const titleFor = (t: Translate, key: string, into?: Target) => (into ? t("admin_plugins.into.title", { what: t(key), name: into.name }) : t(key));

/** Downloads the plugin at a GitHub link; `onStaged` opens the preview. */
export function LinkDialog({ into, onStaged, onClose }: StageProps) {
  const { t, busy, error, run } = useAction();
  const [link, setLink] = useState("");
  return (
    <Dialog title={titleFor(t, "admin_plugins.add.link", into)} description={t("admin_plugins.link.lead")} icon={<FolderGit2 />} closeLabel={t("admin_plugins.cancel")} onClose={onClose} className="max-w-xl">
      <form className="flex flex-col gap-4" onSubmit={onSubmit(() => void run(async () => onStaged(await pluginsApi.stage({ link: link.trim(), plugin: into?.id }))))}>
        <label className="flex flex-col gap-1.5">
          <span className="text-sm font-medium">{t("admin_plugins.link.label")}</span>
          <input autoFocus className={cn(inputCls, "font-mono")} value={link} onChange={(e) => setLink(e.target.value)} placeholder="https://github.com/owner/repo/tree/main/plugins/name" spellCheck={false} />
          <span className="text-xs text-muted-foreground">{t("admin_plugins.link.hint")}</span>
        </label>
        <ErrorLine text={error} />
        <Buttons busy={busy} disabled={!link.trim()} label={t("admin_plugins.continue")} onClose={onClose} />
      </form>
    </Dialog>
  );
}

/** One MCP server by name and JSON: the backend wraps it in a plugin. */
export function McpDialog({ into, onStaged, onClose }: StageProps) {
  const { t, busy, error, run } = useAction();
  const [name, setName] = useState("");
  const [mcp, setMcp] = useState("");
  return (
    <Dialog title={titleFor(t, "admin_plugins.add.mcp", into)} description={t("admin_plugins.mcp.lead")} icon={<Server />} closeLabel={t("admin_plugins.cancel")} onClose={onClose} className="max-w-xl">
      <form className="flex flex-col gap-4" onSubmit={onSubmit(() => void run(async () => onStaged(await pluginsApi.stage({ name: name.trim(), mcp, plugin: into?.id }))))}>
        <label className="flex flex-col gap-1.5">
          <span className="text-sm font-medium">{t("admin_plugins.mcp.name")}</span>
          <input autoFocus className={inputCls} value={name} onChange={(e) => setName(e.target.value)} placeholder="github" />
        </label>
        <label className="flex flex-col gap-1.5">
          <span className="text-sm font-medium">{t("admin_plugins.mcp.config")}</span>
          <textarea className={cn(inputCls, "h-40 font-mono text-xs")} value={mcp} onChange={(e) => setMcp(e.target.value)} placeholder={'{"url": "https://example.com/mcp"}'} spellCheck={false} />
          <span className="text-xs text-muted-foreground">{t("admin_plugins.mcp.hint")}</span>
        </label>
        <ErrorLine text={error} />
        <Buttons busy={busy} disabled={!name.trim() || !mcp.trim()} label={t("admin_plugins.continue")} onClose={onClose} />
      </form>
    </Dialog>
  );
}

/** Followed marketplaces: see, add by repository, stop following (their plugins stay). */
export function MarketsDialog({ markets, onChanged, onClose }: { markets: MarketView[]; onChanged: (m: MarketView[]) => void; onClose: () => void }) {
  const { t, busy, error, run } = useAction();
  const [repo, setRepo] = useState("");
  const add = () =>
    run(async () => {
      const added = await pluginsApi.addMarket(repo.trim());
      onChanged([...markets, added]);
      setRepo("");
    });
  const remove = (id: string) =>
    run(async () => {
      await pluginsApi.removeMarket(id);
      onChanged(markets.filter((m) => m.id !== id));
    });
  return (
    <Dialog title={t("admin_plugins.sources.title")} description={t("admin_plugins.sources.lead")} icon={<Store />} closeLabel={t("admin_plugins.close")} onClose={onClose} className="max-w-xl">
      <div className="flex flex-col gap-4">
        <ul className="divide-y divide-border rounded-xl border border-border">
          {markets.map((m) => {
            const label = marketLabel(m.id, m.catalog?.name, t);
            const removeLabel = t("admin_plugins.sources.remove", { name: label });
            return (
              <li key={m.id} className="flex items-center gap-3 px-3.5 py-2.5">
                <div className="min-w-0 flex-1">
                  <p className="truncate text-[13.5px] font-semibold">{label}</p>
                  <p className="truncate text-xs text-muted-foreground">
                    {m.id === PUBLIC_MARKET ? t("admin_plugins.market.public_text") : m.repo}
                    {m.catalog ? ` · ${plural(t, "plugins_count", m.catalog.plugins.length)}` : null}
                  </p>
                </div>
                {m.builtin ? (
                  <span className="shrink-0 rounded-full bg-muted px-2.5 py-1 text-xs font-medium text-muted-foreground">{t("admin_plugins.sources.builtin")}</span>
                ) : (
                  <button type="button" className="pl-btn sq del" disabled={busy} onClick={() => void remove(m.id)} aria-label={removeLabel} title={removeLabel}>
                    <Trash2 aria-hidden />
                  </button>
                )}
              </li>
            );
          })}
        </ul>
        <form className="flex flex-col gap-1.5" onSubmit={onSubmit(() => void add())}>
          <label htmlFor="market-repo" className="text-sm font-medium">
            {t("admin_plugins.sources.add_label")}
          </label>
          <div className="flex gap-2">
            <input id="market-repo" className={cn(inputCls, "min-w-0 flex-1 font-mono")} value={repo} onChange={(e) => setRepo(e.target.value)} placeholder="owner/repo" spellCheck={false} />
            <button type="submit" className={cn(solidBtn, "h-auto")} disabled={busy || !repo.trim()}>
              {busy ? <Loading /> : null}
              {t("admin_plugins.sources.add")}
            </button>
          </div>
          <p className="text-xs text-muted-foreground">{t("admin_plugins.sources.hint")}</p>
        </form>
        <ErrorLine text={error} />
      </div>
    </Dialog>
  );
}

const Block = ({ title, lead, children }: { title: string; lead?: string; children?: ReactNode }) => (
  <section className="space-y-2">
    <h3 className="text-[13px] font-semibold">{title}</h3>
    {lead ? <p className="text-xs text-muted-foreground">{lead}</p> : null}
    {children}
  </section>
);

/**
 * Last step of every install and update: what the plugin contains, the warnings, and
 * for a new one the agents that get it. No agent is preselected: third-party code is
 * never switched on for an agent nobody named.
 *
 * Inside another plugin there is nothing to choose: its agents get the new parts too.
 *
 * @param onClose cancelled: the caller discards the preview
 */
export function InstallDialog({ preview: p, into, agents, onInstalled, onClose }: { preview: Preview; into?: Target; agents: Agent[]; onInstalled: (plugin: PluginDetail) => void; onClose: () => void }) {
  const { t, busy, error, run } = useAction();
  const canEditAgents = useCanWrite("profiles");
  const [chosen, setChosen] = useState<string[]>([]);
  const [installed, setInstalled] = useState<PluginDetail | null>(null);
  const [acceptLocal, setAcceptLocal] = useState(false);
  // Local servers are programs run on the AION server: the admin says so explicitly.
  const needsAccept = p.servers.some((s) => s.transport === "stdio" && !s.unsupported);
  const editable = p.update || into || !canEditAgents ? [] : agents.filter((a) => a.manageable);
  const name = p.display_name || p.name;

  const install = () =>
    run(async () => {
      // A retry after a failed agent must not install again: the preview is gone.
      const plugin = installed ?? (await pluginsApi.install(p.staging_id, acceptLocal));
      setInstalled(plugin);
      for (const slug of chosen) await pluginsApi.setAgent(plugin.id, slug, true);
      onInstalled(plugin);
    });

  return (
    <Dialog
      title={into ? t("admin_plugins.into.title", { what: name, name: into.name }) : t(p.update ? "admin_plugins.preview.title_update" : "admin_plugins.preview.title", { name })}
      description={[p.version, p.description].filter(Boolean).join(" · ") || undefined}
      icon={<PackagePlus />}
      closeLabel={t("admin_plugins.cancel")}
      // Closed after the install went through: the plugin is there anyway.
      onClose={() => (installed ? onInstalled(installed) : busy ? undefined : onClose())}
      className="max-w-2xl"
    >
      <form className="flex flex-col gap-5" onSubmit={onSubmit(() => void install())}>
        <div className="space-y-1.5 rounded-2xl bg-amber-500/10 p-4 text-[13px] leading-relaxed">
          <p className="flex items-center gap-2 font-semibold text-amber-900 dark:text-amber-200">
            <AlertTriangle className="h-4 w-4 shrink-0" aria-hidden />
            {t("admin_plugins.preview.trust_title")}
          </p>
          <p className="text-muted-foreground">{t("admin_plugins.preview.trust")}</p>
          {p.warnings.length ? (
            <ul className="list-disc space-y-0.5 pl-5 text-muted-foreground">
              {p.warnings.map((w) => (
                <li key={w.code}>{t(`admin_plugins.warnings.${w.code}`, { names: (w.items ?? []).join(", ") })}</li>
              ))}
            </ul>
          ) : null}
        </div>
        {p.skills.length ? (
          <Block title={plural(t, "skills_count", p.skills.length)}>
            <ul className="max-h-56 divide-y divide-border overflow-y-auto rounded-2xl border border-border">
              {p.skills.map((s) => (
                <li key={s.name} className="px-4 py-2.5">
                  <p className="text-[13px] font-medium">{s.title}</p>
                  <p className="line-clamp-2 text-xs text-muted-foreground">{s.description}</p>
                </li>
              ))}
            </ul>
          </Block>
        ) : null}
        {p.servers.length ? (
          <Block title={t("admin_plugins.servers.title")} lead={t("admin_plugins.servers.preview_lead")}>
            <ul className="divide-y divide-border rounded-2xl border border-border">
              {p.servers.map((s) => (
                <li key={s.name} className="px-4 py-3">
                  <ServerHead server={s} />
                </li>
              ))}
            </ul>
          </Block>
        ) : null}
        {into ? <p className="text-[13px] text-muted-foreground">{t("admin_plugins.into.agents", { name: into.name })}</p> : null}
        {editable.length ? (
          <Block title={t("admin_plugins.agents.title")} lead={t("admin_plugins.preview.agents_lead")}>
            <div className="flex max-h-48 flex-wrap gap-2 overflow-y-auto">
              {editable.map((a) => (
                <label key={a.slug} className="flex cursor-pointer items-center gap-2 rounded-xl bg-secondary px-3 py-2 text-[13px] font-medium">
                  <input type="checkbox" checked={chosen.includes(a.slug)} onChange={(e) => setChosen((list) => (e.target.checked ? [...list, a.slug] : list.filter((x) => x !== a.slug)))} />
                  {a.name}
                </label>
              ))}
            </div>
          </Block>
        ) : null}
        {needsAccept && !installed ? (
          <label className="flex cursor-pointer items-start gap-2 text-[13px] leading-relaxed">
            <input type="checkbox" required className="mt-1" checked={acceptLocal} onChange={(e) => setAcceptLocal(e.target.checked)} />
            {t("admin_plugins.preview.accept_local")}
          </label>
        ) : null}
        <ErrorLine text={error} />
        <Buttons busy={busy} label={t(installed ? "admin_plugins.retry" : p.update ? "admin_plugins.update" : "admin_plugins.install")} onClose={() => (installed ? onInstalled(installed) : onClose())} />
      </form>
    </Dialog>
  );
}

/** Confirmation before a removal (`linked`: some parts live in other plugins and stay); `onConfirm` rejects when an agent still uses the plugin. */
export function RemoveDialog({ name, skill, linked, onConfirm, onClose }: { name: string; skill: boolean; linked: boolean; onConfirm: () => Promise<void>; onClose: () => void }) {
  const { t, busy, error, run } = useAction();
  const key = skill ? "remove_skill" : "remove";
  return (
    <Dialog title={t(`admin_plugins.${key}.title`)} closeLabel={t("admin_plugins.cancel")} onClose={onClose}>
      <form className="flex flex-col gap-5" onSubmit={onSubmit(() => void run(onConfirm))}>
        <p className="text-sm text-muted-foreground">{t(`admin_plugins.${key}.body`, { name })}</p>
        {linked ? <p className="text-sm text-muted-foreground">{t("admin_plugins.remove.linked")}</p> : null}
        <ErrorLine text={error} />
        <Buttons busy={busy} label={t(`admin_plugins.${key}.confirm`)} onClose={onClose} danger />
      </form>
    </Dialog>
  );
}
