"use client";

/**
 * Inside one project workspace (route `/projects/<slug>`, PLAN_projects.md
 * phase 2).
 *
 * - Header: the project's poster (same colour and paper sheets as in the
 *   list, look of AION Desktop) with name, description, "N membri ·
 *   Proprietario", "Impostazioni" (owner/admin → opens the right panel on the
 *   inline `ProjectSettingsPanel`, no modal) and the panel toggle.
 * - Two-column workspace on wide screens: on the left, "Nuova chat" (the real
 *   chat composer, `ChatWorkspace` in launcher mode: profile, files, modes,
 *   voice) followed by "Le tue chat" (`ProjectChatTree`), shared chats and the
 *   project summary. On the right, `ProjectAssistant` ("Chiedi al progetto"),
 *   the private assistant chat, sticky while the left column scrolls. On
 *   narrow screens the columns stack and the assistant follows the main
 *   sections. The new chat is created with the composer's id (`POST
 *   /v1/projects/<slug>/conversations` with `id`) before the first upload or
 *   at send; then `/c/<id>` opens and sends the prepared turn.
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
  useRef,
  useState,
} from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { ArrowLeft, CalendarClock, FolderKanban, PanelLeft, PanelRightClose, PanelRightOpen, Plus, Settings, Users } from "lucide-react";

import { colorOf, colorStyle } from "@/components/poster/look";
import "@/components/poster/styles";
import { getProject, ProjectsError, type Project } from "@/lib/api/projects";
import { useStoredToken, useStoredUserId } from "@/lib/auth/use-stored-auth";
import { useCurrentUser } from "@/lib/auth/current-user";
import { randomUUID } from "@/lib/uuid";
import { ChatWorkspace } from "@/components/chat/ChatWorkspace";
import { useT } from "@/lib/i18n/use-t";
import { useShellActions } from "@/lib/shell/shell-context";
import { ProjectAssistant } from "./ProjectAssistant";
import { ProjectChatTree } from "./ProjectChatTree";
import { ProjectPageSummary } from "./ProjectPageSummary";
import { SharedChatsSection } from "./SharedChatsSection";
import { ProjectSidePanel, type ProjectPanelTab } from "./ProjectSidePanel";
import { ProjectSheets } from "./ProjectSheets";
import { primaryBtn } from "./project-ui";

/**
 * @param open what the link asked for: `settings` opens the panel on that tab (project managers only), `chat` puts the
 * cursor in the composer
 */
export function ProjectWorkspace({ slug, open }: { slug: string; open?: "settings" | "chat" }) {
  const t = useT();
  const router = useRouter();
  const { setHeader, setDock, setDockOpen, clearChrome, setDockCloseHandler, toggleSidebar } =
    useShellActions();
  const userId = useStoredUserId();
  const token = useStoredToken();
  const { hasFeature } = useCurrentUser();
  const canSchedule = hasFeature("schedules");

  const [project, setProject] = useState<Project | null>(null);
  const [notFound, setNotFound] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Right panel (documents, memory, automations, members…): closed by
  // default so the page opens on the composer and the chats; the user opens
  // it from the button in the header when needed.
  const [panelOpen, setPanelOpen] = useState(open === "settings");
  const [panelTab, setPanelTab] = useState<ProjectPanelTab>(open === "settings" ? "settings" : "docs");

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

  /**
   * Id of the chat the composer on this page will open: the project chat is created
   * with it before the first upload or at send (`ChatWorkspace` launcher).
   */
  const [launchId] = useState(() => randomUUID());
  const composerWrapRef = useRef<HTMLDivElement | null>(null);
  /** Every "new chat" action of the page lands on the composer. */
  const focusComposer = useCallback(() => {
    const input = composerWrapRef.current?.querySelector("textarea");
    composerWrapRef.current?.scrollIntoView({ behavior: "smooth", block: "center" });
    input?.focus({ preventScroll: true });
  }, []);

  // The page carries its own coloured header: the shell bar stays empty.
  useLayoutEffect(() => setHeader(null), [setHeader]);

  // "Nuova chat" on the poster of the list lands on the composer, ready to type.
  const loaded = project !== null;
  useEffect(() => {
    if (loaded && open === "chat") focusComposer();
  }, [loaded, open, focusComposer]);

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
    <div className="po-page min-h-0 flex-1 overflow-y-auto">
      <div className="mx-auto w-full max-w-7xl px-4 py-6 sm:px-6 lg:px-8">
        <div className="space-y-6">
          <div className="ag-scope flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-1">
              <button
                type="button"
                className="ag-btn q sq lg:hidden!"
                onClick={toggleSidebar}
                aria-label={t("cards.open_sidebar")}
                title={t("cards.open_sidebar")}
              >
                <PanelLeft aria-hidden />
              </button>
              <Link
                href="/projects"
                className="focus-ring inline-flex items-center gap-1.5 rounded-lg text-xs font-medium text-muted-foreground hover:text-foreground"
              >
                <ArrowLeft className="h-3.5 w-3.5" aria-hidden />
                {t("projects_ws.back_to_list")}
              </Link>
            </div>
            <div className="flex items-center gap-1.5">
              <button
                type="button"
                className="ag-btn pri"
                onClick={focusComposer}
                title={t("projects_ws.new_chat_in_project")}
                aria-label={t("projects_ws.new_chat_in_project")}
              >
                <Plus aria-hidden />
                <span className="hidden sm:inline">{t("cards.new_chat")}</span>
              </button>
              {project.can_manage ? (
                <button
                  type="button"
                  className="ag-btn"
                  onClick={() => {
                    setPanelTab("settings");
                    setPanelOpen(true);
                  }}
                  title={t("projects_ws.settings")}
                  aria-label={t("projects_ws.settings")}
                >
                  <Settings aria-hidden />
                  <span className="hidden sm:inline">{t("projects_ws.settings_short")}</span>
                </button>
              ) : null}
              {canSchedule ? (
                <button
                  type="button"
                  className="ag-btn"
                  onClick={() => {
                    setPanelTab("automations");
                    setPanelOpen(true);
                  }}
                  title={t("projects_ws.tab_automations")}
                  aria-label={t("projects_ws.tab_automations")}
                >
                  <CalendarClock aria-hidden />
                  <span className="hidden sm:inline">{t("projects_ws.tab_automations")}</span>
                </button>
              ) : null}
              <button
                type="button"
                className="ag-btn sq"
                aria-pressed={panelOpen}
                onClick={() => setPanelOpen((v) => !v)}
                title={t("projects_ws.panel_label")}
                aria-label={t("projects_ws.panel_label")}
              >
                {panelOpen ? <PanelRightClose aria-hidden /> : <PanelRightOpen aria-hidden />}
              </button>
            </div>
          </div>

          <header className="po-hero ag-scope">
            <div className="ag-ps" style={colorStyle(colorOf(project.color, project.slug))}>
              <ProjectSheets name={project.name} />
              <h1>{project.name}</h1>
              {project.description?.trim() ? <p>{project.description}</p> : null}
              <div className="po-meta">
                <span>
                  <Users aria-hidden />
                  <span>{t("projects_ws.members_count", { count: project.members_count })}</span>
                </span>
                <span>
                  <span>
                    {project.role === "owner"
                      ? t("projects_ws.you_own")
                      : t("projects_ws.owned_by", { name: project.owner?.display_name || project.owner?.identifier || "—" })}
                  </span>
                </span>
              </div>
            </div>
          </header>

          {error ? (
            <div className="rounded-2xl border border-destructive/40 bg-destructive/10 px-4 py-3 text-xs text-destructive sm:text-sm">
              {error}
            </div>
          ) : null}

          <div className="po-project-layout">
            <div className="po-project-main space-y-6">
              {/* New chat: the real composer, titled so it is not mistaken for the
                  assistant beside it (which only answers about existing chats). No
                  wrapper may clip it: its menus open over the content below. */}
              <section
                aria-labelledby="project-new-chat-title"
                // No composer (no agent available): no orphan title either.
                className="space-y-2.5 [&:not(:has(textarea))]:hidden"
              >
                <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5 px-1">
                  <div className="flex shrink-0 items-center gap-2">
                    <Plus className="h-4 w-4 shrink-0 self-center text-primary" aria-hidden />
                    <h2 id="project-new-chat-title" className="text-sm font-semibold text-foreground">
                      {t("projects_ws.new_chat_in_project")}
                    </h2>
                  </div>
                  <p className="min-w-0 text-xs text-muted-foreground">{t("projects_ws.new_chat_hint")}</p>
                </div>
                <div ref={composerWrapRef}>
                  <ChatWorkspace
                    conversationId={launchId}
                    launcher={{ projectSlug: project.slug, projectName: project.name }}
                  />
                </div>
              </section>

              <ProjectChatTree
                slug={project.slug}
                onNewChat={focusComposer}
              />
              <SharedChatsSection slug={project.slug} />
              <ProjectPageSummary
                project={project}
                onOpenPanel={(tab) => {
                  setPanelTab(tab);
                  setPanelOpen(true);
                }}
                onNewChat={focusComposer}
              />
            </div>

            <aside className="po-project-side" aria-label={t("projects_ws.assistant_title")}>
              <ProjectAssistant key={project.slug} project={project} />
            </aside>
          </div>
        </div>
      </div>
    </div>
  );
}
