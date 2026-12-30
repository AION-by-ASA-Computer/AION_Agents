"use client";

/**
 * "Agents that use it": one toggle per global agent, for a whole plugin or for one
 * of its skills. The main thing to decide about a plugin, so it is in the top panel
 * of every page. Saves at once (`PUT /admin/plugins/{id}/agents/{agent}`).
 *
 * An agent with only some parts (configured before plugins, or skill by skill) is
 * shown as partial; a click completes it.
 */
import { Check, ChevronDown, Minus } from "lucide-react";
import { useState, type CSSProperties } from "react";
import { cn } from "@/lib/cn";
import { useCanWrite } from "@/lib/auth/admin-access";
import { useT } from "@/lib/i18n/use-t";
import { errorText, pluginsApi, type Agent, type PluginItem } from "./api";
import { hashOf } from "./glyph";
import { usage } from "./logic";
import { Spinner } from "./parts";

/** Toggles shown before the rest is folded: about two lines. */
const MAX_TOGGLES = 8;

/** Colour of an agent, from its slug: agents have none of their own here. */
export const agentColor = (slug: string) => ({ "--f": `${hashOf(slug) % 360} 55% 42%` }) as CSSProperties;

/** `onChanged` gets the agent as saved. */
export function AgentPicker({ plugin, part, agents, onChanged }: { plugin: PluginItem; part?: string; agents: Agent[]; onChanged: (agent: Agent) => void }) {
  const t = useT();
  const canEdit = useCanWrite("profiles");
  const [saving, setSaving] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState(false);
  // Those that use it first. Decided once: a toggle must not move away from under the pointer.
  const [first] = useState(() => new Set(agents.filter((a) => usage(a, plugin, part) !== "off").map((a) => a.slug)));
  const sorted = [...agents].sort((a, b) => Number(first.has(b.slug)) - Number(first.has(a.slug)));
  const many = agents.length > MAX_TOGGLES + 1;
  const shown = many && !open ? sorted.slice(0, MAX_TOGGLES) : sorted;
  const title = t(part ? "admin_plugins.agents.title_skill" : "admin_plugins.agents.title");

  const toggle = async (agent: Agent) => {
    setSaving(agent.slug);
    setError(null);
    try {
      onChanged({ ...agent, ...(await pluginsApi.setAgent(plugin.id, agent.slug, usage(agent, plugin, part) !== "on", part)) });
    } catch (e) {
      setError(errorText(e, t));
    } finally {
      setSaving(null);
    }
  };

  return (
    <div>
      <p className="mb-2.5 text-[13px] font-semibold">{title}</p>
      <div role="group" aria-label={title} className="flex flex-wrap gap-2">
        {shown.map((agent) => {
          const state = usage(agent, plugin, part);
          return (
            <button
              key={agent.slug}
              type="button"
              aria-pressed={state === "partial" ? "mixed" : state === "on"}
              title={state === "partial" ? t("admin_plugins.agents.partial") : undefined}
              disabled={saving !== null || !canEdit || !agent.manageable}
              onClick={() => void toggle(agent)}
              className="pl-agent"
              style={agentColor(agent.slug)}
            >
              <span aria-hidden className="pl-agent-mark text-[12px] font-bold">
                {saving === agent.slug ? <Spinner /> : agent.name.charAt(0).toUpperCase()}
              </span>
              <span className="max-w-[22ch] truncate">{agent.name}</span>
              {/* The state must not rest on colour alone. */}
              {state === "on" ? <Check className="h-3.5 w-3.5 shrink-0" aria-hidden /> : state === "partial" ? <Minus className="h-3.5 w-3.5 shrink-0" aria-hidden /> : null}
            </button>
          );
        })}
        {many ? (
          <button type="button" aria-expanded={open} onClick={() => setOpen(!open)} className="pl-agent more">
            {open ? t("admin_plugins.agents.less") : t("admin_plugins.agents.more", { count: agents.length - MAX_TOGGLES })}
            <ChevronDown className={cn("h-4 w-4 shrink-0 transition-transform duration-200 motion-reduce:transition-none", open && "rotate-180")} aria-hidden />
          </button>
        ) : null}
      </div>
      {error ? (
        <p role="alert" className="mt-2.5 text-[13px] text-destructive">
          {error}
        </p>
      ) : null}
      <p className="mt-2.5 max-w-[72ch] text-xs leading-relaxed text-muted-foreground">
        {t(`admin_plugins.agents.${agents.every((a) => usage(a, plugin, part) === "off") ? "none" : part ? "hint_skill" : "hint"}`)}
      </p>
    </div>
  );
}
