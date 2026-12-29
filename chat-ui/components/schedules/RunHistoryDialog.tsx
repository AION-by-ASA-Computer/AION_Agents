"use client";

/**
 * Latest runs of one automation: outcome, when, the start of the answer and a link to its chat.
 *
 * The backend announces nothing, so the list is read again every few seconds while a run is in progress.
 * Look ported from AION Desktop. Used by `AutomationGrid`.
 */
import { AlertTriangle, CircleCheck, CircleX, Loader2, SkipForward, type LucideIcon } from 'lucide-react'
import { useRouter } from 'next/navigation'
import { useEffect, useState } from 'react'

import { PosterDialog } from '@/components/poster/PosterDialog'
import { listCronJobRuns, type ScheduledJobRow, type ScheduledRunRow } from '@/lib/api/aion'
import { useStoredToken, useStoredUserId } from '@/lib/auth/use-stored-auth'
import { getLocale } from '@/lib/i18n/i18n-store'
import { useT } from '@/lib/i18n/use-t'
import { colorOf } from '@/components/poster/look'
import { ScheduleArt } from './ScheduleArt'
import { describeCronHuman, POLL_MS, runStatusKey, utcDate } from './schedules-logic'

/** Runs listed. */
const SHOWN = 20

/** Icon and colour class (poster.css) of each outcome. */
const MARK: Record<string, { icon: LucideIcon; tone: string }> = {
  running: { icon: Loader2, tone: 'animate-spin' },
  success: { icon: CircleCheck, tone: 'ok' },
  error: { icon: CircleX, tone: 'bad' },
  skipped: { icon: SkipForward, tone: '' },
}

export function RunHistoryDialog({ job, onClose }: { job: ScheduledJobRow; onClose: () => void }) {
  const t = useT()
  const router = useRouter()
  const userId = useStoredUserId()
  const token = useStoredToken()
  /** Null until the first load finished. */
  const [runs, setRuns] = useState<ScheduledRunRow[] | null>(null)
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    let alive = true
    let timer: ReturnType<typeof setTimeout> | undefined
    const load = () =>
      listCronJobRuns(userId, job.job_id, token)
        .then((list) => {
          if (!alive) return
          setRuns(list.slice(0, SHOWN))
          setFailed(false)
          if (list.some((r) => r.status === 'running')) timer = setTimeout(() => void load(), POLL_MS)
        })
        .catch(() => alive && setFailed(true))
    void load()
    return () => {
      alive = false
      clearTimeout(timer)
    }
  }, [userId, token, job.job_id])

  /** What the outcome alone does not say: the error, (also why it was skipped) or how the answer starts. */
  const detail = (run: ScheduledRunRow): string | null => {
    if (run.error_message) return run.error_message
    return run.assistant_preview || null
  }

  return (
    <PosterDialog
      label={t('schedulesPage.recent_runs')}
      color={colorOf(job.color, job.name)}
      off={!job.enabled}
      onClose={onClose}
      poster={
        <>
          <ScheduleArt cron={job.cron_expression} />
          <h2>{job.name}</h2>
          <p>{describeCronHuman(job.cron_expression, t)}</p>
        </>
      }
    >
      {failed ? (
        <p role="alert" className="ag-err">
          <AlertTriangle aria-hidden />
          {t('schedules_ui.runs_error')}
        </p>
      ) : runs === null ? (
        <p className="ag-none">{t('schedulesPage.runs_loading')}</p>
      ) : runs.length === 0 ? (
        <p className="ag-none">{t('schedulesPage.runs_empty')}</p>
      ) : (
        <ul className="po-runs">
          {runs.map((run) => {
            const { icon: Icon, tone } = (MARK[run.status] ?? MARK.error)
            const text = detail(run)
            return (
              <li key={run.run_id}>
                <Icon className={tone} aria-hidden />
                <div>
                  <b>{t(runStatusKey(run.status))}</b>
                  <br />
                  <small>
                    {run.started_at ? utcDate(run.started_at).toLocaleString(getLocale(), { dateStyle: 'medium', timeStyle: 'short' }) : null}
                  </small>
                  {text ? <p>{text}</p> : null}
                </div>
                {run.conversation_id ? (
                  <button type="button" className="ag-btn" onClick={() => router.push(`/c/${run.conversation_id}`)}>
                    {t('schedulesPage.open_run_chat')}
                  </button>
                ) : null}
              </li>
            )
          })}
        </ul>
      )}
    </PosterDialog>
  )
}
