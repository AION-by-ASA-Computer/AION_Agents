"use client";

/**
 * "Memoria" tab of the chat dock (rendered by `components/chat/ChatWorkspace.tsx`).
 *
 * Projects phase 4 layout (PLAN_projects.md):
 * - classic chat: personal memory ("Tu", Mnemos notes of the user) and the
 *   user's personal saved SQL queries ("Query SQL"). There is no project
 *   memory and no project selector anymore.
 * - project chat (conversation bound to a workspace project): the shared
 *   project notes ("Progetto", default view) first, then "Tu" and "Query SQL".
 *   The project is the chat's own project and cannot be changed here. Its
 *   identity (monogram + name, primary tint like the chat header badge and the
 *   project page) leads every view, with a caption saying whether the open
 *   area is shared with the members or private, and links to the project page.
 *
 * Each area is gated by the active profile: Mnemos cards by
 * `showNavigationMemory`, the SQL card by `showSqlQueryMemory`.
 */

import { useEffect, useState } from "react";
import Link from "next/link";
import {
  AlertTriangle,
  ArrowLeft,
  ArrowUpRight,
  ChevronRight,
  Database,
  Map,
  SearchCode,
  User,
} from "lucide-react";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";
import { ProjectMemoryNotesPanel } from "@/components/project-memory/ProjectMemoryNotesPanel";
import { UserMemoryNotesPanel } from "@/components/user-memory/UserMemoryNotesPanel";
import { QueryMemoryPanel } from "@/components/query-memory/QueryMemoryPanel";
import { ProjectMark } from "@/components/projects/project-ui";

export type MemoryView = "overview" | "query" | "notes" | "user";

/** Workspace project of the open chat (slug for the API, name for the header). */
export type MemoryDockProject = {
  slug: string;
  name: string;
  color?: string | null;
};

type Props = {
  userId: string;
  sessionId: string;
  token?: string | null;
  profileSlug?: string;
  /** Project of the chat (`conversations.project_id`), null for a classic chat. */
  project?: MemoryDockProject | null;
  showSqlQueryMemory: boolean;
  showNavigationMemory: boolean;
  /** Profile has Mnemos but not the `memory_protocol` skill: show a warning banner. */
  missingMemoryProtocol?: boolean;
};

/** View opened first: the shared project notes in a project chat, else the overview. */
function initialView(project: MemoryDockProject | null | undefined, mnemos: boolean): MemoryView {
  return project && mnemos ? "notes" : "overview";
}

/**
 * Memory dock panel: an overview with one card per memory area and a detail
 * view per area (with a pill switcher to move between them).
 */
export function MemoryDockPanel({
  userId,
  sessionId,
  token,
  profileSlug,
  project = null,
  showSqlQueryMemory,
  showNavigationMemory,
  missingMemoryProtocol = false,
}: Props) {
  const t = useT();
  const projectSlug = project?.slug ?? "";
  const [view, setView] = useState<MemoryView>(() => initialView(project, showNavigationMemory));

  // Opening another chat (or a profile switch) resets the panel to its default
  // view; a view whose capability vanished falls back to the overview too.
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- reset on chat / capability change
    setView(projectSlug && showNavigationMemory ? "notes" : "overview");
  }, [projectSlug, showNavigationMemory, showSqlQueryMemory]);

  // Order of the areas: project first in a project chat, then "Tu", then SQL.
  const tabs: Array<{ id: Exclude<MemoryView, "overview">; label: string; icon: typeof Map }> = [];
  if (project && showNavigationMemory) tabs.push({ id: "notes", label: t("memory_dock.tab_notes"), icon: Map });
  if (showNavigationMemory) tabs.push({ id: "user", label: t("memory_dock.tab_user"), icon: User });
  if (showSqlQueryMemory) tabs.push({ id: "query", label: t("memory_dock.tab_query"), icon: SearchCode });

  return (
    <div className="flex h-full min-h-0 flex-col bg-background/50 text-sm">
      {/* 1. Subpage navigation header (only inside a detail view). In a project
          chat the project identity leads, so the user always knows which
          project's memory this is. */}
      {view !== "overview" && (
        <header
          className={cn(
            "relative z-30 shrink-0 space-y-3 border-b border-black/[0.06] px-3.5 pb-3 pt-3 backdrop-blur-xl animate-in fade-in-0 duration-150 dark:border-white/[0.08]",
            project
              ? "bg-gradient-to-b from-primary/[0.07] via-primary/[0.02] to-transparent"
              : "bg-gradient-to-b from-rose-500/[0.04] via-card/40 to-transparent",
          )}
        >
          {project ? (
            <div className="flex items-center gap-1.5">
              <button
                type="button"
                onClick={() => setView("overview")}
                title={t("memory_dock.overview")}
                aria-label={t("memory_dock.overview")}
                className="focus-ring group flex h-8 w-8 shrink-0 cursor-pointer items-center justify-center rounded-lg text-muted-foreground transition-colors hover:bg-card hover:text-foreground"
              >
                <ArrowLeft size={15} className="transition-transform group-hover:-translate-x-0.5" aria-hidden />
              </button>
              <ProjectContext
                project={project}
                caption={
                  view === "notes"
                    ? t("memory_dock.caption_notes")
                    : view === "user"
                      ? t("memory_dock.caption_user")
                      : t("memory_dock.caption_query")
                }
              />
            </div>
          ) : (
            <button
              type="button"
              onClick={() => setView("overview")}
              className="group flex cursor-pointer items-center gap-1.5 rounded-xl px-2.5 py-1 text-xs font-semibold text-muted-foreground transition-all hover:bg-card hover:text-foreground active:scale-95"
            >
              <ArrowLeft size={14} className="text-rose-500 transition-transform group-hover:-translate-x-0.5" />
              <span>{t("memory_dock.overview")}</span>
            </button>
          )}

          {/* Quick pill switcher between the memory areas. */}
          {tabs.length > 1 && (
            <div
              className="flex rounded-2xl border border-black/[0.08] dark:border-white/[0.08] bg-muted/40 p-1 backdrop-blur-md"
              role="tablist"
              aria-label={t("memory_dock.areas")}
            >
              {tabs.map(({ id, label, icon: Icon }) => (
                <button
                  key={id}
                  type="button"
                  role="tab"
                  aria-selected={view === id}
                  onClick={() => setView(id)}
                  className={cn(
                    "focus-ring flex flex-1 items-center justify-center gap-1.5 rounded-xl px-2.5 py-1.5 text-xs font-semibold transition-all duration-200 cursor-pointer",
                    view === id
                      ? "bg-card text-foreground shadow-xs ring-1 ring-black/[0.08] dark:ring-white/[0.08] font-bold"
                      : "text-muted-foreground hover:bg-card/40 hover:text-foreground"
                  )}
                >
                  <Icon size={13} className={cn(view === id ? "text-foreground" : "opacity-70")} />
                  <span>{label}</span>
                </button>
              ))}
            </div>
          )}
        </header>
      )}

      {/* 2. Main content */}
      <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
        {/* OVERVIEW: hero + one card per memory area. */}
        {view === "overview" && (
          <div className="flex-1 overflow-y-auto p-4 flex flex-col custom-scrollbar animate-in fade-in-0 duration-200">
            <div className="w-full my-auto py-2 space-y-5">
              <div className="flex flex-col items-center text-center">
                <div className="relative mb-3 flex size-14 items-center justify-center rounded-2xl bg-gradient-to-br from-rose-500 to-brand-end text-white shadow-lg shadow-rose-500/25 ring-4 ring-rose-500/10">
                  <Database size={28} />
                </div>

                <div className="flex items-center gap-2">
                  <h3 className="text-base font-bold text-foreground">{t("memory_dock.title")}</h3>
                  {/* Badge only when Mnemos is on: a query-memory-only profile has no notes. */}
                  {showNavigationMemory && (
                    <span className="rounded-full border border-rose-500/30 bg-rose-500/15 px-2.5 py-0.5 text-[10.5px] font-bold uppercase tracking-wider text-rose-600 dark:text-rose-400">
                      Mnemos
                    </span>
                  )}
                </div>

                <p className="mt-2 max-w-sm text-sm leading-relaxed text-muted-foreground">
                  {project ? t("memory_dock.subtitle_project") : t("memory_dock.subtitle")}
                </p>
              </div>

              {/* Project chat: which project this memory belongs to. */}
              {project ? (
                <div className="rounded-2xl border border-primary/20 bg-primary/[0.05] p-1.5">
                  <ProjectContext project={project} caption={t("memory_dock.caption_overview")} />
                </div>
              ) : null}

              {/* memory_protocol warning: Mnemos works without the skill, but the
                  agent rarely saves/recalls notes, so nothing is disabled here. */}
              {missingMemoryProtocol && (
                <div
                  role="status"
                  className="flex w-full gap-2.5 rounded-xl border border-amber-500/30 bg-amber-500/10 px-3 py-2.5 text-left"
                >
                  <AlertTriangle size={16} className="mt-0.5 shrink-0 text-amber-500" aria-hidden />
                  <div className="min-w-0 space-y-0.5">
                    <p className="text-xs font-semibold text-amber-700 dark:text-amber-300">
                      {t("memory_dock.protocol_warning_title")}
                    </p>
                    <p className="text-[11px] leading-relaxed text-muted-foreground">
                      {t("memory_dock.protocol_warning_body")}
                    </p>
                  </div>
                </div>
              )}

              <div className="space-y-2 w-full">
                <span className="text-[10px] font-bold uppercase tracking-wider text-muted-foreground/80 px-1">
                  {t("memory_dock.areas")}
                </span>

                {/* Card: shared project memory (project chats only). */}
                {project && showNavigationMemory && (
                  <AreaCard
                    tone="primary"
                    icon={<Map size={18} />}
                    title={t("memory_dock.card_project_title")}
                    badge={t("memory_dock.card_project_badge")}
                    description={t("memory_dock.card_project_desc")}
                    onClick={() => setView("notes")}
                  />
                )}

                {/* Card: personal memory ("Tu"). */}
                {showNavigationMemory && (
                  <AreaCard
                    tone="emerald"
                    icon={<User size={18} />}
                    title={t("memory_dock.card_user_title")}
                    badge={t("memory_dock.card_user_badge")}
                    description={t("memory_dock.card_user_desc")}
                    onClick={() => setView("user")}
                  />
                )}

                {/* Card: personal saved SQL queries. */}
                {showSqlQueryMemory && (
                  <AreaCard
                    tone="sky"
                    icon={<SearchCode size={18} />}
                    title={t("memory_dock.card_query_title")}
                    badge={t("memory_dock.card_query_badge")}
                    description={t("memory_dock.card_query_desc")}
                    onClick={() => setView("query")}
                  />
                )}

                {!showSqlQueryMemory && !showNavigationMemory && (
                  <p className="p-4 text-xs text-muted-foreground text-center">
                    {t("memory_dock.no_capabilities")}
                  </p>
                )}
              </div>
            </div>
          </div>
        )}

        {/* DETAIL: personal SQL queries of the active profile. */}
        {view === "query" && showSqlQueryMemory && (
          <div className="h-full min-h-0 animate-in fade-in-0 duration-200">
            <QueryMemoryPanel embedded userId={userId} token={token} profileSlug={profileSlug} />
          </div>
        )}

        {/* DETAIL: shared notes of the chat's project. */}
        {view === "notes" && project && showNavigationMemory && (
          <div className="h-full min-h-0 animate-in fade-in-0 duration-200">
            <ProjectMemoryNotesPanel
              embedded
              userId={userId}
              sessionId={sessionId}
              token={token}
              projectSlug={project.slug}
              memoryScope="project"
            />
          </div>
        )}

        {/* DETAIL: personal notes. */}
        {view === "user" && showNavigationMemory && (
          <div className="h-full min-h-0 animate-in fade-in-0 duration-200">
            <UserMemoryNotesPanel embedded userId={userId} sessionId={sessionId} token={token} />
          </div>
        )}
      </div>
    </div>
  );
}

/**
 * Identity of the chat's project: monogram and name in the primary tint (the
 * colour of the project badge in the chat header and of the project page),
 * plus a caption about the open memory area. The whole row links to the
 * project page; it is read-only, not a project selector.
 */
function ProjectContext({ project, caption }: { project: MemoryDockProject; caption: string }) {
  const t = useT();
  return (
    <Link
      href={`/projects/${encodeURIComponent(project.slug)}`}
      title={t("projects_ws.open_project")}
      className="focus-ring group flex min-w-0 flex-1 items-center gap-2.5 rounded-xl px-1.5 py-1 transition-colors hover:bg-card/80"
    >
      <ProjectMark name={project.name} color={project.color} slug={project.slug} size="sm" />
      <span className="min-w-0 flex-1">
        <span className="block truncate text-[13px] font-semibold leading-tight text-foreground">
          {project.name}
        </span>
        <span className="mt-0.5 block truncate text-[11px] leading-tight text-muted-foreground">{caption}</span>
      </span>
      <ArrowUpRight
        size={14}
        className="shrink-0 text-muted-foreground/60 transition-all group-hover:-translate-y-px group-hover:translate-x-px group-hover:text-primary"
        aria-hidden
      />
    </Link>
  );
}

/** Colour sets of the overview cards (static strings so Tailwind keeps them). */
const TONES = {
  // Project memory: primary tint, the colour of projects across the app.
  primary: {
    hover: "hover:border-primary/40",
    icon: "from-primary/15 to-primary/25 text-primary group-hover:bg-primary border-primary/30",
    title: "group-hover:text-primary",
    badge: "bg-primary/10 text-primary",
    chevron: "group-hover:text-primary",
  },
  emerald: {
    hover: "hover:border-emerald-500/40",
    icon: "from-emerald-500/20 to-teal-600/20 text-emerald-600 dark:text-emerald-400 group-hover:bg-emerald-500 border-emerald-500/30",
    title: "group-hover:text-emerald-500",
    badge: "bg-emerald-500/15 text-emerald-600 dark:text-emerald-400",
    chevron: "group-hover:text-emerald-500",
  },
  sky: {
    hover: "hover:border-sky-500/40",
    icon: "from-sky-500/20 to-blue-600/20 text-sky-600 dark:text-sky-400 group-hover:bg-sky-500 border-sky-500/30",
    title: "group-hover:text-sky-500",
    badge: "bg-sky-500/15 text-sky-600 dark:text-sky-400",
    chevron: "group-hover:text-sky-500",
  },
} as const;

/** Overview card opening one memory area. */
function AreaCard({
  tone,
  icon,
  title,
  badge,
  description,
  onClick,
}: {
  tone: keyof typeof TONES;
  icon: React.ReactNode;
  title: string;
  badge: string;
  description: string;
  onClick: () => void;
}) {
  const c = TONES[tone];
  return (
    <button
      type="button"
      onClick={onClick}
      className={cn(
        "group flex w-full items-center justify-between rounded-2xl border border-black/[0.06] dark:border-white/[0.08] bg-card/70 dark:bg-card/40 p-3.5 text-left transition-all duration-200 hover:-translate-y-0.5 hover:bg-card/90 hover:shadow-md cursor-pointer",
        c.hover
      )}
    >
      <div className="flex items-center gap-3">
        <div
          className={cn(
            "flex size-9 shrink-0 items-center justify-center rounded-xl bg-gradient-to-br group-hover:text-white transition-colors shadow-xs border",
            c.icon
          )}
        >
          {icon}
        </div>
        <div>
          <div className="flex items-center gap-2">
            <span className={cn("text-xs font-bold text-foreground transition-colors", c.title)}>{title}</span>
            <span className={cn("rounded-full px-2 py-0.2 text-[9px] font-bold uppercase", c.badge)}>{badge}</span>
          </div>
          <p className="text-[11px] text-muted-foreground mt-0.5">{description}</p>
        </div>
      </div>
      <ChevronRight
        size={15}
        className={cn("shrink-0 text-muted-foreground group-hover:translate-x-0.5 transition-all", c.chevron)}
      />
    </button>
  );
}
