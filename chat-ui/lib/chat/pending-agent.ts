/**
 * Agent chosen for a chat that does not exist yet.
 *
 * Role: "Nuova chat" on an agent poster opens `/c/<new id>`; the conversation row is created only by the first
 * message, so there is nothing to store the choice on. The page leaves it here and `ChatWorkspace` starts from it
 * instead of the default agent. Kept in memory only: after a reload the empty chat falls back to the default one.
 */
const pending = new Map<string, string>();

/** Start the new chat `conversationId` with the agent `slug`. */
export function setPendingAgent(conversationId: string, slug: string): void {
  pending.set(conversationId, slug);
}

/** Agent chosen for `conversationId`, if any. Not consumed: the chat page may ask again while it loads. */
export function pendingAgentFor(conversationId: string): string | undefined {
  return pending.get(conversationId);
}
