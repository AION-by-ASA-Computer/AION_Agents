import type { PlanCapturePhase } from "./planDisplay";

export type ChatChunk =
  | {
    type: "turn_started";
    user_message_id?: string;
    assistant_message_id?: string;
  }
  | {
    type: "context_compacting";
    active?: boolean;
    tokens?: number;
    trigger?: number;
  }
  | {
    type: "context_recovery";
    attempt?: number;
    message?: string;
    tokens_before?: number;
    tokens_after?: number;
  }
  | {
    type: "context_budget";
    phase?: string;
    total?: number;
    max_prompt?: number;
    trigger?: number;
    message_count?: number;
    pct?: number;
    parts?: Array<{ key: string; tokens: number; pct: number }>;
  }
  | { type: "token"; content?: string | null }
  | { type: "reasoning"; reasoning?: unknown }
  | { type: "error"; content?: string }
  | {
    type: "llm_error";
    code?: string;
    message?: string;
    content?: string;
    exc_type?: string;
  }
  | { type: "context_length_error"; content?: string; message?: string }
  | { type: "tool_event"; event?: Record<string, unknown> }
  | { type: "artifact_start"; artifact?: Record<string, unknown> }
  | { type: "artifact_content"; content?: string; artifact_id?: string }
  | {
    type: "pii_messages_to_replace";
    replacements?: Array<{ message_id: string; censored_content: string }>;
  }
  | { type: "artifact_end"; artifact?: Record<string, unknown> }
  | {
    type: "orchestration_plan_pending";
    plan_id?: string;
    plan?: Record<string, unknown>;
    plan_markdown?: string;
    todos?: unknown[];
    annotations?: Record<string, unknown>;
    revision?: number;
    goal?: string;
    force_sidebar_refresh?: boolean;
    highlight_task_id?: string;
    highlightTaskId?: string;
  }
  | { type: "orchestration_task_status";[k: string]: unknown }
  | { type: "presentation_preview"; relative_path?: string; title?: string; pdf_relative_path?: string }
  | { type: "final"; text?: string }
  | {
      type: "turn_outcome";
      code?: string;
      message?: string;
      details?: Record<string, unknown>;
    }
  | { type: "turn_status"; phase?: string; tool?: string; message?: string }
  | {
    type: "plan_phase";
    phase?: "clarifying" | "researching" | "drafting" | "finalizing" | "registered" | "research_budget_reached" | "error";
    message?: string;
  }
  | {
    type: "plan_progress";
    plan_markdown?: string;
    tasks_count?: number;
    revision?: number;
  }
  | {
    type: "prompt_snapshot";
    assistant_message_id?: string;
    snapshot?: Record<string, unknown>;
  }
  | { type: string;[k: string]: unknown };

export type ToolStepStatus = "running" | "done" | "error";

type ToolStepState = {
  id: string;
  name: string;
  input: unknown;
  output?: string;
  error?: string;
  isError?: boolean;
  status?: ToolStepStatus;
  tokens_in?: number;
  tokens_out?: number;
};

type ArtifactState = {
  id: string;
  title: string;
  artType: string;
  buffer: string;
  savedPath?: string;
  version?: number;
  execution?: string;
};

export type WebSourceCard = {
  index: number;
  title: string;
  url: string;
  provider?: string;
};

type ReasoningSegment = {
  kind: "reasoning";
  id: string;
  content: string;
  /**
   * Agent step (1-based LLM call of the agent loop) that produced this segment,
   * from the `llm_step` SSE event. Shown as the "step N" label in the full
   * tools view; absent on turns recorded before the field existed.
   */
  llmStep?: number;
};

/** One tool call made by a sub-agent, as relayed by `subagent_step` events. */
export type SubagentStep = {
  id: string;
  name: string;
  status: "running" | "done" | "error";
};

/**
 * Live state of a sub-agent run, attached to the `delegate_to_agent` tool
 * segment that spawned it. Built by the reducer from `subagent_*` events and
 * persisted with the timeline (the backend timeline_builder writes the same
 * shape), so the card renders identically after a reload.
 * See docs/agents/subagents.md.
 */
export type SubagentInfo = {
  runId?: string;
  /** Child conversation id (`sub_*`), openable read-only at `/a/<id>`. */
  conversationId?: string;
  profile?: string;
  profileName?: string;
  task?: string;
  status: "running" | "done" | "error" | "cancelled" | "timeout" | "denied";
  /** Most recent child tool calls (capped, newest last). */
  steps: SubagentStep[];
  /** Total tool calls of the child, also counting steps dropped by the cap. */
  stepCount: number;
  error?: string | null;
  resultPreview?: string | null;
  /** Files copied back to the parent workspace (`workspace/subagents/<id>/…`). */
  files?: string[];
};

type ToolSegment = {
  kind: "tool";
  id: string;
  name: string;
  input: unknown;
  output?: string;
  error?: string;
  isError?: boolean;
  status: ToolStepStatus;
  tokens_in?: number;
  tokens_out?: number;
  /** Present on `delegate_to_agent` calls once the sub-agent has started. */
  subagent?: SubagentInfo;
  /**
   * Agent step (1-based LLM call of the agent loop) that produced this segment,
   * from the `llm_step` SSE event. Shown as the "step N" label in the full
   * tools view; absent on turns recorded before the field existed.
   */
  llmStep?: number;
};

type ArtifactSegment = {
  kind: "artifact";
  id: string;
  title: string;
  artType: string;
  buffer: string;
  savedPath?: string;
  version?: number;
  execution?: string;
};

export type TextSegment = {
  kind: "text";
  id: string;
  content: string;
  /**
   * Agent step (1-based LLM call of the agent loop) that produced this segment,
   * from the `llm_step` SSE event. Shown as the "step N" label in the full
   * tools view; absent on turns recorded before the field existed.
   */
  llmStep?: number;
};

/** Live status line (MemPalace progress, warnings) — never merged into markdown body. */
type StatusSegment = {
  kind: "status";
  id: string;
  content: string;
  tone?: "info" | "warning";
  outcomeCode?: string;
  outcomeDetails?: Record<string, unknown>;
};

/**
 * Chart payload produced by the `charts` MCP tools (normalized server-side by
 * `src/chart_payload.py`). `id` links the SSE `chart` event, the timeline
 * segment and the persisted `session_charts` row.
 */
export type ChartPayload = {
  id?: string;
  tool_call_id?: string;
  message_id?: string;
  query?: string;
  data?: Array<Record<string, unknown>>;
  chart_kind?: "line" | "area" | "bar";
  x_key?: string;
  series_keys?: string[];
  stacked?: boolean;
  y_label?: string;
  legend_off?: boolean;
  range_seconds?: number;
  step_seconds?: number;
};

/**
 * Chart rendered inline in the turn, at the point where the tool produced it.
 * Live: `chart` comes from the SSE event. History: the persisted timeline only
 * stores the reference and the API re-injects `chart` from `session_charts`.
 */
type ChartSegment = {
  kind: "chart";
  id: string;
  toolCallId?: string;
  chart?: ChartPayload;
};

/**
 * Approval card requested by a remote MCP server through form elicitation
 * (e.g. Google Gmail asks "allow the agent to read these emails?"). Built from
 * the `mcp_elicitation` / `mcp_elicitation_resolved` tool events emitted by
 * `src/runtime/elicitation_wait_registry.py`. Once answered it renders as a
 * one-line notice; the backend timeline persists it without `message` and
 * with empty `options` (it can no longer be answered after the turn).
 */
export type ElicitationSegment = {
  kind: "elicitation";
  /** Elicitation id, used in POST /v1/conversations/{id}/elicitations/{eid}. */
  id: string;
  server: string;
  toolName: string;
  title?: string;
  /** Markdown written by the MCP server (what will be read/sent). */
  message?: string;
  /** Choices exactly as the server offered them (value sent back, label shown). */
  options: { value: string; label: string }[];
  status: "pending" | "answered" | "declined" | "expired";
  choice?: string | null;
  /** Label of the chosen option (kept for the persisted notice). */
  choiceLabel?: string | null;
  /** Unix seconds after which the backend cancels the request. */
  expiresAt?: number;
};

/** Transient indicator while plan or document artifact streams (not persisted). */
type GeneratingSegment = {
  kind: "generating";
  id: string;
  target: "plan" | "artifact";
  title?: string;
};

export type TurnSegment =
  | ReasoningSegment
  | ToolSegment
  | ArtifactSegment
  | TextSegment
  | StatusSegment
  | GeneratingSegment
  | ChartSegment
  | ElicitationSegment;

export type ContextBudgetPart = {
  key: string;
  tokens: number;
  pct: number;
};

export type ContextBudgetState = {
  phase?: string;
  total: number;
  maxPrompt: number;
  trigger: number;
  messageCount: number;
  pct: number;
  parts: ContextBudgetPart[];
};

export type TurnState = {
  assistantContent: string;
  reasoning: string;
  reasoningCollapsed: boolean;
  segments: TurnSegment[];
  toolSteps: Record<string, ToolStepState>;
  toolOrder: string[];
  activeToolKeyById: Record<string, string>;
  activeToolKeyByName: Record<string, string>;
  artifactOrder: string[];
  artifacts: Record<string, ArtifactState>;
  lastPlanEvent: ChatChunk | null;
  lastPlanProgress: ChatChunk | null;
  planPhase: string | null;
  /** True while streaming tokens inside `<plan>...</plan>` (hide from chat body). */
  planCaptureActive: boolean;
  /** Sub-state for streaming plan open-tag vs body (avoids `="title"` leaks across chunks). */
  planCapturePhase: PlanCapturePhase;
  planCapturePending: string;
  error: string | null;
  finalReceived: boolean;
  webSourceCards: WebSourceCard[];
  /** True while backend compresses STM before agent.run. */
  contextCompacting: boolean;
  /** Latest context window saturation snapshot from backend. */
  contextBudget: ContextBudgetState | null;
  /** Agent step in progress (last `llm_step` event); null before the first. */
  llmStep: number | null;
};

export function initialTurnState(): TurnState {
  return {
    assistantContent: "",
    reasoning: "",
    reasoningCollapsed: false,
    segments: [],
    toolSteps: {},
    toolOrder: [],
    activeToolKeyById: {},
    activeToolKeyByName: {},
    artifactOrder: [],
    artifacts: {},
    lastPlanEvent: null,
    lastPlanProgress: null,
    planPhase: null,
    planCaptureActive: false,
    planCapturePhase: "none",
    planCapturePending: "",
    error: null,
    finalReceived: false,
    webSourceCards: [],
    contextCompacting: false,
    contextBudget: null,
    llmStep: null,
  };
}
