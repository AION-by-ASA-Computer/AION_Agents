/**
 * Decides what a 404 from `GET /v1/conversations/{id}/events` means.
 *
 * The events endpoint answers 404 both when the caller may not read a chat and
 * when the chat has no database row yet: `/c/{uuid}` exists before the first
 * message creates it. Treating every 404 as "access revoked" covered every new
 * chat with a blocking overlay, so the hook asks the chat details endpoint,
 * which tells the two cases apart (`is_new`).
 *
 * Kept free of imports so `events-not-found.test.ts` can run it with plain Node.
 */

/**
 * - `not_created`: the chat does not exist yet, keep it usable and retry later;
 * - `revoked`: the caller cannot read this chat;
 * - `retry`: nothing conclusive (network or server error, or the chat was
 *   created between the two requests).
 */
export type EventsNotFoundVerdict = "not_created" | "revoked" | "retry";

/** Reads the details endpoint and classifies the preceding events 404. */
export async function resolveEventsNotFound(
  fetchDetails: () => Promise<{ status: number; json: () => Promise<unknown> }>,
): Promise<EventsNotFoundVerdict> {
  try {
    const r = await fetchDetails();
    // Only an explicit "not found" from the details endpoint proves denial.
    if (r.status === 404) return "revoked";
    if (r.status !== 200) return "retry";
    const body = (await r.json()) as { is_new?: unknown } | null;
    return body?.is_new === true ? "not_created" : "retry";
  } catch {
    return "retry";
  }
}

/** Retry delay while waiting: grows so an idle new chat is not polled hard. */
export function notFoundRetryDelayMs(attempt: number): number {
  return Math.min(1500 * 2 ** Math.max(0, attempt), 6000);
}
