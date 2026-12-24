"use client";

/**
 * Realtime collaboration hook for one conversation.
 *
 * Opens the authenticated SSE stream `GET /v1/conversations/{id}/events`
 * (`src/api/conversation_events.py`), keeps the local sharing details
 * (capabilities, visibility, owner) in sync and exposes:
 * - `remoteTurn`: the turn currently streamed by another participant
 *   (tokens accumulate into `content`; cleared on turn end);
 * - `participants`: who is viewing the chat (presence);
 * - `refreshTick`: incremented when the transcript should be reloaded from
 *   REST (message mutations, remote turn end, resync, access changes);
 * - `accessRevoked`: the caller lost access (member removed, visibility
 *   private, chat deleted) — the UI must stop showing the chat. A chat that is
 *   not created yet also answers 404 and is not revoked (`events-not-found.ts`).
 *
 * Reconnection uses the last seen `event_id` (`after=`); if the hub ring lost
 * history it answers `resync` and the hook bumps `refreshTick`.
 */

import { useCallback, useEffect, useRef, useState } from "react";

import { notFoundRetryDelayMs, resolveEventsNotFound } from "@/lib/collab/events-not-found";
import { apiBase } from "@/lib/config";
import {
  baseUserHeaders,
  fetchConversationDetails,
  type ConversationCapabilities,
  type ConversationSharingDetails,
} from "@/lib/api/aion";
import { iterateSseJson } from "@/lib/sse/parseChatStream";

export type CollabParticipant = {
  user_id?: string | null;
  display_name?: string | null;
  anonymous?: boolean;
};

export type RemoteTurn = {
  turnId?: string;
  assistantMessageId: string;
  userId: string;
  displayName: string;
  content: string;
  startedAt: number;
};

export type ConversationRealtimeState = {
  connected: boolean;
  details: (ConversationSharingDetails & { title?: string | null; project?: { slug: string; name: string } | null }) | null;
  capabilities: ConversationCapabilities | null;
  participants: CollabParticipant[];
  /** Every participant currently viewing any chat of the same project. */
  projectParticipants: CollabParticipant[];
  anonymousViewers: number;
  remoteTurn: RemoteTurn | null;
  refreshTick: number;
  accessRevoked: boolean;
  reloadDetails: () => void;
};

type RawEvent = Record<string, unknown>;

function str(v: unknown): string {
  return typeof v === "string" ? v : v == null ? "" : String(v);
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

export function useConversationEvents({
  conversationId,
  userId,
  token,
  enabled = true,
}: {
  conversationId: string;
  userId: string;
  token?: string | null;
  enabled?: boolean;
}): ConversationRealtimeState {
  const [connected, setConnected] = useState(false);
  const [details, setDetails] = useState<ConversationRealtimeState["details"]>(null);
  const [participants, setParticipants] = useState<CollabParticipant[]>([]);
  const [projectParticipants, setProjectParticipants] = useState<CollabParticipant[]>([]);
  const [anonymousViewers, setAnonymousViewers] = useState(0);
  const [remoteTurn, setRemoteTurn] = useState<RemoteTurn | null>(null);
  const [refreshTick, setRefreshTick] = useState(0);
  const [accessRevoked, setAccessRevoked] = useState(false);
  const [detailsVersion, setDetailsVersion] = useState(0);
  const lastEventIdRef = useRef<number | undefined>(undefined);
  const detailsCidRef = useRef<string>("");

  const reloadDetails = useCallback(() => setDetailsVersion((v) => v + 1), []);

  // Reset per-conversation state immediately (no flash of the previous chat).
  useEffect(() => {
    if (!conversationId || detailsCidRef.current === conversationId) return;
    detailsCidRef.current = conversationId;
    setDetails(null);
    setParticipants([]);
    setProjectParticipants([]);
    setAnonymousViewers(0);
    setRemoteTurn(null);
    setAccessRevoked(false);
    lastEventIdRef.current = undefined;
  }, [conversationId]);

  // Load sharing details / capabilities (also used by the header share button).
  useEffect(() => {
    if (!enabled || !conversationId || !userId) return;
    let cancelled = false;
    fetchConversationDetails(conversationId, userId, token)
      .then((d) => {
        if (!cancelled && d && !d.is_new) setDetails(d);
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [conversationId, userId, token, enabled, detailsVersion]);

  const handleEvent = useCallback(
    (ev: RawEvent) => {
      const type = str(ev.type);
      if (typeof ev.event_id === "number") {
        lastEventIdRef.current = ev.event_id;
      }
      if (type === "hello") {
        setAccessRevoked(false);
        if (ev.resync) setRefreshTick((v) => v + 1);
        if (ev.capabilities && typeof ev.capabilities === "object") {
          setDetails((prev) => ({
            ...(prev || {}),
            capabilities: ev.capabilities as ConversationCapabilities,
            is_owner: Boolean((ev.capabilities as { is_owner?: boolean }).is_owner),
            revision: typeof ev.revision === "number" ? ev.revision : prev?.revision,
            event_seq: typeof ev.event_seq === "number" ? ev.event_seq : prev?.event_seq,
          }));
        }
        return;
      }
      if (type === "resync") {
        setRefreshTick((v) => v + 1);
        return;
      }
      if (type === "access_revoked") {
        setAccessRevoked(true);
        setRemoteTurn(null);
        return;
      }
      if (type === "presence") {
        const list = Array.isArray(ev.participants) ? (ev.participants as CollabParticipant[]) : [];
        setParticipants(list.filter((p) => !p.anonymous));
        setAnonymousViewers(Number(ev.anonymous_viewers) || 0);
        return;
      }
      if (type === "project_presence") {
        const list = Array.isArray(ev.participants) ? (ev.participants as CollabParticipant[]) : [];
        setProjectParticipants(list.filter((p) => !p.anonymous));
        return;
      }
      if (type === "turn_snapshot") {
        const actor = str(ev.actor);
        if (actor && actor !== userId) {
          let content = "";
          const chunks = Array.isArray(ev.chunks) ? (ev.chunks as Record<string, unknown>[]) : [];
          for (const chunk of chunks) {
            if (!chunk || typeof chunk !== "object") continue;
            if (chunk.type === "token") content += str(chunk.content);
            else if (chunk.type === "final") {
              const text = str(chunk.text);
              if (text.length >= content.length) content = text;
            }
          }
          setRemoteTurn({
            turnId: str(ev.turn_id) || undefined,
            assistantMessageId: str(ev.assistant_message_id) || "remote-turn",
            userId: actor,
            displayName: str(ev.actor_display_name) || actor,
            content,
            startedAt: typeof ev.started_at === "number" ? ev.started_at * 1000 : Date.now(),
          });
        }
        return;
      }
      if (type === "turn_started") {
        const actor = str(ev.actor);
        if (actor && actor !== userId) {
          setRemoteTurn({
            turnId: str(ev.turn_id) || undefined,
            assistantMessageId: str(ev.assistant_message_id),
            userId: actor,
            displayName: str(ev.actor_display_name) || actor,
            content: "",
            startedAt: Date.now(),
          });
        }
        return;
      }
      if (type === "chunk") {
        const actor = str(ev.actor);
        if (!actor || actor === userId) return;
        const chunk = (ev.chunk || {}) as Record<string, unknown>;
        const ctype = str(chunk.type);
        if (ctype !== "token" && ctype !== "final" && ctype !== "error") return;
        const aid = str(ev.assistant_message_id);
        setRemoteTurn((prev) => {
          if (prev && prev.assistantMessageId && aid && prev.assistantMessageId !== aid) {
            return prev;
          }
          let content = prev?.content || "";
          if (ctype === "token") {
            content += str(chunk.content);
          } else if (ctype === "final") {
            const text = str(chunk.text);
            if (text.length >= content.length) content = text;
          } else if (ctype === "error") {
            content = content || str(chunk.content);
          }
          return {
            turnId: str(ev.turn_id) || prev?.turnId,
            assistantMessageId: aid || prev?.assistantMessageId || "remote-turn",
            userId: actor,
            displayName: prev?.displayName || actor,
            content,
            startedAt: prev?.startedAt || Date.now(),
          };
        });
        return;
      }
      if (type === "turn_finished" || type === "turn_error" || type === "turn_stopped") {
        const actor = str(ev.actor);
        if (!actor || actor !== userId) {
          setRemoteTurn((prev) => {
            if (!prev) return prev;
            const aid = str(ev.assistant_message_id);
            if (aid && prev.assistantMessageId && aid !== prev.assistantMessageId) return prev;
            return null;
          });
          setRefreshTick((v) => v + 1);
        }
        return;
      }
      if (type === "conversation_updated") {
        reloadDetails();
        setDetails((prev) => ({
          ...(prev || {}),
          ...(typeof ev.title === "string" ? { title: ev.title } : {}),
          ...(ev.visibility === "private" || ev.visibility === "project"
            ? { visibility: ev.visibility }
            : {}),
          ...(typeof ev.revision === "number" ? { revision: ev.revision } : {}),
          ...(str(ev.profile_slug) ? { profile_slug: str(ev.profile_slug) } : {}),
        }));
        setRefreshTick((v) => v + 1);
        return;
      }
      if (type === "message_created") reloadDetails();
      if (
        type === "message_created" ||
        type === "message_updated" ||
        type === "message_deleted" ||
        type === "message_rated" ||
        type === "fork_created" ||
        type === "branch_updated" ||
        type === "share_link_changed"
      ) {
        if (type !== "share_link_changed") setRefreshTick((v) => v + 1);
        if (type === "share_link_changed") reloadDetails();
        return;
      }
    },
    [userId, reloadDetails],
  );

  const handleEventRef = useRef(handleEvent);
  useEffect(() => {
    handleEventRef.current = handleEvent;
  }, [handleEvent]);

  // SSE loop with reconnection and `after` cursor.
  useEffect(() => {
    if (!enabled || !conversationId || !userId) return;
    const ac = new AbortController();
    let stopped = false;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- reset stream state on conversation/token change
    setAccessRevoked(false);
    setConnected(false);

    void (async () => {
      // Consecutive 404s of a chat that has no row yet (drives the backoff).
      let notCreatedAttempts = 0;
      while (!stopped) {
        try {
          const after =
            lastEventIdRef.current !== undefined
              ? `?after=${encodeURIComponent(String(lastEventIdRef.current))}`
              : "";
          const r = await fetch(
            `${apiBase()}/v1/conversations/${encodeURIComponent(conversationId)}/events${after}`,
            {
              headers: {
                ...baseUserHeaders(userId, token),
                Accept: "text/event-stream",
              },
              cache: "no-store",
              signal: ac.signal,
            },
          );
          if (!r.ok) {
            if (r.status === 404) {
              const verdict = await resolveEventsNotFound(() =>
                fetch(`${apiBase()}/chat-ui/conversations/${encodeURIComponent(conversationId)}`, {
                  headers: baseUserHeaders(userId, token),
                  cache: "no-store",
                  signal: ac.signal,
                }),
              );
              if (stopped) return;
              if (verdict === "revoked") {
                setAccessRevoked(true);
                return;
              }
              if (verdict === "not_created") {
                // New chat: wait for the first message to create it.
                setConnected(false);
                await sleep(notFoundRetryDelayMs(notCreatedAttempts++));
                continue;
              }
            }
            setConnected(false);
            await sleep(1500);
            continue;
          }
          setConnected(true);
          // The chat was just created: load the details skipped while it was new.
          if (notCreatedAttempts > 0) {
            notCreatedAttempts = 0;
            reloadDetails();
          }
          for await (const obj of iterateSseJson(r.body)) {
            if (stopped) break;
            handleEventRef.current(obj);
          }
          setConnected(false);
        } catch {
          if (stopped || ac.signal.aborted) return;
          setConnected(false);
          await sleep(1500);
        }
      }
    })();

    return () => {
      stopped = true;
      ac.abort();
    };
  }, [conversationId, userId, token, enabled, reloadDetails]);

  return {
    connected,
    details,
    capabilities:
      (details?.capabilities as ConversationCapabilities | undefined) ?? null,
    participants,
    projectParticipants,
    anonymousViewers,
    remoteTurn,
    refreshTick,
    accessRevoked,
    reloadDetails,
  };
}
