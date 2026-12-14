/**
 * Which chats are processing a turn right now, for the sidebar's "processing"
 * indicator (ConversationRow in components/layout/ThreadSidebar.tsx).
 *
 * Two sources, merged:
 * - the backend (`GET /chat-ui/conversations/stream-active`), polled while at
 *   least one row is mounted and the tab is visible. It covers turns this tab
 *   no longer follows: a chat left while still running, another tab, Telegram /
 *   WhatsApp, automations;
 * - local hints from ChatWorkspace (`markConversationStreaming`), so the row of
 *   the chat just sent lights up at once instead of at the next poll. A hint
 *   expires after HINT_TTL_MS: from then on the backend is the only truth, so a
 *   hint can never leave a row animating forever.
 *
 * One module-level poller is shared by every row (useSyncExternalStore), so a
 * long chat list costs a single request per interval.
 */
import { useCallback, useSyncExternalStore } from "react";

import { fetchActiveStreamConversations } from "@/lib/api/aion";

/** Poll interval while some chat is running: clears the indicator promptly. */
const POLL_ACTIVE_MS = 2500;
/** Poll interval while nothing runs (turns started elsewhere). */
const POLL_IDLE_MS = 8000;
/** How long a local "started" hint is trusted without backend confirmation. */
const HINT_TTL_MS = 10_000;

type Creds = { userId: string; token: string | null };

let serverIds = new Set<string>();
const hints = new Map<string, number>();
const listeners = new Set<() => void>();
let creds: Creds | null = null;
let timer: ReturnType<typeof setTimeout> | null = null;
let inflight: AbortController | null = null;

function notify() {
  for (const l of listeners) l();
}

function isActive(conversationId: string): boolean {
  if (serverIds.has(conversationId)) return true;
  const until = hints.get(conversationId);
  return until !== undefined && until > Date.now();
}

function anyActive(): boolean {
  if (serverIds.size > 0) return true;
  const now = Date.now();
  for (const until of hints.values()) if (until > now) return true;
  return false;
}

function schedule(delayMs: number) {
  if (timer) clearTimeout(timer);
  timer = null;
  if (listeners.size === 0) return;
  timer = setTimeout(() => void poll(), delayMs);
}

/** Fetch the backend list, then schedule the next poll (paused while hidden). */
async function poll() {
  timer = null;
  if (!creds || listeners.size === 0) return;
  if (typeof document !== "undefined" && document.visibilityState === "hidden") return;
  inflight?.abort();
  const ac = new AbortController();
  inflight = ac;
  const ids = await fetchActiveStreamConversations(creds.userId, creds.token, ac.signal);
  if (ac.signal.aborted) return;
  inflight = null;
  // null = request failed: keep the last known state rather than blink rows off.
  if (ids) {
    const next = new Set(ids);
    // Drop expired hints; a dropped hint may turn a row off, so re-render.
    const now = Date.now();
    let changed = false;
    for (const [id, until] of hints) {
      if (until <= now) {
        hints.delete(id);
        changed = true;
      }
    }
    changed ||= next.size !== serverIds.size || ids.some((id) => !serverIds.has(id));
    serverIds = next;
    if (changed) notify();
  }
  schedule(anyActive() ? POLL_ACTIVE_MS : POLL_IDLE_MS);
}

function onVisibility() {
  if (document.visibilityState === "visible") schedule(0);
}

function subscribe(listener: () => void, next: Creds): () => void {
  creds = next;
  listeners.add(listener);
  if (listeners.size === 1) {
    document.addEventListener("visibilitychange", onVisibility);
    schedule(0);
  }
  return () => {
    listeners.delete(listener);
    if (listeners.size === 0) {
      document.removeEventListener("visibilitychange", onVisibility);
      if (timer) clearTimeout(timer);
      timer = null;
      inflight?.abort();
      inflight = null;
    }
  };
}

/**
 * Local hint from the chat view: this tab started (`true`) or finished
 * (`false`) a turn on `conversationId`. Called by ChatWorkspace when its
 * streaming state changes; a backend refresh follows shortly either way.
 */
export function markConversationStreaming(conversationId: string, streaming: boolean): void {
  if (!conversationId) return;
  if (streaming) {
    hints.set(conversationId, Date.now() + HINT_TTL_MS);
  } else {
    hints.delete(conversationId);
    // This tab saw the turn end: do not wait for the next poll to clear it.
    if (serverIds.has(conversationId)) {
      serverIds = new Set(serverIds);
      serverIds.delete(conversationId);
    }
  }
  notify();
  // Let the backend register / drop the run before asking again.
  schedule(1200);
}

/**
 * True while `conversationId` is processing a turn. Re-renders only the rows
 * whose value flips (useSyncExternalStore compares the boolean snapshot).
 */
export function useConversationStreaming(
  conversationId: string,
  userId: string,
  token: string | null,
): boolean {
  const sub = useCallback(
    (listener: () => void) => subscribe(listener, { userId, token }),
    [userId, token],
  );
  return useSyncExternalStore(
    sub,
    () => isActive(conversationId),
    () => false,
  );
}
