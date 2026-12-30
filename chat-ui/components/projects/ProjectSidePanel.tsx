"use client";

/**
 * Right side panel of the project page (`ProjectWorkspace`, route
 * `/projects/<slug>`), rendered in the shell dock like the chat's right panel
 * and styled with the same tab bar.
 *
 * Five tabs, in this order:
 * - "File": `DocumentsSection` (panel variant): large drop zone for the owner,
 *   admins and maintainers (`can_manage_files`), then the project files with
 *   folders, processing state, preview, retry/move/rename/delete.
 * - "Istruzioni": `ProjectInstructions`: rendered SOUL.md; the owner opens
 *   `SoulEditorDialog` to edit it; maintainers and members only read.
 * - "Memoria": the shared project notes (`ProjectMemoryNotesPanel`, project
 *   scope): members correct, the owner adds / deletes (D9, enforced by the
 *   backend through `can_edit`).
 * - "Membri": `MembersSection` (panel variant): invite / remove for the
 *   owner, leave for members.
 * - "Automazioni": `AutomationsSection`: the caller's own scheduled jobs of
 *   the project (phase 5). Only with the `schedules` chat feature; without
 *   it the tab is hidden (and a stored "automations" tab falls back to docs).
 *
 * Permissions are the ones of the original sections; every write is
 * re-checked by the backend.
 */

import { useEffect, useState } from "react";
import { Brain, CalendarClock, FileText, Pencil, ScrollText, Settings2, Users, X } from "lucide-react";

import { ProjectMemoryNotesPanel } from "@/components/project-memory/ProjectMemoryNotesPanel";
import { getSoul, type Project } from "@/lib/api/projects";
import { useCurrentUser } from "@/lib/auth/current-user";
import { useStoredToken, useStoredUserId } from "@/lib/auth/use-stored-auth";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";
import { AutomationsSection } from "./AutomationsSection";
import { DocumentsSection } from "./DocumentsSection";
import { MembersSection } from "./MembersSection";
import { secondaryBtn } from "./project-ui";
import { ProjectSettingsPanel } from "./ProjectSettingsPanel";
import { SoulEditorDialog } from "./SoulEditorDialog";
import { SoulMarkdown } from "./SoulMarkdown";

/** Tabs of the panel, in display order. Members and settings stay adjacent. */
export type ProjectPanelTab =
  | "docs"
  | "instructions"
  | "memory"
  | "members"
  | "settings"
  | "automations";

const TABS: { id: ProjectPanelTab; icon: typeof FileText; labelKey: string }[] = [
  { id: "docs", icon: FileText, labelKey: "projects_ws.tab_docs" },
  { id: "instructions", icon: ScrollText, labelKey: "projects_ws.tab_instructions" },
  { id: "memory", icon: Brain, labelKey: "projects_ws.tab_memory" },
  { id: "members", icon: Users, labelKey: "projects_ws.tab_members" },
  { id: "settings", icon: Settings2, labelKey: "projects_ws.settings" },
  { id: "automations", icon: CalendarClock, labelKey: "projects_ws.tab_automations" },
];

/**
 * "Istruzioni" tab: SOUL.md of the project rendered as Markdown. The owner
 * (`project.can_manage`) gets "Modifica" (full editor dialog); members read.
 */
export function ProjectInstructions({ project }: { project: Project }) {
  const t = useT();
  const userId = useStoredUserId();
  const token = useStoredToken();
  const [soul, setSoul] = useState<{ content: string; max_chars: number } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [editing, setEditing] = useState(false);

  useEffect(() => {
    if (!userId) return;
    let alive = true;
    getSoul(userId, project.slug, token)
      .then((s) => alive && setSoul(s))
      .catch((err) => alive && setError(err instanceof Error ? err.message : String(err)));
    return () => {
      alive = false;
    };
  }, [userId, token, project.slug]);

  const content = soul?.content.trim() ?? "";

  return (
    <div className="space-y-4 p-4">
      {project.can_manage && soul ? (
        <div className="flex justify-end">
          <button type="button" className={secondaryBtn} onClick={() => setEditing(true)}>
            <Pencil className="h-3.5 w-3.5" aria-hidden />
            {t("projects_ws.instructions_edit")}
          </button>
        </div>
      ) : null}

      {error ? (
        <p className="text-xs text-destructive">{error}</p>
      ) : soul === null ? (
        <p className="text-xs text-muted-foreground">{t("projects_ws.loading")}</p>
      ) : content ? (
        <SoulMarkdown content={content} className="text-sm" />
      ) : (
        <p className="text-xs text-muted-foreground">
          {project.can_manage
            ? t("projects_ws.instructions_empty_owner")
            : t("projects_ws.instructions_empty")}
        </p>
      )}

      {editing && soul ? (
        <SoulEditorDialog
          slug={project.slug}
          initial={soul.content}
          maxChars={soul.max_chars}
          canEdit={project.can_manage}
          onClose={() => setEditing(false)}
          onSaved={(saved) => setSoul({ ...soul, content: saved })}
        />
      ) : null}
    </div>
  );
}

/**
 * The tabbed panel. The active tab is kept by the parent so it survives the
 * dock re-renders triggered by `setDock` on every project reload.
 */
export function ProjectSidePanel({
  project,
  tab,
  onTabChange,
  onClose,
  onMembersChanged,
  onProjectChanged,
  onLeft,
}: {
  project: Project;
  tab: ProjectPanelTab;
  onTabChange: (tab: ProjectPanelTab) => void;
  /** Close button of the tab bar (hides the dock). */
  onClose: () => void;
  /** After an invite / removal: refreshes the header member count. */
  onMembersChanged: () => void;
  /** After a settings save: replace the project shown by the page. */
  onProjectChanged: (project: Project) => void;
  /** After the caller left the project: back to the project list. */
  onLeft: () => void;
}) {
  const t = useT();
  const userId = useStoredUserId();
  const token = useStoredToken();
  const { hasFeature } = useCurrentUser();
  // Automations need the `schedules` chat feature (same gate as the sidebar page).
  const canSchedule = hasFeature("schedules");
  const visibleTabs = TABS.filter(
    (x) =>
      (x.id !== "automations" || canSchedule) &&
      (x.id !== "settings" || project.can_manage),
  );
  const tabs = visibleTabs;
  const activeTab: ProjectPanelTab = tabs.some((x) => x.id === tab)
    ? tab
    : (tabs[0]?.id ?? "docs");

  return (
    <div className="flex h-full min-h-0 flex-col">
      {/* Tab bar: same look as the chat's right panel (ChatWorkspace dock). */}
      <div
        role="tablist"
        aria-label={t("projects_ws.panel_label")}
        className="no-scrollbar flex h-12 shrink-0 items-center gap-1.5 overflow-x-auto border-b border-black/[0.06] bg-card/60 px-2.5 backdrop-blur-xl dark:border-white/[0.08] dark:bg-card/40"
      >
        {tabs.map(({ id, icon: Icon, labelKey }) => {
          const active = activeTab === id;
          return (
            <button
              key={id}
              type="button"
              role="tab"
              aria-selected={active}
              title={t(labelKey)}
              onClick={() => onTabChange(id)}
              className={cn(
                "focus-ring relative flex shrink-0 items-center justify-center gap-1.5 whitespace-nowrap rounded-xl px-2.5 py-1.5 text-xs font-semibold transition-all duration-200",
                active
                  ? "bg-black/[0.08] font-semibold text-foreground shadow-2xs ring-1 ring-black/10 dark:bg-white/[0.12] dark:ring-white/15"
                  : "text-muted-foreground hover:bg-muted/50 hover:text-foreground",
              )}
            >
              <Icon size={14} className="shrink-0" aria-hidden />
              <span>{t(labelKey)}</span>
            </button>
          );
        })}
        <button
          type="button"
          onClick={onClose}
          title={t("header.toggle_dock.hide")}
          aria-label={t("header.toggle_dock.hide")}
          className="focus-ring flex h-8 w-8 shrink-0 items-center justify-center rounded-xl text-muted-foreground transition hover:bg-muted/50 hover:text-foreground"
        >
          <X size={15} aria-hidden />
        </button>
      </div>

      <div role="tabpanel" className="min-h-0 flex-1 overflow-y-auto overscroll-contain">
        {activeTab === "docs" ? (
          <DocumentsSection project={project} variant="panel" />
        ) : activeTab === "instructions" ? (
          <ProjectInstructions project={project} />
        ) : activeTab === "automations" ? (
          <AutomationsSection project={project} />
        ) : activeTab === "memory" ? (
          userId ? (
            <ProjectMemoryNotesPanel
              userId={userId}
              token={token}
              projectSlug={project.slug}
              memoryScope="project"
              embedded
            />
          ) : null
        ) : activeTab === "settings" ? (
          <ProjectSettingsPanel
            project={project}
            onChanged={onProjectChanged}
            onDeleted={onLeft}
          />
        ) : (
          <MembersSection
            project={project}
            variant="panel"
            onMembersChanged={onMembersChanged}
            onLeft={onLeft}
          />
        )}
      </div>
    </div>
  );
}
