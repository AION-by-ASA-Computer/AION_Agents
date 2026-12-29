"use client";

/**
 * Page of a catalog entry before it is installed: what it contains and whether it
 * works in AION. A catalog only has a name and a description, so on open the backend
 * downloads the plugin at the catalog's commit; "Install" uses that same copy, which
 * is discarded when the admin leaves. Ported from AION Desktop.
 */
import { Ban, CircleCheck, Download, KeyRound } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";
import { errorText, pluginsApi, unavailableText, type Agent, type PluginDetail, type Preview } from "./api";
import { InstallDialog } from "./dialogs";
import { EntryGlyph } from "./glyph";
import { AION_MARKET, entryDescription, entryName, isInstallable, marketLabel, PUBLIC_MARKET, shortCommit, type MarketEntry } from "./logic";
import { Bar, CrumbLink, Current, Fact, Facts, Hero, Loading, PAGE, Section, SkillList, Spinner } from "./parts";
import { ServerHead } from "./ServerList";
import { SkillDocument } from "./SkillDocument";

/** `ready`: works at once; `setup`: asks for values; `unusable`: nothing of it runs here. */
type Verdict = "ready" | "setup" | "unusable";
const LOOK = {
  ready: [CircleCheck, "bg-emerald-500/[0.07]", "text-emerald-600 dark:text-emerald-400"],
  setup: [KeyRound, "bg-sky-500/[0.07]", "text-sky-600 dark:text-sky-400"],
  unusable: [Ban, "bg-destructive/[0.07]", "text-destructive"],
} as const;

const required = (p: Preview) => p.fields.filter((f) => f.required && !f.default).length;

function verdictOf(p: Preview): Verdict {
  if (p.skills.length === 0 && !p.servers.some((s) => !s.unsupported)) return "unusable";
  return required(p) > 0 ? "setup" : "ready";
}

/** Coloured panel with a title, a sentence and optional notes. */
function Panel({ kind, title, text, notes = [], onRetry }: { kind: Verdict; title: string; text: string; notes?: string[]; onRetry?: () => void }) {
  const t = useT();
  const [Icon, tone, color] = LOOK[kind];
  return (
    <section role={onRetry ? "alert" : undefined} className={cn("rounded-[20px] px-5 py-4", tone)}>
      <p className="flex items-center gap-2.5 text-[15px] font-semibold">
        <Icon className={cn("h-5 w-5 shrink-0", color)} aria-hidden />
        {title}
      </p>
      <p className="mt-1.5 max-w-[68ch] pl-[30px] text-[13.5px] leading-relaxed text-foreground/80">{text}</p>
      {notes.length ? (
        <ul className="mt-3 list-disc space-y-1 pl-[46px] text-[13px] text-foreground/75">
          {notes.map((n) => (
            <li key={n}>{n}</li>
          ))}
        </ul>
      ) : null}
      {onRetry ? (
        <button type="button" onClick={onRetry} className="pl-btn ml-[30px] mt-3">
          {t("admin_plugins.retry")}
        </button>
      ) : null}
    </section>
  );
}

export function MarketEntryView({ entry, icon, agents, onBack, onInstalled }: { entry: MarketEntry; icon?: string; agents: Agent[]; onBack: () => void; onInstalled: (p: PluginDetail) => void }) {
  const t = useT();
  const p = entry.plugin;
  const installable = isInstallable(p);
  const [state, setState] = useState<{ preview?: Preview; error?: string }>({});
  const [attempt, setAttempt] = useState(0);
  const [skill, setSkill] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);
  /** Preview to discard on leave, unless it was installed. */
  const staged = useRef<string | null>(null);

  useEffect(() => {
    if (!installable) return;
    let live = true;
    pluginsApi.stage({ market: entry.market, name: p.name }).then(
      (preview) => {
        if (!live) return pluginsApi.discard(preview.staging_id);
        staged.current = preview.staging_id;
        setState({ preview });
      },
      (e: unknown) => live && setState({ error: errorText(e, t) }),
    );
    return () => {
      live = false;
    };
    // `t` changes with the language only: no reason to download again.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [entry.market, p.name, installable, attempt]);
  useEffect(
    () => () => {
      if (staged.current) pluginsApi.discard(staged.current);
    },
    [],
  );

  const { preview, error } = state;
  const title = entryName(p);
  const verified = entry.market === AION_MARKET;
  const glyph = <EntryGlyph name={p.name} icon={icon} size="xl" />;
  const open = preview?.skills.find((s) => s.name === skill);
  if (preview && open) {
    return (
      <SkillDocument
        key={open.name}
        title={open.title}
        description={open.description}
        glyph={glyph}
        load={() => pluginsApi.stagedSkill(preview.staging_id, open.name)}
        onBack={onBack}
        crumbs={
          <>
            <CrumbLink onClick={() => setSkill(null)}>{title}</CrumbLink>
            <Current>{open.title}</Current>
          </>
        }
        details={
          <Facts>
            <Fact label={t("admin_plugins.facts.status")}>{t("admin_plugins.facts.not_installed")}</Fact>
          </Facts>
        }
      />
    );
  }

  const verdict = preview ? verdictOf(preview) : null;
  const notes: string[] = [];
  if (preview) {
    if (preview.servers.some((s) => s.transport !== "stdio" && !s.unsupported)) notes.push(t("admin_plugins.verdict.note_remote"));
    if (preview.servers.some((s) => s.transport === "stdio" && !s.unsupported)) notes.push(t("admin_plugins.verdict.note_local"));
    if (preview.warnings.some((w) => w.code === "scripts")) notes.push(t("admin_plugins.warnings.scripts"));
    if (preview.unsupported_components.length) notes.push(t("admin_plugins.warnings.ignored", { names: preview.unsupported_components.join(", ") }));
  }
  const source = p.source.kind === "github" ? p.source : null;
  return (
    <>
      <Bar onBack={onBack}>
        <Current>{title}</Current>
      </Bar>
      <div className={cn(PAGE, "pb-20 pt-6")}>
        <Hero glyph={glyph} title={title} verified={verified} byline={[p.author, p.category].filter(Boolean).join(" · ")} lead={entryDescription(p)}>
          <div className="flex flex-wrap items-center gap-x-5 gap-y-3">
            {installable ? (
              <button type="button" onClick={() => setConfirming(true)} disabled={!preview || verdict === "unusable"} className="pl-btn tall pri">
                {preview || error ? <Download aria-hidden /> : <Spinner />}
                {t("admin_plugins.install")}
              </button>
            ) : null}
            {verified ? null : <p className="min-w-0 max-w-[64ch] flex-1 basis-[260px] text-xs leading-relaxed text-muted-foreground">{t("admin_plugins.market.trust")}</p>}
          </div>
        </Hero>
        <div className="mt-10">
          {!installable ? (
            <Panel kind="unusable" title={t("admin_plugins.unavailable")} text={unavailableText(p, t)} />
          ) : error ? (
            <Panel
              kind="unusable"
              title={t("admin_plugins.verdict.failed")}
              text={error}
              onRetry={() => {
                setState({});
                setAttempt((n) => n + 1);
              }}
            />
          ) : !preview || !verdict ? (
            <Loading>{t("admin_plugins.verdict.checking")}</Loading>
          ) : (
            <>
              <Panel kind={verdict} title={t(`admin_plugins.verdict.${verdict}`)} text={t(`admin_plugins.verdict.${verdict}_text`)} notes={notes} />
              {preview.skills.length ? (
                <Section title={t("admin_plugins.skills.title")} count={preview.skills.length} lead={t("admin_plugins.skills.preview_lead")}>
                  <SkillList skills={preview.skills.map((s) => ({ id: s.name, ...s }))} onOpen={setSkill} />
                </Section>
              ) : null}
              {preview.servers.length ? (
                <Section title={t("admin_plugins.servers.title")} count={preview.servers.length} lead={t("admin_plugins.servers.preview_lead")}>
                  <ul className="pl-panel divide-y divide-border">
                    {preview.servers.map((s) => (
                      <li key={s.name} className="px-5 py-4">
                        <ServerHead server={s} />
                      </li>
                    ))}
                  </ul>
                </Section>
              ) : null}
            </>
          )}
          <Section title={t("admin_plugins.details")}>
            <Facts across>
              <Fact label={t("admin_plugins.facts.catalog")}>{marketLabel(entry.market, undefined, t)}</Fact>
              {p.version ? <Fact label={t("admin_plugins.facts.version")}>{p.version}</Fact> : null}
              {source ? <SourceFact repo={source.repo} path={source.path} commit={source.commit} market={entry.market} /> : null}
              {p.homepage ? <LinkFact label={t("admin_plugins.facts.homepage")} url={p.homepage} /> : null}
            </Facts>
          </Section>
        </div>
      </div>
      {confirming && preview ? (
        <InstallDialog
          preview={preview}
          agents={agents}
          onInstalled={(plugin) => {
            staged.current = null; // the copy became the plugin
            setConfirming(false);
            onInstalled(plugin);
          }}
          onClose={() => setConfirming(false)}
        />
      ) : null}
    </>
  );
}

/** Repository and commit; plugins inside the public catalog's own repository are named like the catalog. */
export function SourceFact({ repo, path, commit, market }: { repo: string; path?: string; commit?: string | null; market?: string }) {
  const t = useT();
  const hosted = market === PUBLIC_MARKET && repo.toLowerCase() === "anthropics/claude-plugins-official";
  return (
    <Fact label={t("admin_plugins.facts.source")}>
      <span className={cn("min-w-0 break-all", !hosted && "font-mono text-[12px]")}>{hosted ? marketLabel(PUBLIC_MARKET, undefined, t) : `${repo}${path ? `/${path}` : ""}`}</span>
      {commit ? <span className="font-mono text-[12px] text-muted-foreground">@ {shortCommit(commit)}</span> : null}
    </Fact>
  );
}

/** External page of a plugin; the backend only lets `https` addresses through. */
export const LinkFact = ({ label, url }: { label: string; url: string }) => (
  <Fact label={label}>
    <a href={url} target="_blank" rel="noopener noreferrer" className="focus-ring min-w-0 break-all rounded underline decoration-foreground/25 underline-offset-[3px] hover:decoration-foreground">
      {url.replace(/^https:\/\//, "").replace(/\/$/, "")}
    </a>
  </Fact>
);
