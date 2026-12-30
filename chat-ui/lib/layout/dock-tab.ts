/** Right-hand dock panel tabs in ChatWorkspace. */
export type DockTab =
  | "none"
  | "plan"
  | "artifacts"
  // | "agentdb"
  | "khub_file"
  /** Dataset document viewer opened by citations (PDF/text at cited page). */
  | "dataset_file"
  | "memory"
  | "query_memory"
  | "navigation_memory"
  | "prompt_debug"
  | "research"
  /** Side thread (child conversation opened from a highlighted passage). */
  | "thread"
  /** Read-only transcript of a sub-agent run (opened from its SubagentCard). */
  | "subagent"
  /** Project settings + members panel (opened from the project badge gear). */
  | "project";
