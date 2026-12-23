"use client";

/**
 * Overview sections shown on the project page below the chats and shared
 * chats: members, instructions, documents, memory, automations and project
 * settings (if the caller manages the project). Each section reuses the same
 * components as the right panel, so permissions are enforced everywhere by
 * the backend and the UI hides what the caller cannot use.
 */

import { Brain, Settings2, ScrollText } from "lucide-react";

import { ProjectMemoryNotesPanel } from "@/components/project-memory/ProjectMemoryNotesPanel";
import type { Project } from "@/lib/api/projects";
import { useCurrentUser } from "@/lib/auth/current-user";
import { useStoredToken, useStoredUserId } from "@/lib/auth/use-stored-auth";
import { useT } from "@/lib/i18n/use-t";
import { AutomationsSection } from "./AutomationsSection";
import { DocumentsSection } from "./DocumentsSection";
import { MembersSection } from "./MembersSection";
import { ProjectInstructions } from "./ProjectSidePanel";
import { ProjectSettingsPanel } from "./ProjectSettingsPanel";
import { sectionCls, SectionHeading } from "./project-ui";

export function ProjectPageSections({
  project,
  onProjectChanged,
  onMembersChanged,
  onLeft,
}: {
  project: Project;
  /** Replace the project after a save/refresh. */
  onProjectChanged: (project: Project) => void;
  /** After an invite / removal (refreshes header member count). */
  onMembersChanged: () => void;
  /** After the caller left / deleted the project (navigate away). */
  onLeft: () => void;
}) {
  const t = useT();
  const userId = useStoredUserId();
  const token = useStoredToken();
  const { hasFeature } = useCurrentUser();
  const canSchedule = hasFeature("schedules");

  return (
    <div className="space-y-6">
      <div className="flex items-center gap-2 px-1">
        <Settings2 className="h-4 w-4 text-muted-foreground" aria-hidden />
        <h2 className="text-sm font-semibold tracking-tight text-foreground">
          {t("collab.project_overview") || "Riepilogo progetto"}
        </h2>
      </div>

      <MembersSection
        project={project}
        variant="card"
        onMembersChanged={onMembersChanged}
        onLeft={onLeft}
      />

      <section className={sectionCls}>
        <SectionHeading
          icon={<ScrollText className="h-4 w-4" aria-hidden />}
          title={t("projects_ws.tab_instructions")}
        />
        <ProjectInstructions project={project} />
      </section>

      <DocumentsSection project={project} />

      <section className={sectionCls}>
        <SectionHeading
          icon={<Brain className="h-4 w-4" aria-hidden />}
          title={t("projects_ws.tab_memory")}
        />
        {userId ? (
          <ProjectMemoryNotesPanel
            userId={userId}
            token={token}
            projectSlug={project.slug}
            memoryScope="project"
            embedded
          />
        ) : null}
      </section>

      {canSchedule ? (
        <section className={sectionCls}>
          <AutomationsSection project={project} />
        </section>
      ) : null}

      {project.can_manage ? (
        <section className={sectionCls}>
          <ProjectSettingsPanel
            project={project}
            onChanged={onProjectChanged}
            onDeleted={onLeft}
          />
        </section>
      ) : null}
    </div>
  );
}
