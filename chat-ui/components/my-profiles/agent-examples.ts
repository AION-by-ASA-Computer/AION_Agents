/**
 * The ready examples offered when a personal agent is created, and the pure logic that applies them.
 *
 * Role: an example fills name, description, instructions, colour and symbol in one click. Same examples and look as
 * AION Desktop. Texts live in the translations (`agents_ui.examples.<id>.*`).
 * An example never names a plugin by id: what a user may add depends on the access rules. It carries keywords instead,
 * and the plugins with a skill whose name contains one of them are switched on.
 * Used by: `AgentEditorDialog` (first step), `MyProfilesPanel` (first-run posters).
 */
import type { MyProfileInput, PluginBlock, ProfilePart } from "@/lib/api/my-profiles";
import type { AgentSymbol, CardColor } from "@/lib/look";

type Translate = (key: string, vars?: Record<string, string | number>) => string;

export type AgentExample = {
  /** Key under `agents_ui.examples` in the translations. */
  id: string;
  color: CardColor;
  symbol: AgentSymbol;
  /** Lowercase fragments of skill names; may be empty. */
  skillHints: readonly string[];
};

/** The first four are also the first-run posters. */
export const EXAMPLES: readonly AgentExample[] = [
  { id: "email", color: "blue", symbol: "mail", skillHints: ["mail"] },
  { id: "documents", color: "teal", symbol: "file-text", skillHints: ["document", "docx", "pptx", "pdf"] },
  { id: "translate", color: "violet", symbol: "languages", skillHints: ["translat", "traduc"] },
  { id: "numbers", color: "green", symbol: "calculator", skillHints: ["chart", "spreadsheet", "xlsx", "invoice", "fattur"] },
  { id: "study", color: "ochre", symbol: "graduation-cap", skillHints: [] },
  { id: "ideas", color: "orange", symbol: "lightbulb", skillHints: [] },
];

/** Parts of every plugin that has a skill suiting `example` (a plugin is used as a whole, like in the picker). */
export function partsFor(example: AgentExample, plugins: PluginBlock[]): Record<ProfilePart, string[]> {
  const suited = plugins.filter((p) =>
    p.skills.some((id) => example.skillHints.some((hint) => id.toLowerCase().includes(hint))),
  );
  const all = (part: ProfilePart) => [...new Set(suited.flatMap((p) => p[part]))];
  return {
    skills: all("skills"),
    mcp_servers: all("mcp_servers"),
    native_tool_groups: all("native_tool_groups"),
  };
}

/** Draft of a new agent started from `example`. */
export function applyExample(example: AgentExample, plugins: PluginBlock[], t: Translate): MyProfileInput {
  const base = `agents_ui.examples.${example.id}`;
  return {
    name: t(`${base}.name`),
    description: t(`${base}.description`),
    instructions: t(`${base}.instructions`),
    color: example.color,
    symbol: example.symbol,
    ...partsFor(example, plugins),
  };
}
