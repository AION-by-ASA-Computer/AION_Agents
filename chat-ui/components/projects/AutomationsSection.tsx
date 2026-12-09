"use client";

/**
 * "Automazioni" tab of the project side panel (`ProjectSidePanel`), projects
 * phase 5.
 *
 * Lists and manages the caller's **own** scheduled jobs of this project
 * (`GET /v1/cron-jobs?project=<slug>`): every job is private to its creator,
 * like the chats of the project. Jobs created here run inside the project:
 * each run is a chat of the project (instructions, documents, project
 * memory) and shows up among the caller's chats of the project. Personal
 * jobs stay on the sidebar page "Automazioni" (`SchedulesPanel`); the two
 * lists never mix.
 *
 * Shown only with the `schedules` chat feature (the panel hides the tab
 * otherwise); a `403 feature_not_allowed` received later (permissions changed
 * since `/auth/me`) swaps the list for a short explanation. A job paused by
 * the system (`pause_reason`) explains itself on its card; resuming it when
 * the access is still missing shows the backend's reason.
 */

import { useCallback, useEffect, useState } from "react";
import { CalendarClock, Plus } from "lucide-react";

import { DeleteScheduleDialog } from "@/components/schedules/DeleteScheduleDialog";
import { ScheduleJobCard } from "@/components/schedules/ScheduleJobCard";
import { ScheduleJobDialog, ScheduleJobRuns } from "@/components/schedules/ScheduleJobDialog";
import {
  CronApiError,
  deleteCronJob,
  fetchCronJobsStatus,
  listCronJobs,
  patchCronJobOrThrow,
  runCronJobNow,
  type ScheduledJobRow,
} from "@/lib/api/aion";
import { isFeatureNotAllowed } from "@/lib/api/feature-errors";
import type { Project } from "@/lib/api/projects";
import { useStoredToken, useStoredUserId } from "@/lib/auth/use-stored-auth";
import { useT } from "@/lib/i18n/use-t";
import { secondaryBtn, SectionHeading } from "./project-ui";

/** Error codes of `/v1/cron-jobs` with a translated message in `projects_ws`. */
const KNOWN_ERRORS = new Set(["project_access_lost", "schedules_not_allowed"]);

export function AutomationsSection({ project }: { project: Project }) {
  const t = useT();
  const userId = useStoredUserId();
  const token = useStoredToken();
  const [jobs, setJobs] = useState<ScheduledJobRow[] | null>(null);
  const [cronEnabled, setCronEnabled] = useState(true);
  const [forbidden, setForbidden] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [dialog, setDialog] = useState<{ mode: "create" | "edit"; job: ScheduledJobRow | null } | null>(
    null,
  );
  const [deleting, setDeleting] = useState<ScheduledJobRow | null>(null);
  const [busyDelete, setBusyDelete] = useState(false);
  const [expanded, setExpanded] = useState<string | null>(null);

  /** Translated message for a failed call (stable codes first). */
  const describe = useCallback(
    (err: unknown): string => {
      if (err instanceof CronApiError && err.code && KNOWN_ERRORS.has(err.code)) {
        return t(`schedulesPage.pause_reason.${err.code}`);
      }
      return err instanceof Error ? err.message : String(err);
    },
    [t],
  );

  const load = useCallback(async () => {
    if (!userId) return;
    try {
      const status = await fetchCronJobsStatus();
      // Reset after the first await: no synchronous setState inside the effect.
      setError(null);
      setCronEnabled(Boolean(status.cron_enabled));
      if (!status.cron_enabled) {
        setJobs([]);
        return;
      }
      setJobs(await listCronJobs(userId, token, project.slug));
    } catch (err) {
      if (isFeatureNotAllowed(err)) setForbidden(true);
      else setError(describe(err));
      setJobs([]);
    }
  }, [userId, token, project.slug, describe]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- fetch on mount / project change
    void load();
  }, [load]);

  async function toggle(job: ScheduledJobRow) {
    if (!userId) return;
    setError(null);
    try {
      await patchCronJobOrThrow(userId, job.job_id, { enabled: !job.enabled }, token);
    } catch (err) {
      setError(describe(err));
    }
    await load();
  }

  async function runNow(job: ScheduledJobRow) {
    if (!userId) return;
    await runCronJobNow(userId, job.job_id, token);
    await load();
  }

  async function confirmDelete() {
    if (!userId || !deleting) return;
    setBusyDelete(true);
    try {
      await deleteCronJob(userId, deleting.job_id, token);
      setDeleting(null);
      await load();
    } finally {
      setBusyDelete(false);
    }
  }

  const canCreate = cronEnabled && !forbidden;

  return (
    <section>
      <SectionHeading
        icon={<CalendarClock className="h-4 w-4" aria-hidden />}
        title={t("projects_ws.automations")}
        count={jobs && jobs.length ? jobs.length : undefined}
        action={
          canCreate ? (
            <button
              type="button"
              className={secondaryBtn}
              onClick={() => setDialog({ mode: "create", job: null })}
            >
              <Plus className="h-3.5 w-3.5" aria-hidden />
              {t("projects_ws.automations_new")}
            </button>
          ) : null
        }
      />

      <div className="space-y-3 px-4 pb-4">
        {forbidden ? (
          <p className="text-xs text-muted-foreground">{t("projects_ws.automations_not_allowed")}</p>
        ) : !cronEnabled ? (
          <p className="rounded-xl border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-900 dark:text-amber-200">
            {t("schedulesPage.feature_disabled")}
          </p>
        ) : jobs === null ? (
          <p className="text-xs text-muted-foreground">{t("projects_ws.loading")}</p>
        ) : jobs.length === 0 ? (
          <p className="text-xs text-muted-foreground">{t("projects_ws.automations_empty")}</p>
        ) : (
          jobs.map((job) => (
            <ScheduleJobCard
              key={job.job_id}
              job={job}
              onEdit={() => setDialog({ mode: "edit", job })}
              onToggle={() => void toggle(job)}
              onRunNow={() => void runNow(job)}
              onDelete={() => setDeleting(job)}
              runsSlot={
                userId ? (
                  <ScheduleJobRuns
                    jobId={job.job_id}
                    userId={userId}
                    token={token}
                    expanded={expanded === job.job_id}
                    onToggleExpand={() =>
                      setExpanded((curr) => (curr === job.job_id ? null : job.job_id))
                    }
                  />
                ) : null
              }
            />
          ))
        )}

        {error ? <p className="text-xs text-destructive">{error}</p> : null}

        {!forbidden ? (
          <p className="text-[11px] text-muted-foreground">{t("projects_ws.automations_private")}</p>
        ) : null}
      </div>

      {dialog && userId ? (
        <ScheduleJobDialog
          mode={dialog.mode}
          job={dialog.job}
          userId={userId}
          token={token}
          projectSlug={project.slug}
          projectName={project.name}
          onClose={() => {
            setDialog(null);
            void load();
          }}
        />
      ) : null}

      {deleting ? (
        <DeleteScheduleDialog
          job={deleting}
          onClose={() => setDeleting(null)}
          onConfirm={confirmDelete}
          deleting={busyDelete}
        />
      ) : null}
    </section>
  );
}
