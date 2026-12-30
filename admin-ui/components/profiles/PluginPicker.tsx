"use client";

/**
 * Plugin list of the agent editor ("Plugin" tab of `app/profiles/page.tsx`):
 * one switch turns a whole plugin on or off for the agent. Agents still store
 * the ids of the parts, so an agent edited before plugins existed may hold only
 * some of them: the row says so, and opening it shows every skill, server and
 * built-in tool with its own switch, plus preview and "critical" for skills.
 */
import { useState } from "react";
import { ChevronDown } from "lucide-react";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";
import { PluginGlyph } from "@/components/plugins/glyph";
import { nativeName, nativeText, plural, pluginDescription, pluginName, usage } from "@/components/plugins/logic";
import type { PluginItem } from "@/components/plugins/api";
import { PickerList, Switch, type PickerItem } from "./PickerList";
import type { Profile, SkillInfo } from "./useProfiles";

const k = "admin_profiles";

/**
 * @param plugins      already narrowed to the parts the caller may add
 * @param skills       descriptions of the skills, by name
 * @param descriptions descriptions of the MCP servers, by slug
 * @param awaitingSetup the server needs its OAuth client before it can be added
 */
export function PluginPicker({
  plugins,
  agent,
  skills,
  descriptions,
  awaitingSetup,
  readOnly,
  onToggle,
  onSkill,
  onCritical,
  onServer,
  onNative,
  onPreview,
}: {
  plugins: PluginItem[];
  agent: Profile;
  skills: Record<string, SkillInfo>;
  descriptions: Record<string, string>;
  awaitingSetup: (slug: string) => boolean;
  readOnly: boolean;
  onToggle: (p: PluginItem) => void;
  onSkill: (name: string) => void;
  onCritical: (name: string) => void;
  onServer: (slug: string) => void;
  onNative: (id: string) => void;
  onPreview: (name: string) => void;
}) {
  const t = useT();
  const [open, setOpen] = useState<string | null>(null);

  return (
    <ul className="shrink-0 divide-y divide-border/50 overflow-hidden rounded-2xl border border-border/70 bg-card">
      {plugins.map((p) => {
        const state = usage(agent, p);
        const waiting = p.mcp_servers.some(awaitingSetup);
        const expanded = open === p.id;
        const isOn = (id: string) => usage(agent, p, id) === "on";
        const skillItems: PickerItem[] = p.skills.map((id) => ({
          id,
          description: skills[id]?.description || t(`${k}.skills.no_description`),
          on: isOn(id),
          critical: agent.critical_skills.includes(id),
        }));
        const serverItems: PickerItem[] = p.mcp_servers.map((id) => ({
          id,
          description: descriptions[id] || t(`${k}.tools.no_description`),
          on: isOn(id),
          blockedLabel: awaitingSetup(id) ? t(`${k}.tools.setup_needed`) : undefined,
        }));
        const nativeItems: PickerItem[] = p.native_tool_groups.map((id) => ({
          id,
          label: nativeName(id, t),
          description: nativeText(id, t, descriptions[id]),
          on: isOn(id),
        }));
        return (
          <li key={p.id}>
            <div className="flex items-center">
              <button
                type="button"
                role="checkbox"
                aria-checked={state === "partial" ? "mixed" : state === "on"}
                disabled={readOnly}
                onClick={() => onToggle(p)}
                className={cn(
                  "focus-ring flex min-w-0 flex-1 items-center gap-3.5 px-4 py-3 text-left transition-colors",
                  !readOnly && "hover:bg-secondary/50 focus-visible:bg-secondary/50",
                  waiting && state === "off" && "opacity-60",
                )}
              >
                <Switch on={state !== "off"} disabled={state === "partial" || (waiting && state === "off")} />
                <PluginGlyph plugin={p} />
                <span className="min-w-0 flex-1">
                  <span className="flex items-center gap-2">
                    <span className="truncate text-sm font-medium">{pluginName(p)}</span>
                    {state === "partial" ? <Badge>{t(`${k}.plugins.partial`)}</Badge> : null}
                    {waiting ? <Badge>{t(`${k}.tools.setup_needed`)}</Badge> : null}
                  </span>
                  <span className="mt-0.5 block truncate text-xs text-muted-foreground" title={pluginDescription(p)}>
                    {pluginDescription(p) || plural(t, "skills_count", p.skills.length)}
                  </span>
                </span>
              </button>
              <button
                type="button"
                aria-expanded={expanded}
                aria-label={t(`${k}.plugins.contents`, { name: pluginName(p) })}
                title={t(`${k}.plugins.contents`, { name: pluginName(p) })}
                onClick={() => setOpen(expanded ? null : p.id)}
                className="focus-ring mr-2 inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-xl text-muted-foreground transition-colors hover:bg-secondary hover:text-foreground"
              >
                <ChevronDown className={cn("h-4 w-4 transition-transform", expanded && "rotate-180")} aria-hidden />
              </button>
            </div>
            {expanded ? (
              <div className="flex flex-col gap-3 border-t border-border/50 bg-secondary/25 px-4 py-4">
                {skillItems.length ? (
                  <PickerList
                    items={skillItems}
                    onToggle={onSkill}
                    onCritical={onCritical}
                    onPreview={onPreview}
                    readOnly={readOnly}
                    previewLabel={t(`${k}.skills.preview`)}
                    criticalOn={t(`${k}.skills.critical_on`)}
                    criticalOff={t(`${k}.skills.critical_off`)}
                  />
                ) : null}
                {nativeItems.length ? <PickerList items={nativeItems} onToggle={onNative} readOnly={readOnly} /> : null}
                {serverItems.length ? <PickerList items={serverItems} onToggle={onServer} readOnly={readOnly} /> : null}
                {skillItems.length && !readOnly ? <p className="px-1 text-xs text-muted-foreground">{t(`${k}.skills.critical_hint`)}</p> : null}
              </div>
            ) : null}
          </li>
        );
      })}
    </ul>
  );
}

/** Small amber label next to a name. */
function Badge({ children }: { children: string }) {
  return <span className="shrink-0 rounded-full bg-warning/15 px-2 py-0.5 text-[11px] font-medium text-warning">{children}</span>;
}
