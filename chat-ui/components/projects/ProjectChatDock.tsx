"use client";

/**
 * Project dock shown in a project chat when the header gear is clicked
 * («Impostazioni progetto»): the right sidebar opens with two adjacent tabs,
 * Settings (owner/admins) and Members (same permissions as the project page).
 */

import { useState } from "react";
import { Settings2, Users } from "lucide-react";

import type { Project } from "@/lib/api/projects";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";
import { MembersSection } from "./MembersSection";
import { ProjectSettingsPanel } from "./ProjectSettingsPanel";

type Tab = "settings" | "members";

export function ProjectChatDock({
  project,
  onProjectChanged,
  onLeft,
}: {
  project: Project;
  /** Called after a setting save or a member change (refreshes the panel). */
  onProjectChanged: (project?: Project) => void;
  /** After the caller leaves or deletes the project (navigate away). */
  onLeft: () => void;
}) {
  const t = useT();
  const [tab, setTab] = useState<Tab>(project.can_manage ? "settings" : "members");
  const tabs: { id: Tab; label: string; icon: typeof Settings2 }[] = [];
  if (project.can_manage) {
    tabs.push({ id: "settings", label: t("projects_ws.settings"), icon: Settings2 });
  }
  tabs.push({ id: "members", label: t("projects_ws.tab_members"), icon: Users });
  const active: Tab = tabs.some((x) => x.id === tab) ? tab : tabs[0].id;

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div
        role="tablist"
        aria-label={project.name}
        className="flex h-11 shrink-0 items-center gap-1 border-b border-border/60 bg-muted/25 px-3"
      >
        {tabs.map(({ id, label, icon: Icon }) => {
          const isActive = active === id;
          return (
            <button
              key={id}
              type="button"
              role="tab"
              aria-selected={isActive}
              onClick={() => setTab(id)}
              className={cn(
                "focus-ring inline-flex flex-1 items-center justify-center gap-1.5 rounded-xl px-3 py-1.5 text-xs font-semibold transition",
                isActive
                  ? "bg-background text-foreground shadow-2xs ring-1 ring-border/70"
                  : "text-muted-foreground hover:bg-background/50 hover:text-foreground",
              )}
            >
              <Icon className="h-3.5 w-3.5 shrink-0" aria-hidden />
              <span className="truncate">{label}</span>
            </button>
          );
        })}
      </div>
      <div role="tabpanel" className="min-h-0 flex-1 overflow-y-auto overscroll-contain">
        {active === "settings" ? (
          <ProjectSettingsPanel
            project={project}
            onChanged={(updated) => onProjectChanged(updated)}
            onDeleted={onLeft}
          />
        ) : (
          <MembersSection
            project={project}
            variant="panel"
            onMembersChanged={() => onProjectChanged()}
            onLeft={onLeft}
          />
        )}
      </div>
    </div>
  );
}
