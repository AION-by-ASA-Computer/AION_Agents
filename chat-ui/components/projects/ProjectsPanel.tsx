"use client";

/**
 * "Progetti" page (route `/projects`): a grid of posters, one per shared workspace the user owns or was invited to.
 *
 * Role: lists the projects by latest activity and runs their actions: open, start a chat (the project page with the
 * cursor in the composer), settings and delete, the last two only for who may do them (`can_manage`, `can_own`). When
 * the user has both kinds, their own projects and the shared ones are two groups. With no project the page shows
 * ready examples. Look of the AION Desktop Projects page, shared with the agents and automations pages.
 * Without the `projects` chat feature the backend answers `403 feature_not_allowed` and the page says so.
 */
import { Clock, Ellipsis, FileText, Loader2, MessageSquare, Plus, Search, Settings, Trash2, Users } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useState, type CSSProperties } from "react";

import { tileSpan } from "@/components/poster/grid-fill";
import { colorFor, colorOf, colorStyle } from "@/components/poster/look";
import { anchorOf, type MenuAnchor } from "@/components/poster/menu-anchor";
import { PosterMenu, type PosterMenuItem } from "@/components/poster/PosterMenu";
import { PosterPage } from "@/components/poster/PosterPage";
import { useToast } from "@/components/poster/useToast";
import { isFeatureNotAllowed } from "@/lib/api/feature-errors";
import { listProjects, PROJECTS_CHANGED_EVENT, type Project } from "@/lib/api/projects";
import { useStoredToken, useStoredUserId } from "@/lib/auth/use-stored-auth";
import { useT } from "@/lib/i18n/use-t";
import { DeleteProjectDialog } from "./DeleteProjectDialog";
import { NewProjectDialog, type ProjectSeed } from "./NewProjectDialog";
import { formatRelative, slugPreview } from "./project-ui";
import { ProjectSheets } from "./ProjectSheets";

/** The search box appears once the list is long enough to need it. */
const SEARCH_FROM = 7;

/** First-run examples: texts in `projects_ui.examples.<id>`. */
const EXAMPLES = ["report", "tender", "research", "manual"];

/** Sort key: most recent activity first (the caller's latest chat, else the project's own update). */
const activityKey = (p: Project): string => p.last_activity_at || p.updated_at || p.created_at || "";

const hrefOf = (p: Project) => `/projects/${encodeURIComponent(p.slug)}`;

/**
 * One project. A click anywhere that is not another button opens it: the hit area of "Apri" covers the poster (`.hit`).
 * @param wide double width (the latest of its group); @param index place in the grid, for the staggered entrance
 * @param onMenu omitted when the caller has nothing to manage in this project
 */
function ProjectPoster({ project, wide, index, onMenu }: { project: Project; wide: boolean; index: number; onMenu?: (trigger: HTMLElement) => void }) {
  const t = useT();
  // Without a description, the start of the instructions says what the project is about.
  const summary = project.description?.trim() || project.soul_excerpt?.trim();
  const active = formatRelative(activityKey(project));
  const members = (project.members_preview ?? []).map((m) => m.name).join(", ");
  return (
    <li className={`ag-ps${wide ? " w" : ""}`} style={{ ...colorStyle(colorOf(project.color, project.slug)), "--i": index } as CSSProperties}>
      <ProjectSheets name={project.name} />
      <h2>{project.name}</h2>
      {summary ? <p>{summary}</p> : null}
      <div className="po-meta">
        {project.role !== "owner" ? (
          <span>
            <span>{t("projects_ws.owned_by", { name: project.owner?.display_name || project.owner?.identifier || "—" })}</span>
          </span>
        ) : null}
        {/* Roles that can do more than a member are named on the poster. */}
        {project.role === "admin" || project.role === "maintainer" ? (
          <span>
            <span>{t(`projects_ws.role_${project.role}`)}</span>
          </span>
        ) : null}
        <span title={t("projects_ws.card_chats")}>
          <MessageSquare aria-label={t("projects_ws.card_chats")} />
          {project.chats_count ?? 0}
        </span>
        <span title={t("projects_ws.card_docs")}>
          <FileText aria-label={t("projects_ws.card_docs")} />
          {project.documents_count ?? 0}
        </span>
        <span title={members || t("projects_ws.card_members")}>
          <Users aria-label={t("projects_ws.card_members")} />
          {project.members_count}
        </span>
        {active ? (
          <span title={t("projects_ws.card_active", { when: active })}>
            <Clock aria-hidden />
            {active}
          </span>
        ) : null}
      </div>
      <div className="ac">
        <Link href={`${hrefOf(project)}?open=chat`} className="ag-btn go">
          {t("cards.new_chat")}
        </Link>
        <Link href={hrefOf(project)} className="ag-btn hit">
          {t("projects_ui.open")}
        </Link>
        {project.can_manage ? (
          <Link
            href={`${hrefOf(project)}?open=settings`}
            className="ag-btn sq"
            title={t("projects_ws.settings")}
            aria-label={`${t("projects_ws.settings")}: ${project.name}`}
          >
            <Settings aria-hidden />
          </Link>
        ) : null}
        {onMenu ? (
          <button
            type="button"
            className="ag-btn sq"
            aria-haspopup="menu"
            aria-label={t("cards.moreFor", { name: project.name })}
            title={t("cards.more")}
            onClick={(e) => onMenu(e.currentTarget)}
          >
            <Ellipsis aria-hidden />
          </button>
        ) : null}
      </div>
    </li>
  );
}

/** First run: the invitation to create a project beside four examples, which open the dialog already filled. */
function FirstRun({ onCreate }: { onCreate: (seed: ProjectSeed) => void }) {
  const t = useT();
  return (
    <div className="po-first">
      <button type="button" className="ag-nw" onClick={() => onCreate({})}>
        <Plus aria-hidden />
        <b>{t("projects_ui.first_title")}</b>
        <p>{t("projects_ui.first_text")}</p>
      </button>
      <ul className="po-exs">
        {EXAMPLES.map((id, i) => {
          const name = t(`projects_ui.examples.${id}.name`);
          const description = t(`projects_ui.examples.${id}.desc`);
          return (
            <li key={id} style={{ "--i": i + 1 } as CSSProperties}>
              <button type="button" className="ag-ps po-ex" style={colorStyle(colorFor(slugPreview(name)))} onClick={() => onCreate({ name, description })}>
                <ProjectSheets name={name} />
                <b className="t">{name}</b>
                <span className="d">{description}</span>
              </button>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

/** The page. */
export function ProjectsPanel() {
  const t = useT();
  const router = useRouter();
  const userId = useStoredUserId();
  const token = useStoredToken();
  const { text: toast, say } = useToast();
  /** Null until the first load finished. */
  const [projects, setProjects] = useState<Project[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [forbidden, setForbidden] = useState(false);
  const [query, setQuery] = useState("");
  const [menu, setMenu] = useState<(MenuAnchor & { project: Project }) | null>(null);
  /** Seed of the open creation dialog (empty for a blank one); null when closed. */
  const [creating, setCreating] = useState<ProjectSeed | null>(null);
  const [deleting, setDeleting] = useState<Project | null>(null);

  const load = useCallback(async () => {
    if (!userId) return;
    try {
      setProjects(await listProjects(userId, token));
      setError(null);
      setForbidden(false);
    } catch (err) {
      setProjects((prev) => prev ?? []);
      const denied = isFeatureNotAllowed(err);
      setForbidden(denied);
      setError(denied ? t("features.not_allowed") : err instanceof Error ? err.message : String(err));
    }
  }, [userId, token, t]);

  // Load on mount and whenever a project changes anywhere in the app (sidebar, project page).
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- fetch on mount / auth change
    void load();
    const onChanged = () => void load();
    window.addEventListener(PROJECTS_CHANGED_EVENT, onChanged);
    return () => window.removeEventListener(PROJECTS_CHANGED_EVENT, onChanged);
  }, [load]);

  const q = query.trim().toLowerCase();
  const visible = useMemo(
    () =>
      [...(projects ?? [])]
        .filter((p) => !q || [p.name, p.description, p.soul_excerpt].some((text) => (text ?? "").toLowerCase().includes(q)))
        .sort((a, b) => activityKey(b).localeCompare(activityKey(a))),
    [projects, q],
  );
  const owned = visible.filter((p) => p.role === "owner");
  const shared = visible.filter((p) => p.role !== "owner");
  const count = projects?.length ?? 0;

  /** What the caller may do on `project` besides opening it. */
  const itemsFor = (project: Project): PosterMenuItem[] =>
    project.can_own
      ? [{ icon: Trash2, label: t("projects_ws.delete"), danger: true, onSelect: () => setDeleting(project) }]
      : [];

  /** Posters of `list`; the dashed tile closes the grid of the user's own projects. */
  const grid = (list: Project[], withTile: boolean) => (
    <ul className="ag-gr po-gr">
      {list.map((p, i) => (
        <ProjectPoster
          key={p.slug}
          project={p}
          index={i}
          // The latest project is wider, unless a search is narrowing the list.
          wide={i === 0 && !q}
          // Pressing the button of the menu that is already open closes it.
          onMenu={itemsFor(p).length ? (trigger) => setMenu(menu?.trigger === trigger ? null : { project: p, ...anchorOf(trigger) }) : undefined}
        />
      ))}
      {withTile && !q ? (
        // With no poster before it the tile takes the whole row.
        <li className="po-new" style={list.length ? tileSpan(list.length) : ({ "--s3": 3, "--s2": 2 } as CSSProperties)}>
          <button type="button" className="ag-nw" onClick={() => setCreating({})}>
            <Plus aria-hidden />
            <b>{t("projects_ws.new")}</b>
            <p>{t("projects_ui.new_tile")}</p>
          </button>
        </li>
      ) : null}
    </ul>
  );

  return (
    <PosterPage
      title={t("projects_ws.title")}
      subtitle={t("projects_ws.subtitle")}
      error={error}
      toast={toast}
      action={
        count > 0 && !forbidden ? (
          <button type="button" className="ag-btn pri" onClick={() => setCreating({})}>
            <Plus aria-hidden />
            {t("projects_ws.new")}
          </button>
        ) : null
      }
    >
      {projects === null ? (
        <p className="ag-none">
          <Loader2 className="mx-auto mb-2 animate-spin" size={16} aria-hidden />
          {t("projects_ws.loading")}
        </p>
      ) : null}
      {projects !== null && count === 0 && !error ? <FirstRun onCreate={setCreating} /> : null}

      {count >= SEARCH_FROM ? (
        <div className="po-bar">
          <label className="ag-find" style={{ marginLeft: 0 }}>
            <Search aria-hidden />
            <input
              type="search"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder={t("projects_ws.search_projects")}
              aria-label={t("projects_ws.search_projects")}
            />
          </label>
        </div>
      ) : null}
      {q && visible.length === 0 ? <p className="ag-none">{t("projects_ws.search_projects_empty", { q: query.trim() })}</p> : null}

      {/* Headings only when there is something to tell apart. */}
      {visible.length > 0 && shared.length === 0 ? grid(owned, true) : null}
      {shared.length > 0 ? (
        <>
          {owned.length > 0 || !q ? (
            <section className="po-group">
              <h2>
                {t("projects_ws.section_owned")} <span>{owned.length}</span>
              </h2>
              {grid(owned, true)}
            </section>
          ) : null}
          <section className="po-group">
            <h2>
              {t("projects_ws.section_shared")} <span>{shared.length}</span>
            </h2>
            {grid(shared, false)}
          </section>
        </>
      ) : null}

      {menu ? <PosterMenu anchor={menu} items={itemsFor(menu.project)} onClose={() => setMenu(null)} /> : null}
      {creating ? <NewProjectDialog seed={creating} onClose={() => setCreating(null)} onCreated={(p) => router.push(hrefOf(p))} /> : null}
      {deleting ? (
        <DeleteProjectDialog
          project={deleting}
          onClose={() => setDeleting(null)}
          onDeleted={() => {
            say(t("projects_ui.deleted", { name: deleting.name }));
            setDeleting(null);
          }}
        />
      ) : null}
    </PosterPage>
  );
}
