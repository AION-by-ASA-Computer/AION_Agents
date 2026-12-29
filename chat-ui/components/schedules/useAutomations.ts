"use client";

/**
 * Data of the automations page and of the project tab: loads the caller's scheduled jobs of one scope
 * (`/v1/cron-jobs`), keeps them fresh and runs the actions of the posters (pause/resume, run now, delete).
 *
 * The backend announces nothing, so the list is read again every couple of seconds while a run is in progress, and for a
 * moment after "Esegui": the run is started in the background and appears in the list only a little later.
 * `forbidden` = the `schedules` chat feature is missing (also when it was revoked since `/auth/me`).
 */
import { useCallback, useEffect, useRef, useState } from "react";

import {
  CronApiError,
  deleteCronJob,
  fetchCronJobsStatus,
  fetchProfiles,
  listCronJobs,
  patchCronJobOrThrow,
  runCronJobNow,
  type ScheduledJobRow,
} from "@/lib/api/aion";
import { isFeatureNotAllowed } from "@/lib/api/feature-errors";
import { useStoredToken, useStoredUserId } from "@/lib/auth/use-stored-auth";
import { useT } from "@/lib/i18n/use-t";
import { POLL_MS } from "./schedules-logic";

/** How long a run just asked for may take to show up. */
const START_WINDOW_MS = 10_000;

/** Backend codes with their own sentence (`schedulesPage.pause_reason.*`). */
const KNOWN_ERRORS = new Set(["project_access_lost", "schedules_not_allowed"]);

export type UseAutomations = {
  /** Null until the first load finishes. */
  jobs: ScheduledJobRow[] | null;
  /** Agent display names by slug: the job stores only the slug. */
  agentNames: ReadonlyMap<string, string>;
  /** Automations are switched off on the server. */
  disabled: boolean;
  forbidden: boolean;
  /** Last failure ready to show; null when there is none. */
  error: string | null;
  reload: () => Promise<void>;
  /** The actions resolve to whether they worked; a failure is explained by `error`. */
  toggle: (job: ScheduledJobRow) => Promise<boolean>;
  runNow: (job: ScheduledJobRow) => Promise<boolean>;
  remove: (job: ScheduledJobRow) => Promise<boolean>;
};

/**
 * @param projectSlug the jobs of that project; omitted = the personal ones (the two lists never mix)
 * @param enabled false = the caller already knows the feature is not allowed: nothing is loaded
 */
export function useAutomations(projectSlug?: string, enabled = true): UseAutomations {
  const t = useT();
  const userId = useStoredUserId();
  const token = useStoredToken();
  const [jobs, setJobs] = useState<ScheduledJobRow[] | null>(null);
  const [agentNames, setAgentNames] = useState<ReadonlyMap<string, string>>(new Map());
  const [disabled, setDisabled] = useState(false);
  const [forbidden, setForbidden] = useState(false);
  const [error, setError] = useState<string | null>(null);
  /** Until when to keep reading after "Esegui", even with no run in the list yet. */
  const expectUntil = useRef(0);

  const describe = useCallback(
    (err: unknown): string => {
      if (err instanceof CronApiError && err.code && KNOWN_ERRORS.has(err.code)) return t(`schedulesPage.pause_reason.${err.code}`);
      if (isFeatureNotAllowed(err)) return t("features.not_allowed");
      return err instanceof Error && err.message ? err.message : t("schedulesPage.load_error");
    },
    [t],
  );

  const reload = useCallback(async () => {
    if (!userId || !enabled) return;
    try {
      const status = await fetchCronJobsStatus();
      setDisabled(!status.cron_enabled);
      setJobs(status.cron_enabled ? await listCronJobs(userId, token, projectSlug) : []);
      setForbidden(false);
      setError(null);
    } catch (err) {
      setJobs((prev) => prev ?? []);
      if (isFeatureNotAllowed(err)) setForbidden(true);
      else setError(describe(err));
    }
  }, [userId, token, projectSlug, enabled, describe]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- fetch on mount / scope change
    void reload();
  }, [reload]);

  // Names of the agents: a detail of the posters, so a failure only leaves the slug.
  useEffect(() => {
    if (!userId || !enabled) return;
    let alive = true;
    fetchProfiles(userId, token)
      .then((all) => alive && setAgentNames(new Map(all.map((p) => [p.slug || p.name, p.name]))))
      .catch((err: unknown) => console.error("Failed to load the agent names", err));
    return () => {
      alive = false;
    };
  }, [userId, token, enabled]);

  // Every new list schedules the next read, as long as something is running or about to.
  useEffect(() => {
    if (!jobs) return;
    if (!jobs.some((j) => j.last_run?.status === "running") && Date.now() > expectUntil.current) return;
    const timer = setTimeout(() => void reload(), POLL_MS);
    return () => clearTimeout(timer);
  }, [jobs, reload]);

  /** Runs an action and reloads the list. The reload clears `error`, so a failure is reported after it. */
  const act = useCallback(
    async (action: () => Promise<unknown>): Promise<boolean> => {
      setError(null);
      try {
        await action();
        await reload();
        return true;
      } catch (err) {
        await reload();
        setError(describe(err));
        return false;
      }
    },
    [describe, reload],
  );

  const toggle = useCallback(
    (job: ScheduledJobRow) => act(() => patchCronJobOrThrow(userId, job.job_id, { enabled: !job.enabled }, token)),
    [act, userId, token],
  );
  const runNow = useCallback(
    (job: ScheduledJobRow) =>
      act(async () => {
        await runCronJobNow(userId, job.job_id, token);
        expectUntil.current = Date.now() + START_WINDOW_MS;
      }),
    [act, userId, token],
  );
  const remove = useCallback((job: ScheduledJobRow) => act(() => deleteCronJob(userId, job.job_id, token)), [act, userId, token]);

  return { jobs, agentNames, disabled, forbidden, error, reload, toggle, runNow, remove };
}
