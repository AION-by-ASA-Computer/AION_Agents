"use client";

/**
 * Page of a plugin of the installation, and the reader of its skills.
 *
 * Top panel first (name, what it does, the agents that use it), then the settings when
 * its servers cannot start without them, the skills, the built-in tools, the servers and the details.
 * A skill that predates plugins is a plugin of one skill: its text opens directly.
 */
import { Download, ListChecks, Pencil, RefreshCw, Trash2, TriangleAlert } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import type { Hub } from "@/components/hub/useHub";
import { cn } from "@/lib/cn";
import { useCanWrite, useIsSuperadmin } from "@/lib/auth/admin-access";
import { useT } from "@/lib/i18n/use-t";
import { AddMenu, type AddItem } from "./AddMenu";
import { AgentPicker } from "./AgentPicker";
import { errorText, pluginsApi, type Agent, type PluginDetail, type PluginItem } from "./api";
import { PluginGlyph } from "./glyph";
import { AION_MARKET, isOnlySkills, isSingleSkill, nativeName, nativeText, pluginDescription, pluginName } from "./logic";
import { LinkFact, SourceFact } from "./MarketEntryView";
import { Bar, CrumbLink, Current, Fact, Facts, Hero, Loading, PAGE, Problem, Section, SkillList, Spinner } from "./parts";
import { ServerList } from "./ServerList";
import { SettingsForm } from "./SettingsForm";
import { SkillDocument } from "./SkillDocument";

/** What the detail pages need from `PluginsPage`. */
export interface ReaderProps {
  plugin: PluginItem;
  /** Skill open in the reader, by slug. */
  skill?: string;
  icon?: string;
  agents: Agent[];
  hub: Hub;
  /** The catalog has another version; `updating` while it downloads. */
  updatable: boolean;
  updating: boolean;
  onUpdate: () => void;
  onBack: () => void;
  onOpenSkill: (slug: string | undefined) => void;
  onEditSkill: (slug: string) => void;
  onExportSkill: (slug: string) => void;
  onRemove: () => void;
  /** Ways to add something to this plugin; empty when the caller may not. */
  addItems: AddItem[];
  onAdd: (id: string) => void;
  adding: boolean;
  /** Opens the choice of its content; absent when the caller may not. */
  onCompose?: () => void;
  /** Names of the plugins that use its parts too. */
  users: string[];
  onAgentChanged: (a: Agent) => void;
  /** Settings saved: the list may show a different state. */
  onChanged: () => void;
}

export function PluginReader(props: ReaderProps) {
  const { plugin: p, skill, icon, agents, hub, onBack, onOpenSkill } = props;
  const t = useT();
  const superadmin = useIsSuperadmin();
  const skillsArea = useCanWrite("skills");
  const pluginsArea = useCanWrite("plugins");
  const canSkills = skillsArea || pluginsArea;
  const [detail, setDetail] = useState<PluginDetail | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(
    () =>
      pluginsApi.get(p.id).then(
        (d) => {
          setDetail(d);
          setError(null);
        },
        (e: unknown) => setError(errorText(e, t)),
      ),
    [p.id, t],
  );
  // Read again when an update changed the version, or something was added or taken out.
  const content = [...p.skills, "/", ...p.mcp_servers].join();
  useEffect(() => void load(), [load, p.version, p.origin?.commit, content]);

  const name = pluginName(p);
  const glyph = <PluginGlyph plugin={p} icon={icon} size="xl" />;
  const single = isSingleSkill(p);
  const canRemove = p.removable && p.manageable && (superadmin || (isOnlySkills(p) && canSkills));
  const removeButton = canRemove ? (
    <button type="button" onClick={props.onRemove} className="pl-btn del">
      <Trash2 aria-hidden />
      {t(single ? "admin_plugins.remove_skill.confirm" : "admin_plugins.remove.confirm")}
    </button>
  ) : null;

  const composeButtons = (
    <>
      <AddMenu items={props.addItems} busy={props.adding} onSelect={props.onAdd} compact />
      {props.onCompose ? (
        <button type="button" onClick={props.onCompose} className="pl-btn">
          <ListChecks aria-hidden />
          {t("admin_plugins.compose.edit")}
        </button>
      ) : null}
    </>
  );

  if (skill) {
    const item = detail?.skill_items.find((s) => s.slug === skill);
    const editable = canSkills && item?.editable && p.manageable;
    return (
      <SkillDocument
        key={skill}
        title={item?.title ?? skill}
        description={item?.description ?? ""}
        glyph={glyph}
        load={() => pluginsApi.skill(p.id, skill)}
        onBack={onBack}
        crumbs={
          <>
            {single ? null : <CrumbLink onClick={() => onOpenSkill(undefined)}>{name}</CrumbLink>}
            <Current>{item?.title ?? skill}</Current>
          </>
        }
        lead={p.damaged ? null : <AgentPicker plugin={p} part={single ? undefined : skill} agents={agents} onChanged={props.onAgentChanged} />}
        actions={
          <>
            {item?.editable && canSkills ? (
              <button type="button" onClick={() => props.onExportSkill(skill)} className="pl-btn">
                <Download aria-hidden />
                {t("admin_plugins.skill.export")}
              </button>
            ) : null}
            {editable ? (
              <button type="button" onClick={() => props.onEditSkill(skill)} className="pl-btn">
                <Pencil aria-hidden />
                {t("admin_plugins.skill.edit")}
              </button>
            ) : null}
            {single ? composeButtons : null}
            {single ? removeButton : null}
          </>
        }
        details={
          <Facts>
            {single ? null : <Fact label={t("admin_plugins.facts.plugin")}>{name}</Fact>}
            <Fact label={t("admin_plugins.facts.skill_id")}>
              <code className="font-mono text-[12.5px]">{skill}</code>
            </Fact>
          </Facts>
        }
      />
    );
  }

  const fromAion = p.origin?.marketplace === AION_MARKET;
  const shipped = !p.removable && p.kind !== "installed";
  const origin = t(shipped ? "admin_plugins.builtin" : fromAion ? "admin_plugins.verified.badge" : p.kind === "installed" ? "admin_plugins.imported" : p.kind === "skill" ? "admin_plugins.own" : "admin_plugins.legacy");
  const settings = detail ? (
    <SettingsForm
      plugin={detail}
      onSaved={(d) => {
        setDetail(d);
        props.onChanged();
      }}
    />
  ) : null;
  // Its servers do not start without these values: they come first.
  const settingsFirst = !!detail && (detail.missing_settings.length > 0 || !!detail.fields?.some((f) => f.required));
  return (
    <>
      <Bar
        onBack={onBack}
        actions={
          <>
            {props.updatable && superadmin ? (
              <button type="button" onClick={props.onUpdate} disabled={props.updating} className="pl-btn pri">
                {props.updating ? <Spinner /> : <RefreshCw aria-hidden />}
                {t("admin_plugins.update")}
              </button>
            ) : null}
            {composeButtons}
            {removeButton}
          </>
        }
      >
        <Current>{name}</Current>
      </Bar>
      <div className={cn(PAGE, "pb-20 pt-6")}>
        <Hero glyph={glyph} title={name} verified={shipped || fromAion} byline={[origin, p.version ? `v${p.version}` : null].filter(Boolean).join(" · ")} lead={pluginDescription(p)}>
          {p.damaged ? null : <AgentPicker plugin={p} agents={agents} onChanged={props.onAgentChanged} />}
          {props.users.length ? <p className="mt-4 text-[13px] text-muted-foreground">{t("admin_plugins.used_in", { names: props.users.join(", ") })}</p> : null}
        </Hero>
        <div className="mt-10">
          {p.damaged ? (
            <p role="alert" className="flex gap-2.5 rounded-[20px] bg-amber-500/12 px-5 py-4 text-[13.5px] text-amber-900 dark:text-amber-100">
              <TriangleAlert className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
              {t("admin_plugins.damaged_text")}
            </p>
          ) : null}
          {error ? <Problem onRetry={() => void load()}>{error}</Problem> : !detail ? <Loading>{t("admin_plugins.loading")}</Loading> : null}
          {detail && !p.damaged ? (
            <>
              {settingsFirst ? settings : null}
              {detail.skill_items.length ? (
                <Section title={t("admin_plugins.skills.title")} count={detail.skill_items.length} lead={t("admin_plugins.skills.lead")}>
                  <SkillList skills={detail.skill_items.map((s) => ({ id: s.slug, ...s }))} onOpen={onOpenSkill} />
                </Section>
              ) : null}
              {detail.native_items.length ? (
                <Section title={t("admin_plugins.native.title")} count={detail.native_items.length} lead={t("admin_plugins.native.lead")}>
                  <ul className="pl-panel divide-y divide-border">
                    {detail.native_items.map((n) => (
                      <li key={n.id} className="px-5 py-4">
                        <p className="text-[15px] font-semibold tracking-[-0.01em]">{nativeName(n.id, t)}</p>
                        <p className="mt-1 text-[13px] text-muted-foreground">{nativeText(n.id, t, n.description)}</p>
                      </li>
                    ))}
                  </ul>
                </Section>
              ) : null}
              {!detail.skill_items.length && !detail.native_items.length && !detail.servers.length ? <p className="text-[13.5px] text-muted-foreground">{t("admin_plugins.compose.nothing")}</p> : null}
              <ServerList plugin={detail} hub={hub} />
              {settingsFirst ? null : settings}
              {(detail.contents ?? []).map((c) => (
                <SettingsForm
                  key={c.id}
                  plugin={c}
                  name={c.name}
                  onSaved={() => {
                    void load();
                    props.onChanged();
                  }}
                />
              ))}
            </>
          ) : null}
          {p.kind === "installed" ? (
            <Section title={t("admin_plugins.details")}>
              <Facts across>
                {p.author ? <Fact label={t("admin_plugins.facts.author")}>{p.author}</Fact> : null}
                {p.service_by ? <Fact label={t("admin_plugins.facts.service_by")}>{p.service_by}</Fact> : null}
                {p.origin?.repo ? <SourceFact repo={p.origin.repo} path={p.origin.path} commit={p.origin.commit} market={p.origin.marketplace} /> : null}
                {p.homepage ? <LinkFact label={t("admin_plugins.facts.homepage")} url={p.homepage} /> : null}
                {p.docs ? <LinkFact label={t("admin_plugins.facts.docs")} url={p.docs} /> : null}
                {detail?.unsupported_components?.length ? <Fact label={t("admin_plugins.facts.ignored")}>{detail.unsupported_components.join(", ")}</Fact> : null}
              </Facts>
            </Section>
          ) : null}
        </div>
      </div>
    </>
  );
}
