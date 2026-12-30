"use client";

/**
 * Poster of one automation: its clock and calendar, name, when it runs, the next run and the actions.
 *
 * Role: the element of the automations grid, in the family of the agent posters. A click anywhere that is not another
 * button edits it (`.hit` in agents.css). The main button runs it now, or resumes it when paused; the rest is in the
 * "…" menu of the page. The label at the top appears only when there is something to know: paused, running, or a last run
 * that needs attention.
 * Ported from AION Desktop; the data is the row of `/v1/cron-jobs`, whose `last_run` is enough for the label.
 * Used by: `SchedulesPanel` and `AutomationsSection` (project panel), through `AutomationGrid`.
 */
import { AlertTriangle, Bot, CalendarClock, Ellipsis, Loader2, Pause, Play } from 'lucide-react'
import type { CSSProperties } from 'react'

import type { ScheduledJobRow } from '@/lib/api/aion'
import { getLocale } from '@/lib/i18n/i18n-store'
import { useT } from '@/lib/i18n/use-t'
import { colorOf, colorStyle } from '@/components/poster/look'
import { ScheduleArt } from './ScheduleArt'
import { describeCronHuman, formatNextRun, pauseReasonKey, runStatusKey } from './schedules-logic'

/** The label at the top of the poster; null when all is well. */
function StateLabel({ job }: { job: ScheduledJobRow }) {
  const t = useT()
  const status = job.last_run?.status
  if (status === 'running') {
    return (
      <span className="po-st">
        <Loader2 className="animate-spin" aria-hidden />
        {t(runStatusKey('running'))}
      </span>
    )
  }
  if (!job.enabled) {
    return (
      <span className="po-st">
        <Pause aria-hidden />
        {t('schedulesPage.section_paused')}
      </span>
    )
  }
  if (status === 'error') {
    return (
      <span className="po-st">
        <AlertTriangle aria-hidden />
        {t('schedules_ui.last_error')}
      </span>
    )
  }
  return null
}

/**
 * @param wide double width (the next automation to run)
 * @param index place in the grid, for the staggered entrance
 * @param agentName falls back to the slug (a deleted agent, or names not loaded yet)
 */
export function AutomationPoster({
  job,
  agentName,
  wide = false,
  index = 0,
  busy = false,
  onRunNow,
  onResume,
  onEdit,
  onMenu,
}: {
  job: ScheduledJobRow
  agentName?: string
  wide?: boolean
  index?: number
  busy?: boolean
  onRunNow: () => void
  onResume: () => void
  onEdit: () => void
  onMenu: (trigger: HTMLElement) => void
}) {
  const t = useT()
  const running = job.last_run?.status === 'running'
  return (
    <li
      className={`ag-ps${wide ? ' w' : ''}${job.enabled ? '' : ' po-off'}`}
      style={{ ...colorStyle(colorOf(job.color, job.name)), '--i': index } as CSSProperties}
    >
      <ScheduleArt cron={job.cron_expression} />
      <StateLabel job={job} />
      <h2>{job.name}</h2>
      {/* The backend paused it: the reason matters more than the schedule. */}
      <p>{!job.enabled && job.pause_reason ? t(pauseReasonKey(job.pause_reason)) : describeCronHuman(job.cron_expression, t)}</p>
      <div className="po-meta">
        {job.enabled && job.next_run_at ? (
          <span title={t('schedulesPage.next')}>
            <CalendarClock aria-label={t('schedulesPage.next')} />
            <span>{formatNextRun(job.next_run_at, job.timezone, getLocale())}</span>
          </span>
        ) : null}
        <span title={t('schedulesPage.field_profile')}>
          <Bot aria-label={t('schedulesPage.field_profile')} />
          <span>{agentName || job.profile_slug}</span>
        </span>
      </div>
      <div className="ac">
        <button type="button" className="ag-btn go" onClick={job.enabled ? onRunNow : onResume} disabled={busy || running}>
          <Play aria-hidden />
          {job.enabled ? t('schedules_ui.run') : t('schedulesPage.resume')}
        </button>
        <button type="button" className="ag-btn hit" onClick={onEdit} disabled={busy}>
          {t('schedulesPage.edit')}
        </button>
        <button
          type="button"
          className="ag-btn sq"
          aria-haspopup="menu"
          aria-label={t('cards.moreFor', { name: job.name })}
          title={t('cards.more')}
          disabled={busy}
          onClick={(e) => onMenu(e.currentTarget)}
        >
          <Ellipsis aria-hidden />
        </button>
      </div>
    </li>
  )
}
