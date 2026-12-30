"use client";

/**
 * "Automazioni" tab of the project side panel (`ProjectSidePanel`): the posters of the caller's **own** scheduled jobs
 * of this project (`GET /v1/cron-jobs?project=<slug>`).
 *
 * Every job is private to its creator, like the chats of the project. Jobs created here run inside the project: each run
 * is a chat of the project (instructions, documents, project memory). Personal jobs stay on the page "Automazioni"; the
 * two lists never mix. Posters and actions are the ones of that page (`AutomationGrid`).
 * Shown only with the `schedules` chat feature (the panel hides the tab otherwise); a `403 feature_not_allowed`
 * received later swaps the list for a short explanation.
 */
import { AlertTriangle } from "lucide-react";
import { useState } from "react";

import "@/components/poster/styles";
import { AutomationGrid } from "@/components/schedules/AutomationGrid";
import { ScheduleJobDialog } from "@/components/schedules/ScheduleJobDialog";
import { splitAutomations } from "@/components/schedules/schedules-logic";
import { useAutomations } from "@/components/schedules/useAutomations";
import type { Project } from "@/lib/api/projects";
import { useT } from "@/lib/i18n/use-t";

export function AutomationsSection({ project }: { project: Project }) {
  const t = useT();
  const api = useAutomations(project.slug);
  const [creating, setCreating] = useState(false);
  // Same order as the page: next to run first, paused last.
  const { active, paused } = splitAutomations(api.jobs ?? [], "");

  if (api.forbidden) return <p className="p-4 text-[13px] text-muted-foreground">{t("projects_ws.automations_not_allowed")}</p>;

  return (
    <section className="po-box ag-scope flex flex-col gap-3 p-4">
      {api.error ? (
        <p role="alert" className="ag-err">
          <AlertTriangle aria-hidden />
          {api.error}
        </p>
      ) : null}
      {api.jobs === null ? (
        <p className="ag-none">{t("projects_ws.loading")}</p>
      ) : api.disabled ? (
        <p className="po-info">{t("schedulesPage.feature_disabled")}</p>
      ) : (
        <>
          {api.jobs.length === 0 ? <p className="text-[13px] leading-snug text-muted-foreground">{t("projects_ws.automations_empty")}</p> : null}
          <AutomationGrid jobs={[...active, ...paused]} api={api} onCreate={() => setCreating(true)} />
        </>
      )}
      <p className="text-[13px] leading-snug text-muted-foreground">{t("projects_ws.automations_private")}</p>

      {creating ? (
        <ScheduleJobDialog job={null} projectSlug={project.slug} projectName={project.name} onClose={() => setCreating(false)} onSaved={() => void api.reload()} />
      ) : null}
    </section>
  );
}
