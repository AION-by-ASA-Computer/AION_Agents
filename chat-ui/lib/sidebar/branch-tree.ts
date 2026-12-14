/**
 * Branch tree of a chat list (sidebar sections, project chat tree).
 *
 * Editing an older message forks the chat into a branch: a chat of its own
 * (`forked_from_id` = the chat it comes from). Lists show a branch nested
 * under that chat, wherever the parent is listed (pinned, folder, recent,
 * project), instead of as a separate top-level row. Side threads are a
 * different thing (`parent_conversation_id`) and keep their own nested list.
 */
import type { ConversationSummary } from "@/lib/api/aion";

export type BranchTree = {
  /** True when `c` is drawn under its parent (the parent is in the list). */
  isNested: (c: ConversationSummary) => boolean;
  /** Direct branches of a chat, oldest fork first (same order as BranchNavigator). */
  branchesOf: (id: string) => ConversationSummary[];
  /**
   * True when one of `targets` is a branch of chat `id`, at any depth. Used to
   * open the row's dropdown on its own when the open chat sits inside it
   * (e.g. right after a fork, the new branch is the open chat).
   */
  holds: (id: string, targets: Array<string | null | undefined>) => boolean;
};

/**
 * Build the branch tree of `items` (already filtered: search, scope).
 *
 * A branch whose parent is not in `items` (filtered out by a search, beyond
 * the list limit, archived) is not nested: it stays a top-level row, so it is
 * never hidden.
 */
export function buildBranchTree(items: ConversationSummary[]): BranchTree {
  const ids = new Set(items.map((c) => c.id));
  const children = new Map<string, ConversationSummary[]>();
  for (const c of items) {
    const parent = c.forked_from_id;
    if (!parent || parent === c.id || !ids.has(parent)) continue;
    children.set(parent, [...(children.get(parent) ?? []), c]);
  }
  for (const list of children.values()) {
    list.sort((a, b) => (a.created_at || "").localeCompare(b.created_at || ""));
  }
  const holds = (id: string, targets: Array<string | null | undefined>): boolean => {
    const wanted = targets.filter((t): t is string => Boolean(t));
    if (wanted.length === 0) return false;
    // Depth-first over the branches; `seen` guards against malformed data.
    const stack = [...(children.get(id) ?? [])];
    const seen = new Set<string>();
    while (stack.length > 0) {
      const c = stack.pop()!;
      if (seen.has(c.id)) continue;
      seen.add(c.id);
      if (wanted.includes(c.id)) return true;
      stack.push(...(children.get(c.id) ?? []));
    }
    return false;
  };
  return {
    isNested: (c) => Boolean(c.forked_from_id && c.forked_from_id !== c.id && ids.has(c.forked_from_id)),
    branchesOf: (id) => children.get(id) ?? [],
    holds,
  };
}
