/**
 * Hand-off of the first turn from the project page composer to the chat.
 *
 * The project page (`components/projects/ProjectWorkspace.tsx`) renders the
 * real chat composer (`ChatWorkspace` in launcher mode) bound to a new chat id.
 * On send it creates the project chat server-side, parks here what the user
 * prepared (text, files already uploaded to the chat's session folder, chosen
 * profile) and opens `/c/<id>`; the `ChatWorkspace` there takes it once the
 * conversation is ready and sends it as the first turn, so the chat goes on
 * as a normal chat.
 *
 * Kept in memory (module scope): the navigation is client-side, so the data
 * survives it, `File` objects included (they cannot go to sessionStorage).
 * Consumed exactly once; a full reload simply drops it (the chat opens empty,
 * the uploaded files stay in its session folder).
 */

import type { PendingUploadItem } from "@/hooks/use-pending-session-uploads";

/** What the project page hands over to the new chat. */
export type PendingFirstTurn = {
  text: string;
  /** Files already uploaded to the chat's session folder. */
  uploads: PendingUploadItem[];
  /** Profile picked in the project page composer. */
  profile?: string;
};

const pending = new Map<string, PendingFirstTurn>();

/** Remember the first turn of `conversationId`. */
export function setPendingFirstTurn(conversationId: string, turn: PendingFirstTurn): void {
  pending.set(conversationId, turn);
}

/**
 * Text of the pending first turn of `conversationId`, without consuming it
 * (null if none). The new chat shows it as the user's message while the turn
 * is being prepared, before `takePendingFirstTurn` sends it.
 */
export function peekPendingFirstTurnText(conversationId: string): string | null {
  return pending.get(conversationId)?.text.trim() || null;
}

/** Read and forget the pending first turn of `conversationId` (null if none). */
export function takePendingFirstTurn(conversationId: string): PendingFirstTurn | null {
  const turn = pending.get(conversationId) ?? null;
  pending.delete(conversationId);
  return turn && turn.text.trim() ? turn : null;
}
