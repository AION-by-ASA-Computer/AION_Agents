"use client";

/**
 * Inside one project workspace (route `/projects/<slug>`, PLAN_projects.md
 * phase 2), in the neutral AION look of the other shell sections.
 *
 * - Header (`ShellSectionHeader`): back to the project list, project monogram,
 *   name and "N membri · Proprietario"; "Impostazioni" (gear, owner/admin →
 *   opens the right panel on the inline `ProjectSettingsPanel`, next to the
 *   Members tab — no modal).
 * - Top: "Nuova chat" (opens an empty project chat at `/c/<id>`), then
 *   `ProjectAssistant`, the private "ask the project" chat that stays on the
 *   home.
 * - Main column: "Le tue chat" (`ProjectChatTree`): the user's own chats of
 *   the project (private, D3) with their project folders, the same tree and
 *   actions as the sidebar "Progetti" section (folders, drag & drop, rename,
 *   delete).
 * - Right panel (shell dock, like the chat's right panel): `ProjectSidePanel`
 *   with the tabs "Documenti", "Istruzioni", "Memoria", "Membri". Closed by
 *   default; toggled by the header button or its own X.
 *
 * Every write is re-checked by the backend (`403 project_owner_only`).
 */

import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useState,
} from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  ArrowRight,
  FolderKanban,
  Loader2,
  PanelRight,
  Plus,
  Settings2,
} from "lucide-react";

import { ShellSectionHeader } from "@/components/layout/ShellSectionHeader";
import { createProjectConversation, getProject, ProjectsError, type Project } from "@/lib/api/projects";
import { useStoredToken, useStoredUserId } from "@/lib/auth/use-stored-auth";
import { randomUUID } from "@/lib/uuid";
import { useT } from "@/lib/i18n/use-t";
import { useShellActions } from "@/lib/shell/shell-context";
import { ProjectAssistant } from "./ProjectAssistant";
import { ProjectChatTree } from "./ProjectChatTree";
import { ProjectPageSummary } from "./ProjectPageSummary";
import { SharedChatsSection } from "./SharedChatsSection";
import { ProjectSidePanel, type ProjectPanelTab } from "./ProjectSidePanel";
import {
  iconBtn,
  initials,
  primaryBtn,
} from "./project-ui";

export function ProjectWorkspace({ slug }: { slug: string }) {
  const t = useT();
  const router = useRouter();
  const { setHeader, setDock, setDockOpen, clearChrome, setDockCloseHandler } =
    useShellActions();
  const userId = useStoredUserId();
  const token = useStoredToken();

  const [project, setProject] = useState<Project | null>(null);
  const [notFound, setNotFound] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Right panel (documents, memory, automations, members…): closed by
  // default so the page opens on the composer and the chats; the user opens
  // it from the header toggle when needed.
  const [panelOpen, setPanelOpen] = useState(false);
  const [panelTab, setPanelTab] = useState<ProjectPanelTab>("docs");

  const load = useCallback(async () => {
    if (!userId) return;
    try {
      setProject(await getProject(userId, slug, token));
    } catch (err) {
      if (
        err instanceof ProjectsError &&
        (err.status === 404 || err.status === 403)
      )
        setNotFound(true);
      else setError(err instanceof Error ? err.message : String(err));
    }
  }, [userId, token, slug]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- fetch on mount / slug change
    void load();
  }, [load]);

  // Members count in the header follows invites / removals.
  const reloadProject = useCallback(() => {
    getProject(userId, slug, token)
      .then(setProject)
      .catch(() => undefined);
  }, [userId, slug, token]);

  const [opening, setOpening] = useState(false);
  /** Opens an empty chat of the project (same as the "+" of the sidebar). */
  const newChat = useCallback(async () => {
    setOpening(true);
    setError(null);
    try {
      const id = randomUUID();
      await createProjectConversation(userId, slug, token, null, id);
      router.push(`/c/${id}`);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setOpening(false);
    }
  }, [userId, slug, token, router]);

  // Header actions: settings (owner only) and the right-panel toggle.
  const headerAction = useMemo(() => {
    if (!project) return null;
    const toggleLabel = panelOpen
      ? t("header.toggle_dock.hide")
      : t("header.toggle_dock.show");
    return (
      <div className="flex items-center gap-1.5">
        {project.can_manage ? (
          <button
            type="button"
            className={iconBtn}
            title={t("projects_ws.settings")}
            aria-label={t("projects_ws.settings")}
            onClick={() => {
              setPanelTab("settings");
              setPanelOpen(true);
            }}
          >
            <Settings2 className="h-4 w-4" aria-hidden />
          </button>
        ) : null}
        <button
          type="button"
          className={iconBtn}
          title={toggleLabel}
          aria-label={toggleLabel}
          aria-pressed={panelOpen}
          onClick={() => setPanelOpen((v) => !v)}
        >
          <PanelRight className="h-4 w-4" aria-hidden />
        </button>
      </div>
    );
  }, [project, panelOpen, t]);

  const subtitle = project
    ? [
        t("projects_ws.members_count", { count: project.members_count }),
        project.role === "owner"
          ? t("projects_ws.you_own")
          : t("projects_ws.owned_by", {
              name:
                project.owner?.display_name || project.owner?.identifier || "—",
            }),
        project.role === "admin"
          ? t("projects_ws.role_admin")
          : project.role === "maintainer"
            ? t("projects_ws.role_maintainer")
            : null,
      ]
        .filter(Boolean)
        .join(" · ")
    : undefined;

  useLayoutEffect(() => {
    setHeader(
      <ShellSectionHeader
        backHref="/projects"
        title={project?.name ?? t("projects_ws.title")}
        subtitle={subtitle}
        icon={
          project ? (
            <span className="text-xs font-bold tracking-tight">
              {initials(project.name)}
            </span>
          ) : (
            <FolderKanban className="h-5 w-5" aria-hidden />
          )
        }
        action={headerAction}
      />,
    );
  }, [setHeader, project, subtitle, headerAction, t]);

  // Right panel in the shell dock (same slot as the chat's right panel).
  useLayoutEffect(() => {
    setDock(
      project ? (
        <ProjectSidePanel
          project={project}
          tab={panelTab}
          onTabChange={setPanelTab}
          onClose={() => setPanelOpen(false)}
          onMembersChanged={reloadProject}
          onProjectChanged={setProject}
          onLeft={() => router.push("/projects")}
        />
      ) : null,
    );
    setDockOpen(Boolean(project) && panelOpen);
  }, [setDock, setDockOpen, project, panelTab, panelOpen, reloadProject, router]);

  // Shell close actions (mobile overlay backdrop, dock close) hide the panel.
  useLayoutEffect(() => {
    setDockCloseHandler(() => setPanelOpen(false));
    return () => setDockCloseHandler(null);
  }, [setDockCloseHandler]);

  useLayoutEffect(() => () => clearChrome(), [clearChrome]);

  if (notFound) {
    return (
      <div className="flex flex-1 flex-col items-center justify-center gap-4 p-8 text-center">
        <FolderKanban
          className="h-8 w-8 text-muted-foreground"
          strokeWidth={1.5}
          aria-hidden
        />
        <p className="max-w-[40ch] text-sm text-muted-foreground">
          {t("projects_ws.not_found")}
        </p>
        <Link href="/projects" className={primaryBtn}>
          {t("projects_ws.back_to_list")}
        </Link>
      </div>
    );
  }
  if (!project) {
    return (
      <div className="flex flex-1 items-center justify-center p-8 text-sm text-muted-foreground">
        {error ?? t("projects_ws.loading")}
      </div>
    );
  }

  return (
    <div className="min-h-0 flex-1 overflow-y-auto">
      <div className="mx-auto max-w-4xl space-y-8 px-4 py-8 sm:px-6 lg:px-8">
        <div className="mx-auto w-full max-w-3xl space-y-4">
          {project.description ? (
            <p className="text-sm leading-relaxed text-muted-foreground">{project.description}</p>
          ) : null}
          {/* New chat: a solid action card, visually apart from the assistant
              below (which only answers about existing chats). */}
          <button
            type="button"
            onClick={() => void newChat()}
            disabled={opening}
            className="focus-ring group flex w-full cursor-pointer items-center gap-3 rounded-3xl bg-zinc-900 px-4 py-3.5 text-left text-white shadow-sm transition hover:bg-zinc-800 disabled:cursor-wait disabled:opacity-70 dark:bg-zinc-100 dark:text-zinc-900 dark:hover:bg-white"
          >
            <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-2xl bg-white/15 dark:bg-zinc-900/10">
              {opening ? (
                <Loader2 className="h-5 w-5 animate-spin" aria-hidden />
              ) : (
                <Plus className="h-5 w-5" aria-hidden />
              )}
            </span>
            <span className="min-w-0 flex-1">
              <span className="block text-sm font-semibold">{t("projects_ws.new_chat_in_project")}</span>
              <span className="block truncate text-xs opacity-70">{t("projects_ws.new_chat_hint")}</span>
            </span>
            <ArrowRight className="h-4 w-4 shrink-0 opacity-60 transition-transform group-hover:translate-x-0.5" aria-hidden />
          </button>
          <ProjectAssistant key={project.slug} project={project} />
        </div>

        <div className="mx-auto w-full min-w-0 max-w-3xl space-y-6">
          {error ? (
            <div className="rounded-2xl border border-destructive/40 bg-destructive/10 px-4 py-3 text-xs text-destructive sm:text-sm">
              {error}
            </div>
          ) : null}
          <ProjectChatTree
            slug={project.slug}
            onNewChat={() => void newChat()}
          />
          <SharedChatsSection slug={project.slug} />
          <ProjectPageSummary
            project={project}
            onOpenPanel={(tab) => {
              setPanelTab(tab);
              setPanelOpen(true);
            }}
            onNewChat={() => void newChat()}
          />
        </div>
      </div>

    </div>
  );
}
