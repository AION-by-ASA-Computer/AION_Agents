/**
 * "step N" markers of the turn timeline (information / debug aid).
 *
 * Each agent step is one LLM call of the agent loop (`llm_step` SSE event,
 * stored as `llmStep` on reasoning, text and tool segments). Used by
 * `TurnTimeline` (full tools view) and `CompactTurnActivity` (expanded steps
 * dropdown of the compact view) to show where a new LLM call starts.
 */
"use client";

import type { ReactNode } from "react";

import type { TurnSegment } from "@/lib/sse/types";
import { useT } from "@/lib/i18n/use-t";

/**
 * Agent step that produced a segment, if recorded. Status, chart, artifact
 * segments and turns saved before the field existed have none, so they never
 * start a label.
 */
function segmentAgentStep(seg: TurnSegment): number | undefined {
  return "llmStep" in seg && typeof seg.llmStep === "number" ? seg.llmStep : undefined;
}

/**
 * Segment index -> agent step, for the first *rendered* block of each step
 * (some segments render nothing, e.g. a finished "thinking" tool). Blocks of
 * the same step (reasoning, parallel tool calls, text) share one label.
 *
 * @param blocks rendered node of each segment, same order as `segments`
 *   (`null` = not shown).
 */
export function agentStepLabelPositions(
  segments: TurnSegment[],
  blocks: ReactNode[],
): Map<number, number> {
  const positions = new Map<number, number>();
  let labelled: number | undefined;
  segments.forEach((seg, idx) => {
    const step = segmentAgentStep(seg);
    if (blocks[idx] === null || step === undefined || step === labelled) return;
    labelled = step;
    positions.set(idx, step);
  });
  return positions;
}

/**
 * Small, muted "step N" divider aligned on the right, shown above the first
 * block of each agent step. Hidden from screen readers: debug only.
 */
export function AgentStepLabel({ step }: { step: number }) {
  const t = useT();
  return (
    <div
      className="flex select-none items-center gap-2 text-[10px] font-medium uppercase tracking-wide text-muted-foreground/60"
      aria-hidden="true"
    >
      <span className="h-px flex-1 bg-border/40" />
      <span className="tabular-nums">{t("chat.agent_step_label", { n: step })}</span>
    </div>
  );
}
