"use client";

/**
 * "Chat condivise" section of the project page: every chat whose owner has
 * made it visible to all participants of the project. Members see the same
 * list; clicking a row opens the shared chat at `/c/<id>` (live updates).
 */

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { Eye, MessageSquare, Users } from "lucide-react";

import {
  listSharedProjectConversations,
  PROJECTS_CHANGED_EVENT,
  type ProjectConversation,
} from "@/lib/api/projects";
import { useStoredToken, useStoredUserId } from "@/lib/auth/use-stored-auth";
import { useT } from "@/lib/i18n/use-t";
import { cn } from "@/lib/cn";
import { sectionCls } from "./project-ui";

export function SharedChatsSection({ slug }: { slug: string }) {
  const t = useT();
  const userId = useStoredUserId();
  const token = useStoredToken();
  const [rows, setRows] = useState<ProjectConversation[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    if (!userId) return;
    try {
      setRows(await listSharedProjectConversations(userId, slug, token));
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, [userId, slug, token]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- async fetch on mount / slug change
    void load();
  }, [load]);

  useEffect(() => {
    const onChanged = () => void load();
    const onVisible = () => {
      if (document.visibilityState === "visible") void load();
    };
    window.addEventListener(PROJECTS_CHANGED_EVENT, onChanged);
    document.addEventListener("visibilitychange", onVisible);
    const timer = window.setInterval(onChanged, 30000);
    return () => {
      window.removeEventListener(PROJECTS_CHANGED_EVENT, onChanged);
      document.removeEventListener("visibilitychange", onVisible);
      window.clearInterval(timer);
    };
  }, [load]);

  if (error) {
    return (
      <p role="alert" className="px-1 text-xs text-destructive">
        {error}
      </p>
    );
  }

  return (
    <section className="space-y-2" aria-labelledby="project-shared-chats-title">
      <div className="flex items-center justify-between gap-2">
        <h2 id="project-shared-chats-title" className="text-lg font-semibold tracking-tight text-foreground">
          {t("collab.shared_chats_title") || "Chat condivise"}
          {rows && rows.length > 0 ? (
            <span className="ml-2 text-sm font-normal tabular-nums text-muted-foreground">{rows.length}</span>
          ) : null}
        </h2>
      </div>
      <div className={cn(sectionCls, "p-2")}>
        {rows === null ? (
          <p className="px-2 py-3 text-xs text-muted-foreground">…</p>
        ) : rows.length === 0 ? (
          <p className="flex items-center gap-2 px-2 py-3 text-xs text-muted-foreground">
            <Eye className="h-3.5 w-3.5" aria-hidden />
            {t("collab.shared_chats_empty") ||
              "Nessuna chat condivisa. Il proprietario di una chat può renderla visibile a tutto il progetto."}
          </p>
        ) : (
          <ul className="space-y-0.5">
            {rows.map((c) => (
              <li key={c.id}>
                <Link
                  href={`/c/${c.id}`}
                  className="flex items-center gap-2 rounded-xl px-2 py-1.5 text-xs text-foreground/90 transition hover:bg-muted/60"
                >
                  <MessageSquare className="h-3.5 w-3.5 shrink-0 text-primary/80" aria-hidden />
                  <span className="min-w-0 flex-1 truncate font-medium">
                    {c.title || t("projects_ws.untitled_chat") || "Chat senza titolo"}
                  </span>
                  <span className="flex shrink-0 items-center gap-1 text-[11px] text-muted-foreground">
                    <Users className="h-3 w-3" aria-hidden />
                    {c.is_owner
                      ? t("collab.you") || "Tu"
                      : c.owner?.display_name || "—"}
                  </span>
                  {c.updated_at ? (
                    <span className="hidden shrink-0 text-[11px] text-muted-foreground sm:inline">
                      {new Date(c.updated_at).toLocaleDateString()}
                    </span>
                  ) : null}
                </Link>
              </li>
            ))}
          </ul>
        )}
      </div>
      <p className="px-1 text-[11px] text-muted-foreground">
        {t("collab.shared_chats_hint") ||
          "Tutti i partecipanti del progetto vedono queste chat e le modifiche in tempo reale."}
      </p>
    </section>
  );
}
