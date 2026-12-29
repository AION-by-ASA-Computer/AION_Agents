"use client";

/**
 * "Progetti" section (route `/projects`, sidebar entry next to Chat,
 * Integrazioni, Automazioni and I miei profili): the shared project
 * workspaces the user owns or was invited to (PLAN_projects.md, phase 2).
 *
 * Each project is a card that says what it is and how alive it is: monogram
 * and name, who owns it, what it is about (description, or the start of its
 * instructions `soul_excerpt`), the caller's chats, documents and members
 * (avatar stack from `members_preview`) and the last activity. The projects
 * are split into "I tuoi progetti" (owner) and "Condivisi con te" (member),
 * each sorted by activity; on wide screens the most recent one of a group is
 * a wider card. Projects are created from the header button only; a search
 * box appears once there are many projects. A card opens the project
 * page (`/projects/<slug>`, `ProjectWorkspace`). Without the `projects` chat
 * feature the backend answers `403 feature_not_allowed` and the page shows
 * the shared "not enabled" message.
 */

import { useCallback, useEffect, useLayoutEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  ArrowUpRight,
  FileText,
  FolderKanban,
  FolderPlus,
  MessageSquare,
  Plus,
  ScrollText,
  Search,
  Users,
} from "lucide-react";

import { ShellSectionHeader } from "@/components/layout/ShellSectionHeader";
import { ModalShell } from "@/components/my-profiles/ModalShell";
import { isFeatureNotAllowed } from "@/lib/api/feature-errors";
import { createProject, listProjects, type Project } from "@/lib/api/projects";
import { useStoredToken, useStoredUserId } from "@/lib/auth/use-stored-auth";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";
import { useShellActions } from "@/lib/shell/shell-context";
import { fieldCls, formatRelative, initials, primaryBtn, ProjectMark, secondaryBtn } from "./project-ui";

/** Search box appears once the list is long enough to need it. */
const SEARCH_FROM = 7;

/** Most recent first (the caller's latest chat, else the project's own update). */
function activityKey(p: Project): string {
  return p.last_activity_at || p.updated_at || p.created_at || "";
}

/** One figure of a card ("3" over "Chat"): fixed labels, so no plural forms are needed. */
function Stat({ icon, value, label }: { icon: React.ReactNode; value: number; label: string }) {
  return (
    <div className="min-w-0">
      <div className="flex items-center gap-1.5 text-muted-foreground">
        {icon}
        <span className="truncate text-[11px]">{label}</span>
      </div>
      <p className="mt-0.5 text-lg font-semibold leading-none tabular-nums text-foreground">{value}</p>
    </div>
  );
}

/** Overlapping initials of the first members (owner first), "+N" for the rest. */
function MemberStack({ project }: { project: Project }) {
  const people = project.members_preview ?? [];
  const extra = Math.max(0, project.members_count - people.length);
  if (people.length === 0) return null;
  return (
    <div className="flex items-center" aria-hidden>
      <div className="flex -space-x-1.5">
        {people.map((m, i) => (
          <span
            key={`${m.name}-${i}`}
            title={m.name}
            className={cn(
              "flex h-6 w-6 items-center justify-center rounded-full text-[9px] font-bold ring-2 ring-card",
              m.is_owner ? "bg-primary/15 text-primary" : "bg-muted text-muted-foreground dark:bg-zinc-800 dark:text-zinc-300",
            )}
          >
            {initials(m.name)}
          </span>
        ))}
      </div>
      {extra > 0 ? <span className="ml-1.5 text-[11px] tabular-nums text-muted-foreground">+{extra}</span> : null}
    </div>
  );
}

/** Role badge of a shared project (maintainer / admin / member). */
function roleKey(role: Project["role"]): string {
  return role === "owner"
    ? "projects_ws.role_owner"
    : role === "admin"
      ? "projects_ws.role_admin"
      : role === "maintainer"
        ? "projects_ws.role_maintainer"
        : "projects_ws.role_member";
}

/**
 * One project card. Header (tinted with the project colour): monogram, name,
 * owner. Body: what the project is about. Figures: the caller's chats,
 * documents, members. Footer: member avatars and last activity. `featured`
 * (latest project of a group, wide screens): two columns wide, longer summary.
 */
function ProjectCard({ project, featured = false }: { project: Project; featured?: boolean }) {
  const t = useT();
  const active = formatRelative(project.last_activity_at ?? project.updated_at ?? project.created_at);
  const summary = project.description?.trim() || project.soul_excerpt?.trim() || "";
  const fromSoul = !project.description?.trim() && Boolean(project.soul_excerpt?.trim());
  const owner =
    project.role === "owner"
      ? t("projects_ws.you_own")
      : t("projects_ws.owned_by", { name: project.owner?.display_name || project.owner?.identifier || "—" });

  return (
    <Link
      href={`/projects/${encodeURIComponent(project.slug)}`}
      className={cn(
        "focus-ring group flex h-full flex-col overflow-hidden rounded-3xl border border-border/80 bg-card shadow-xs transition-[border-color,box-shadow] duration-200 hover:border-primary/30 hover:shadow-[0_10px_30px_-12px_rgb(0_0_0/0.22)] dark:border-white/10 dark:hover:border-primary/40",
        featured && "lg:col-span-2",
      )}
    >
      <div className="flex items-start gap-3.5 border-b border-border/60 bg-gradient-to-b from-primary/[0.07] to-primary/[0.01] px-5 pb-4 pt-5 dark:border-white/10">
        <ProjectMark name={project.name} size={featured ? "lg" : "md"} />
        <div className="min-w-0 flex-1 pt-0.5">
          <h3
            className={cn(
              "truncate font-semibold tracking-tight text-foreground",
              featured ? "text-lg" : "text-[15px]",
            )}
          >
            {project.name}
          </h3>
          <div className="mt-0.5 flex min-w-0 items-center gap-1.5">
            <p className="min-w-0 truncate text-xs text-muted-foreground">{owner}</p>
            {project.role !== "owner" ? (
              <span
                title={t(roleKey(project.role))}
                className={cn(
                  "shrink-0 rounded-full px-1.5 py-0.5 text-[10px] font-semibold",
                  project.role === "admin"
                    ? "bg-primary/15 text-primary"
                    : project.role === "maintainer"
                      ? "bg-sky-500/15 text-sky-700 dark:text-sky-300"
                      : "bg-muted text-muted-foreground dark:bg-zinc-800",
                )}
              >
                {t(roleKey(project.role))}
              </span>
            ) : null}
          </div>
        </div>
        <ArrowUpRight
          className="mt-0.5 h-4 w-4 shrink-0 text-muted-foreground/50 transition-[transform,color] duration-200 group-hover:-translate-y-0.5 group-hover:translate-x-0.5 group-hover:text-primary"
          aria-hidden
        />
      </div>

      <div className="flex flex-1 flex-col px-5 pb-5 pt-4">
        {summary ? (
          <p
            className={cn(
              "text-[13px] leading-relaxed text-foreground/80",
              featured ? "line-clamp-4 max-w-[68ch]" : "line-clamp-3",
            )}
          >
            {fromSoul ? (
              <ScrollText
                className="mr-1.5 inline h-3.5 w-3.5 -translate-y-px text-muted-foreground"
                aria-label={t("projects_ws.card_from_instructions")}
              />
            ) : null}
            {summary}
          </p>
        ) : (
          <p className="text-[13px] leading-relaxed text-muted-foreground">
            {project.role === "owner" ? t("projects_ws.card_no_summary_owner") : t("projects_ws.card_no_summary")}
          </p>
        )}

        <div className="mt-auto pt-5">
          <div className="grid grid-cols-3 gap-3 border-t border-border/60 pt-4 dark:border-white/10">
            <Stat
              icon={<MessageSquare className="h-3.5 w-3.5 shrink-0" aria-hidden />}
              value={project.chats_count ?? 0}
              label={t("projects_ws.card_chats")}
            />
            <Stat
              icon={<FileText className="h-3.5 w-3.5 shrink-0" aria-hidden />}
              value={project.documents_count ?? 0}
              label={t("projects_ws.card_docs")}
            />
            <Stat
              icon={<Users className="h-3.5 w-3.5 shrink-0" aria-hidden />}
              value={project.members_count}
              label={t("projects_ws.card_members")}
            />
          </div>
          <div className="mt-4 flex items-center justify-between gap-3">
            <MemberStack project={project} />
            {active ? (
              <span className="ml-auto shrink-0 text-[11px] text-muted-foreground">
                {t("projects_ws.card_active", { when: active })}
              </span>
            ) : null}
          </div>
        </div>
      </div>
    </Link>
  );
}

/**
 * One group of the list ("I tuoi progetti" / "Condivisi con te"): heading
 * with count and a line saying what the group is, then the cards (latest
 * first, featured on wide screens).
 */
function ProjectGroup({
  title,
  hint,
  projects,
}: {
  title: string;
  hint: string;
  projects: Project[];
}) {
  if (projects.length === 0) return null;
  return (
    <section className="space-y-4">
      <div className="px-1">
        <h2 className="flex items-center gap-2 text-base font-semibold tracking-tight text-foreground">
          {title}
          <span className="rounded-full bg-muted px-2 py-0.5 text-[11px] font-semibold tabular-nums text-muted-foreground dark:bg-zinc-800">
            {projects.length}
          </span>
        </h2>
        <p className="mt-1 text-sm text-muted-foreground">{hint}</p>
      </div>
      <div className="grid grid-cols-1 items-stretch gap-4 md:grid-cols-2 lg:grid-cols-3">
        {projects.map((p, i) => (
          <ProjectCard key={p.slug} project={p} featured={i === 0 && projects.length > 1} />
        ))}
      </div>
    </section>
  );
}

/** Creation dialog: name and description only (the slug is derived server-side). */
function NewProjectDialog({
  onClose,
  onCreated,
}: {
  onClose: () => void;
  onCreated: (project: Project) => void;
}) {
  const t = useT();
  const userId = useStoredUserId();
  const token = useStoredToken();
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async () => {
    if (!name.trim()) return;
    setBusy(true);
    setError(null);
    try {
      onCreated(await createProject(userId, { name: name.trim(), description: description.trim() || null }, token));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const input = fieldCls;
  return (
    <ModalShell
      icon={<FolderPlus className="h-5 w-5" aria-hidden />}
      title={t("projects_ws.new_title")}
      subtitle={t("projects_ws.new_subtitle")}
      closeLabel={t("btn.cancel")}
      onClose={onClose}
      footer={
        <>
          <button type="button" onClick={onClose} className={secondaryBtn}>
            {t("btn.cancel")}
          </button>
          <button
            type="button"
            disabled={busy || !name.trim()}
            onClick={() => void submit()}
            className={primaryBtn}
          >
            {busy ? t("projects_ws.creating") : t("projects_ws.create")}
          </button>
        </>
      }
    >
      <div className="space-y-4">
        <label className="block space-y-1.5">
          <span className="text-sm font-medium">{t("projects_ws.field_name")}</span>
          <input autoFocus maxLength={256} value={name} onChange={(e) => setName(e.target.value)} className={input} />
        </label>
        <label className="block space-y-1.5">
          <span className="text-sm font-medium">
            {t("projects_ws.field_description")}{" "}
            <span className="font-normal text-muted-foreground">· {t("projects_ws.optional")}</span>
          </span>
          <textarea
            rows={3}
            maxLength={4000}
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            className={`${input} resize-none`}
          />
        </label>
        <p className="text-xs text-muted-foreground">{t("projects_ws.new_hint")}</p>
        {error ? <p className="text-xs text-destructive">{error}</p> : null}
      </div>
    </ModalShell>
  );
}

/** Search (long lists only) and the two groups, each sorted by activity. */
function ProjectGroups({
  projects,
  query,
  onQueryChange,
}: {
  projects: Project[];
  query: string;
  onQueryChange: (q: string) => void;
}) {
  const t = useT();
  const q = query.trim().toLowerCase();
  const visible = useMemo(
    () =>
      [...projects]
        .filter(
          (p) =>
            !q ||
            p.name.toLowerCase().includes(q) ||
            (p.description ?? "").toLowerCase().includes(q) ||
            (p.soul_excerpt ?? "").toLowerCase().includes(q),
        )
        .sort((a, b) => activityKey(b).localeCompare(activityKey(a))),
    [projects, q],
  );
  const owned = visible.filter((p) => p.role === "owner");
  const shared = visible.filter((p) => p.role !== "owner");

  return (
    <div className="space-y-12">
      {projects.length >= SEARCH_FROM ? (
        <label className="flex max-w-md items-center gap-2 rounded-xl border border-border/80 bg-background px-3 py-2 transition focus-within:border-zinc-400 focus-within:ring-2 focus-within:ring-zinc-400/20 dark:border-white/10 dark:bg-zinc-900/60">
          <Search className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden />
          <input
            value={query}
            onChange={(e) => onQueryChange(e.target.value)}
            placeholder={t("projects_ws.search_projects")}
            aria-label={t("projects_ws.search_projects")}
            className="min-w-0 flex-1 bg-transparent text-sm outline-none placeholder:text-muted-foreground/80"
          />
        </label>
      ) : null}
      {q && visible.length === 0 ? (
        <p className="px-1 text-sm text-muted-foreground">{t("projects_ws.search_projects_empty", { q: query.trim() })}</p>
      ) : (
        <>
          <ProjectGroup
            title={t("projects_ws.section_owned")}
            hint={t("projects_ws.section_owned_hint")}
            projects={owned}
          />
          <ProjectGroup
            title={t("projects_ws.section_shared")}
            hint={t("projects_ws.section_shared_hint")}
            projects={shared}
          />
        </>
      )}
    </div>
  );
}

export function ProjectsPanel() {
  const t = useT();
  const router = useRouter();
  const { setHeader, setDock, setDockOpen, clearChrome } = useShellActions();
  const userId = useStoredUserId();
  const token = useStoredToken();

  const [projects, setProjects] = useState<Project[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const [query, setQuery] = useState("");

  const load = useCallback(async () => {
    if (!userId) return;
    setError(null);
    try {
      setProjects(await listProjects(userId, token));
    } catch (err) {
      setProjects([]);
      setError(isFeatureNotAllowed(err) ? t("features.not_allowed") : err instanceof Error ? err.message : String(err));
    }
  }, [userId, token, t]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- fetch on mount / auth change
    void load();
  }, [load]);

  const headerAction = useMemo(
    () => (
      <button
        type="button"
        onClick={() => setCreating(true)}
        className={primaryBtn}
      >
        <Plus className="h-4 w-4" aria-hidden />
        {t("projects_ws.new")}
      </button>
    ),
    [t],
  );

  useLayoutEffect(() => {
    setHeader(
      <ShellSectionHeader
        title={t("projects_ws.title")}
        subtitle={t("projects_ws.subtitle")}
        icon={<FolderKanban className="h-5 w-5" aria-hidden />}
        action={headerAction}
      />,
    );
    setDock(null);
    setDockOpen(false);
  }, [setHeader, setDock, setDockOpen, t, headerAction]);

  useLayoutEffect(() => () => clearChrome(), [clearChrome]);

  return (
    <div className="min-h-0 flex-1 overflow-y-auto">
      <div className="mx-auto max-w-6xl space-y-6 px-4 py-8 sm:px-6 lg:px-8">
        {error ? (
          <div className="rounded-2xl border border-destructive/40 bg-destructive/10 px-4 py-3 text-xs text-destructive sm:text-sm">
            {error}
          </div>
        ) : null}
        {projects === null ? (
          <p className="text-sm text-muted-foreground">{t("projects_ws.loading")}</p>
        ) : projects.length === 0 && !error ? (
          <div className="flex flex-col items-center rounded-3xl border border-dashed border-border px-6 py-16 dark:border-white/15 text-center">
            <div className="mb-4 flex h-12 w-12 items-center justify-center rounded-2xl border border-primary/20 bg-primary/10 text-primary">
              <FolderKanban className="h-5 w-5" aria-hidden />
            </div>
            <h2 className="text-base font-semibold">{t("projects_ws.empty_title")}</h2>
            <p className="mt-1.5 max-w-[46ch] text-sm text-muted-foreground">{t("projects_ws.empty_body")}</p>
            <button
              type="button"
              onClick={() => setCreating(true)}
              className={`${primaryBtn} mt-6`}
            >
              <Plus className="h-4 w-4" aria-hidden />
              {t("projects_ws.new")}
            </button>
          </div>
        ) : (
          <ProjectGroups projects={projects} query={query} onQueryChange={setQuery} />
        )}
      </div>
      {creating ? (
        <NewProjectDialog
          onClose={() => setCreating(false)}
          onCreated={(p) => {
            setCreating(false);
            router.push(`/projects/${encodeURIComponent(p.slug)}`);
          }}
        />
      ) : null}
    </div>
  );
}
