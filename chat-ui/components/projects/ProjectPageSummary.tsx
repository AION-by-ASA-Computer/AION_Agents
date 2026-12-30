"use client";

/**
 * Compact project summary shown on the project page below the chats and the
 * shared chats: count of visible chats, documents, members, instructions,
 * shared-memory notes and automations, each with a quick action that opens the
 * matching right-panel tab (or a new chat). Project settings live in the top
 * action bar of the project page.
 */

import { useCallback, useEffect, useState } from "react";
import { ArrowUpRight, Brain, CalendarClock, FileText, MessageSquare, Plus, ScrollText, Users } from "lucide-react";

import { fetchCronJobsStatus, listCronJobs } from "@/lib/api/aion";
import { fetchProjectMemoryOverview } from "@/lib/api/project-memory";
import {
  getSoul,
  listMembers,
  listProjectConversations,
  listProjectFiles,
  listSharedProjectConversations,
  PROJECTS_CHANGED_EVENT,
  type Project,
} from "@/lib/api/projects";
import { useCurrentUser } from "@/lib/auth/current-user";
import { useStoredToken, useStoredUserId } from "@/lib/auth/use-stored-auth";
import { useT } from "@/lib/i18n/use-t";
import type { ProjectPanelTab } from "./ProjectSidePanel";

type Counts = {
  chats?: number;
  documents?: number;
  members?: number;
  instructions?: number;
  memory?: number;
  automations?: number;
};

export function ProjectPageSummary({
  project,
  onOpenPanel,
  onNewChat,
}: {
  project: Project;
  /** Opens the right sidebar on the requested tab. */
  onOpenPanel: (tab: ProjectPanelTab) => void;
  /** Opens a new chat of the project. */
  onNewChat: () => void;
}) {
  const t = useT();
  const userId = useStoredUserId();
  const token = useStoredToken();
  const { hasFeature } = useCurrentUser();
  const canSchedule = hasFeature("schedules");
  const [counts, setCounts] = useState<Counts>({});

  const load = useCallback(async () => {
    if (!userId || !project.slug) return;
    const [own, shared, docs, members, soul, memory, automations] = await Promise.all([
      listProjectConversations(userId, project.slug, token).catch(() => []),
      listSharedProjectConversations(userId, project.slug, token).catch(() => []),
      listProjectFiles(userId, project.slug, { limit: 500 }, token).catch(() => null),
      listMembers(userId, project.slug, token).catch(() => null),
      getSoul(userId, project.slug, token).catch(() => null),
      fetchProjectMemoryOverview(userId, project.slug, token).catch(() => null),
      canSchedule
        ? (async () => {
            const status = await fetchCronJobsStatus().catch(() => null);
            if (!status?.cron_enabled) return 0;
            return listCronJobs(userId, token, project.slug)
              .then((jobs) => jobs.length)
              .catch(() => undefined);
          })()
        : Promise.resolve(undefined),
    ]);
    const chatIds = new Set<string>();
    for (const c of own) chatIds.add(c.id);
    for (const c of shared) chatIds.add(c.id);
    const instructions = soul
      ? soul.content.trim()
        ? 1
        : 0
      : project.has_soul
        ? 1
        : 0;
    setCounts({
      chats: chatIds.size,
      documents: docs ? docs.total ?? docs.files.length : project.documents_count,
      members: members ? members.length : undefined,
      instructions,
      memory: memory?.notes_active ?? memory?.notes_total,
      automations,
    });
  }, [userId, project.slug, project.documents_count, project.has_soul, token, canSchedule]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- async fetch on mount / project change
    void load();
  }, [load]);

  useEffect(() => {
    const refresh = () => void load();
    const onVisible = () => {
      if (document.visibilityState === "visible") refresh();
    };
    window.addEventListener(PROJECTS_CHANGED_EVENT, refresh);
    document.addEventListener("visibilitychange", onVisible);
    const timer = window.setInterval(refresh, 30000);
    return () => {
      window.removeEventListener(PROJECTS_CHANGED_EVENT, refresh);
      document.removeEventListener("visibilitychange", onVisible);
      window.clearInterval(timer);
    };
  }, [load]);

  const cards = [
    {
      id: "chats",
      icon: <MessageSquare className="h-4 w-4" aria-hidden />,
      label: t("collab.summary_chats") || "Chat",
      count: counts.chats,
      actionLabel: t("collab.summary_new_chat") || "Nuova chat",
      canAdd: true,
      onClick: onNewChat,
    },
    {
      id: "docs",
      icon: <FileText className="h-4 w-4" aria-hidden />,
      label: t("collab.summary_docs") || "Documenti",
      count: counts.documents,
      actionLabel:
        (project.can_manage_files ?? project.can_manage)
          ? t("collab.summary_add") || "Aggiungi"
          : t("collab.summary_open") || "Apri",
      canAdd: Boolean(project.can_manage_files ?? project.can_manage),
      onClick: () => onOpenPanel("docs"),
    },
    {
      id: "members",
      icon: <Users className="h-4 w-4" aria-hidden />,
      label: t("collab.summary_users") || "Utenti",
      count: counts.members,
      actionLabel: project.can_manage
        ? t("collab.summary_add") || "Aggiungi"
        : t("collab.summary_open") || "Apri",
      canAdd: project.can_manage,
      onClick: () => onOpenPanel("members"),
    },
    {
      id: "instructions",
      icon: <ScrollText className="h-4 w-4" aria-hidden />,
      label: t("collab.summary_instructions") || "Istruzioni",
      count: counts.instructions,
      actionLabel: t("collab.summary_open") || "Apri",
      canAdd: false,
      onClick: () => onOpenPanel("instructions"),
    },
    {
      id: "memory",
      icon: <Brain className="h-4 w-4" aria-hidden />,
      label: t("collab.summary_memory") || "Memoria",
      count: counts.memory,
      actionLabel: t("collab.summary_open") || "Apri",
      canAdd: false,
      onClick: () => onOpenPanel("memory"),
    },
    ...(canSchedule
      ? [
          {
            id: "automations",
            icon: <CalendarClock className="h-4 w-4" aria-hidden />,
            label: t("collab.summary_automations") || "Automazioni",
            count: counts.automations,
            actionLabel: t("collab.summary_open") || "Apri",
            canAdd: false,
            onClick: () => onOpenPanel("automations"),
          },
        ]
      : []),
  ];

  return (
    <section className="space-y-3" aria-labelledby="project-summary-title">
      <div className="px-1">
        <h2 id="project-summary-title" className="text-sm font-semibold tracking-tight text-foreground">
          {t("collab.summary_title") || "Riepilogo progetto"}
        </h2>
      </div>

      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {cards.map((card) => (
          <div
            key={card.id}
            className="flex flex-col gap-3 rounded-3xl border border-border/80 bg-card/60 p-4 shadow-xs dark:border-white/10"
          >
            <div className="flex items-center gap-2.5">
              <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-xl border border-primary/20 bg-primary/10 text-primary">
                {card.icon}
              </span>
              <span className="text-xs font-medium text-muted-foreground">{card.label}</span>
            </div>
            <p className="text-2xl font-bold leading-none tabular-nums tracking-tight text-foreground">
              {card.count === undefined ? "…" : card.count}
            </p>
            <button
              type="button"
              onClick={card.onClick}
              className="focus-ring inline-flex w-fit items-center gap-1.5 rounded-xl border border-border/80 bg-background px-2.5 py-1.5 text-xs font-semibold text-foreground transition hover:bg-muted"
            >
              {card.canAdd ? (
                <Plus className="h-3.5 w-3.5" aria-hidden />
              ) : (
                <ArrowUpRight className="h-3.5 w-3.5" aria-hidden />
              )}
              {card.actionLabel}
            </button>
          </div>
        ))}
      </div>
    </section>
  );
}
