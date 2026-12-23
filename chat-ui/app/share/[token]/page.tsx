"use client";

/**
 * Public read-only page of a shared chat (`/share/<token>`).
 *
 * No login and no shell: fetches the sanitized snapshot from
 * `GET /v1/public/shares/{token}` and follows the live SSE feed
 * (`/v1/public/shares/{token}/events`). File attachments, reasoning, tool
 * steps and internal messages are never in the public payload. When the owner
 * revokes or expires the link the server sends `access_revoked` (or answers
 * 404 on reconnect) and the page shows an unavailable state.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { useParams } from "next/navigation";
import { Loader2, Lock, MessageSquare } from "lucide-react";

import { ChatBrand } from "@/components/brand/ChatBrand";
import { apiBase } from "@/lib/config";
import {
  fetchPublicShare,
  type PublicShareSnapshot,
} from "@/lib/api/aion";
import { iterateSseJson } from "@/lib/sse/parseChatStream";
import { cn } from "@/lib/cn";

function sleep(ms: number) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

export default function PublicSharePage() {
  const params = useParams();
  const rawToken = params?.token;
  const token = Array.isArray(rawToken) ? rawToken[0] : String(rawToken || "");
  const [snapshot, setSnapshot] = useState<PublicShareSnapshot | null>(null);
  const [error, setError] = useState<"not_found" | "network" | null>(null);
  const [liveText, setLiveText] = useState<string>("");
  const [liveActor, setLiveActor] = useState<boolean>(false);
  const lastIdRef = useRef<number | undefined>(undefined);
  const loadSeqRef = useRef(0);

  const load = useCallback(async () => {
    if (!token) return;
    const seq = ++loadSeqRef.current;
    try {
      const snap = await fetchPublicShare(token);
      if (seq !== loadSeqRef.current) return;
      setSnapshot(snap);
      setError(null);
      setLiveText("");
      setLiveActor(false);
    } catch {
      if (seq !== loadSeqRef.current) return;
      setError("not_found");
    }
  }, [token]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- async fetch on token change
    void load();
  }, [load]);

  useEffect(() => {
    if (!token) return;
    let stopped = false;
    const ac = new AbortController();
    void (async () => {
      while (!stopped) {
        try {
          const after =
            lastIdRef.current !== undefined
              ? `?after=${encodeURIComponent(String(lastIdRef.current))}`
              : "";
          const r = await fetch(
            `${apiBase()}/v1/public/shares/${encodeURIComponent(token)}/events${after}`,
            { headers: { Accept: "text/event-stream" }, cache: "no-store", signal: ac.signal },
          );
          if (!r.ok) {
            if (r.status === 404) setError("not_found");
            await sleep(2500);
            continue;
          }
          for await (const ev of iterateSseJson(r.body)) {
            if (stopped) break;
            if (typeof ev.event_id === "number") lastIdRef.current = ev.event_id;
            const type = String(ev.type || "");
            if (type === "hello") {
              if (ev.resync) void load();
            } else if (type === "reload") {
              void load();
            } else if (type === "turn_started") {
              setLiveActor(true);
              setLiveText("");
            } else if (type === "chunk") {
              const chunk = (ev.chunk || {}) as Record<string, unknown>;
              const ct = String(chunk.type || "");
              if (ct === "token") {
                setLiveText((prev) => prev + String(chunk.content || ""));
              } else if (ct === "final") {
                setLiveText(String(chunk.text || ""));
              }
            } else if (type === "turn_finished" || type === "turn_error" || type === "turn_stopped") {
              void load();
            } else if (type === "access_revoked") {
              setError("not_found");
              return;
            }
          }
        } catch {
          if (stopped || ac.signal.aborted) return;
          await sleep(2500);
        }
      }
    })();
    return () => {
      stopped = true;
      ac.abort();
    };
  }, [token, load]);

  return (
    <div className="min-h-screen bg-background text-foreground">
      <header className="sticky top-0 z-20 border-b border-black/[0.06] bg-background/85 px-4 py-3 backdrop-blur-md dark:border-white/[0.08]">
        <div className="mx-auto flex max-w-3xl items-center justify-between gap-4">
          <ChatBrand placement="auth" className="h-9 max-w-[150px]" />
          <span className="inline-flex items-center gap-1.5 rounded-full border border-border px-2.5 py-1 text-[11px] font-medium text-muted-foreground">
            <Lock className="h-3 w-3" aria-hidden />
            Sola lettura
          </span>
        </div>
      </header>

      <main className="mx-auto w-full max-w-3xl px-4 py-6 sm:px-6">
        {error === "not_found" ? (
          <div className="flex flex-col items-center justify-center gap-3 py-24 text-center">
            <MessageSquare className="h-8 w-8 text-muted-foreground" aria-hidden />
            <h1 className="text-base font-semibold">Chat non disponibile</h1>
            <p className="max-w-sm text-sm text-muted-foreground">
              Il link non è valido, è scaduto oppure è stato revocato dal proprietario.
            </p>
          </div>
        ) : !snapshot ? (
          <div className="flex items-center justify-center gap-2 py-24 text-sm text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
            Caricamento della chat…
          </div>
        ) : (
          <>
            <div className="mb-6 space-y-1">
              <h1 className="text-lg font-semibold tracking-tight sm:text-xl">
                {snapshot.conversation.title || "Chat condivisa"}
              </h1>
              <p className="text-xs text-muted-foreground">
                {snapshot.conversation.project_name
                  ? `Progetto: ${snapshot.conversation.project_name} · `
                  : ""}
                {snapshot.conversation.updated_at
                  ? `Aggiornata ${new Date(snapshot.conversation.updated_at).toLocaleString()}`
                  : ""}
              </p>
            </div>

            <div className="flex flex-col gap-4">
              {snapshot.messages.length === 0 ? (
                <p className="py-12 text-center text-sm text-muted-foreground">Nessun messaggio.</p>
              ) : null}
              {snapshot.messages.map((m) => (
                <div
                  key={m.id}
                  className={cn(
                    "w-full",
                    m.role === "user" ? "flex justify-end" : "flex justify-start",
                  )}
                >
                  <div
                    className={cn(
                      "max-w-[min(92%,44rem)] whitespace-pre-wrap break-words px-4 py-3 text-sm leading-relaxed",
                      m.role === "user"
                        ? "rounded-3xl border border-border/60 bg-muted/60"
                        : "rounded-2xl bg-transparent",
                    )}
                  >
                    {m.content}
                  </div>
                </div>
              ))}
              {liveActor && liveText ? (
                <div className="flex justify-start">
                  <div className="max-w-[min(92%,44rem)] whitespace-pre-wrap break-words rounded-2xl px-4 py-3 text-sm leading-relaxed text-foreground/90">
                    {liveText}
                  </div>
                </div>
              ) : null}
            </div>

            <footer className="mt-10 border-t border-border/60 pt-4 text-center text-[11px] text-muted-foreground">
              Questa è una copia in sola lettura condivisa dal proprietario della chat. Gli
              aggiornamenti arrivano in tempo reale; il proprietario può revocare il link in
              qualsiasi momento.
            </footer>
          </>
        )}
      </main>
    </div>
  );
}
