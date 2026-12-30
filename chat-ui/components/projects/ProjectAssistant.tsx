"use client";

/**
 * "Ask the project" card of the project home: the caller's private assistant
 * chat, which searches their own chats and the ones shared with the project
 * (backend `src/projects/overview.py`). The conversation runs right here
 * (`ChatWorkspace` embedded); "open full screen" goes to `/c/<id>`, where the
 * side panel (sources, threads) is available.
 */

import { useEffect, useState } from "react";
import Link from "next/link";
import { Maximize2, RotateCcw, Sparkles } from "lucide-react";

import { ChatWorkspace } from "@/components/chat/ChatWorkspace";
import { openProjectOverviewChat, type Project } from "@/lib/api/projects";
import { useStoredToken, useStoredUserId } from "@/lib/auth/use-stored-auth";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";
import { iconBtn, sectionCls } from "./project-ui";

/** Starter questions offered while the assistant chat is empty. */
const SUGGESTIONS = ["recap", "decisions", "open_points"] as const;

export function ProjectAssistant({ project }: { project: Project }) {
  const t = useT();
  const userId = useStoredUserId();
  const token = useStoredToken();
  const [chatId, setChatId] = useState<string | null>(null);
  const [error, setError] = useState(false);
  const [resetting, setResetting] = useState(false);

  useEffect(() => {
    if (!userId) return;
    let alive = true;
    openProjectOverviewChat(userId, project.slug, token)
      .then((c) => alive && setChatId(c.id))
      .catch(() => alive && setError(true));
    return () => {
      alive = false;
    };
  }, [userId, token, project.slug]);

  /** Starts over: the previous questions are archived, not deleted. */
  const reset = () => {
    setResetting(true);
    openProjectOverviewChat(userId, project.slug, token, true)
      .then((c) => {
        setChatId(c.id);
        setError(false);
      })
      .catch(() => setError(true))
      .finally(() => setResetting(false));
  };

  return (
    <section
      className={cn(
        sectionCls,
        "project-assistant-panel flex min-h-0 flex-col overflow-hidden",
      )}
      aria-labelledby="project-assistant-title"
    >
      <header className="flex shrink-0 items-center gap-3 border-b border-border/60 px-4 py-3">
        <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl border border-primary/20 bg-primary/10 text-primary">
          <Sparkles className="h-4 w-4" aria-hidden />
        </span>
        <div className="min-w-0 flex-1">
          <h2 id="project-assistant-title" className="truncate text-sm font-semibold text-foreground">
            {t("projects_ws.assistant_title")}
          </h2>
          <p
            className="line-clamp-2 text-xs leading-snug text-muted-foreground"
            title={t("projects_ws.assistant_scope")}
          >
            {t("projects_ws.assistant_scope")}
          </p>
        </div>
        <button
          type="button"
          className={iconBtn}
          onClick={reset}
          disabled={!chatId || resetting}
          title={t("projects_ws.assistant_reset")}
          aria-label={t("projects_ws.assistant_reset")}
        >
          <RotateCcw className="h-4 w-4" aria-hidden />
        </button>
        {chatId ? (
          <Link
            href={`/c/${chatId}`}
            className={iconBtn}
            title={t("projects_ws.assistant_expand")}
            aria-label={t("projects_ws.assistant_expand")}
          >
            <Maximize2 className="h-4 w-4" aria-hidden />
          </Link>
        ) : null}
      </header>

      {error ? (
        <p role="alert" className="m-auto px-6 text-center text-sm text-destructive">
          {t("projects_ws.assistant_error")}
        </p>
      ) : !chatId ? (
        <p className="m-auto text-sm text-muted-foreground">{t("projects_ws.loading")}</p>
      ) : (
        <div className="flex min-h-0 flex-1 flex-col">
          {/* Keyed: a reset starts from a clean workspace state. */}
          <ChatWorkspace
            key={chatId}
            conversationId={chatId}
            embedded={{
              placeholder: t("projects_ws.assistant_placeholder"),
              emptyState: (ask) => (
                <div className="flex min-h-full flex-col items-center justify-center gap-4 px-6 py-6 text-center">
                  <p className="max-w-[46ch] text-sm text-muted-foreground">
                    {t("projects_ws.assistant_empty")}
                  </p>
                  <div className="flex flex-wrap justify-center gap-2">
                    {SUGGESTIONS.map((id) => (
                      <button
                        key={id}
                        type="button"
                        onClick={() => ask(t(`projects_ws.assistant_q_${id}`))}
                        className="focus-ring rounded-full border border-border/80 bg-background px-3 py-1.5 text-xs font-medium text-foreground transition hover:bg-muted"
                      >
                        {t(`projects_ws.assistant_q_${id}`)}
                      </button>
                    ))}
                  </div>
                </div>
              ),
            }}
          />
        </div>
      )}
    </section>
  );
}
