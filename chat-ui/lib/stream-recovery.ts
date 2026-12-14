/**
 * Per-tab marker of the turn this tab is streaming (sessionStorage), used to
 * re-attach after a reload. Writing / clearing it also tells the sidebar's
 * "processing" indicator (lib/stream-activity.ts) that the chat started or
 * finished a turn, so its row reacts at once instead of at the next poll.
 */
import { markConversationStreaming } from "@/lib/stream-activity";

const PREFIX = "aion-active-stream:";

export type ActiveStreamMarker = {
  assistantMessageId: string;
  userMessageId: string;
  startedAt: number;
};

function activeStreamMarkerKey(conversationId: string): string {
  return `${PREFIX}${conversationId}`;
}

export function writeActiveStreamMarker(
  conversationId: string,
  ids: { assistantMessageId: string; userMessageId: string },
): void {
  markConversationStreaming(conversationId, true);
  try {
    sessionStorage.setItem(
      activeStreamMarkerKey(conversationId),
      JSON.stringify({ ...ids, startedAt: Date.now() } satisfies ActiveStreamMarker),
    );
  } catch {
    /* quota / private mode */
  }
}

export function readActiveStreamMarker(conversationId: string): ActiveStreamMarker | null {
  try {
    const raw = sessionStorage.getItem(activeStreamMarkerKey(conversationId));
    if (!raw) return null;
    const data = JSON.parse(raw) as Partial<ActiveStreamMarker>;
    if (!data?.assistantMessageId || !data?.userMessageId) return null;
    return {
      assistantMessageId: String(data.assistantMessageId),
      userMessageId: String(data.userMessageId),
      startedAt: Number(data.startedAt) || Date.now(),
    };
  } catch {
    return null;
  }
}

export function clearActiveStreamMarker(conversationId: string): void {
  markConversationStreaming(conversationId, false);
  try {
    sessionStorage.removeItem(activeStreamMarkerKey(conversationId));
  } catch {
    /* ignore */
  }
}
