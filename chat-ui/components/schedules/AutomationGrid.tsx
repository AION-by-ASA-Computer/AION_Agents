"use client";

/**
 * Grid of automation posters with everything their actions open: menu, editor, run history, delete confirmation, toast.
 *
 * Role: the automations page and the project panel show the same posters with the same actions, so they live here once;
 * the callers decide which automations to list and own the data (`useAutomations`).
 * Side effects: run, pause, resume and delete through `api`; "open chat" navigates to `/c/<id>`. Ported from AION Desktop.
 * Used by: `SchedulesPanel`, `AutomationsSection`.
 */
import { History, MessageSquare, Pause, Play, Plus, Trash2 } from 'lucide-react'
import { useRouter } from 'next/navigation'
import { useState } from 'react'

import { tileSpan } from '@/components/poster/grid-fill'
import { anchorOf, type MenuAnchor } from '@/components/poster/menu-anchor'
import { PosterMenu } from '@/components/poster/PosterMenu'
import '@/components/poster/styles'
import { DeleteDialog } from '@/components/poster/DeleteDialog'
import { Toast } from '@/components/poster/Toast'
import { useToast } from '@/components/poster/useToast'
import type { ScheduledJobRow } from '@/lib/api/aion'
import { useT } from '@/lib/i18n/use-t'
import { AutomationPoster } from './AutomationPoster'
import { RunHistoryDialog } from './RunHistoryDialog'
import { ScheduleJobDialog } from './ScheduleJobDialog'
import type { UseAutomations } from './useAutomations'

/**
 * @param jobs automations to show, in order
 * @param onCreate opens the creation dialog; when given, the dashed "new" tile closes the grid
 * @param featured the first poster is double width
 */
export function AutomationGrid({ jobs, api, onCreate, featured = false }: { jobs: ScheduledJobRow[]; api: UseAutomations; onCreate?: () => void; featured?: boolean }) {
  const t = useT()
  const router = useRouter()
  const { text: toast, say } = useToast()
  const [menu, setMenu] = useState<(MenuAnchor & { job: ScheduledJobRow }) | null>(null)
  const [editing, setEditing] = useState<ScheduledJobRow | null>(null)
  const [history, setHistory] = useState<ScheduledJobRow | null>(null)
  const [deleting, setDeleting] = useState<ScheduledJobRow | null>(null)
  /** Id of the automation an action is running on, to lock its buttons. */
  const [busy, setBusy] = useState<string | null>(null)

  /** Runs `action` on `job` and confirms with a message only when it worked (a failure shows in `api.error`). */
  const act = async (job: ScheduledJobRow, action: (job: ScheduledJobRow) => Promise<boolean>, done: string) => {
    setBusy(job.job_id)
    try {
      if (await action(job)) say(t(`schedules_ui.${done}`, { name: job.name }))
    } finally {
      setBusy(null)
    }
  }

  const confirmDelete = async () => {
    if (!deleting) return
    await act(deleting, api.remove, 'deleted')
    // Closed on failure too: the reason is in the banner of the page.
    setDeleting(null)
  }

  const items = (job: ScheduledJobRow) => [
    ...(job.enabled
      ? [{ icon: Pause, label: t('schedulesPage.pause'), onSelect: () => void act(job, api.toggle, 'paused') }]
      : [{ icon: Play, label: t('schedulesPage.run_now'), onSelect: () => void act(job, api.runNow, 'started') }]),
    { icon: History, label: t('schedulesPage.recent_runs'), onSelect: () => setHistory(job) },
    // The chat every run writes in, once the first run created it.
    ...(job.session_mode === 'fixed' && job.session_id
      ? [{ icon: MessageSquare, label: t('schedulesPage.open_run_chat'), onSelect: () => router.push(`/c/${job.session_id}`) }]
      : []),
    { icon: Trash2, label: t('schedulesPage.delete'), danger: true, onSelect: () => setDeleting(job) },
  ]

  return (
    <>
      <ul className="ag-gr po-gr">
        {jobs.map((job, i) => (
          <AutomationPoster
            key={job.job_id}
            job={job}
            index={i}
            wide={featured && i === 0}
            agentName={api.agentNames.get(job.profile_slug)}
            busy={busy === job.job_id}
            onRunNow={() => void act(job, api.runNow, 'started')}
            onResume={() => void act(job, api.toggle, 'resumed')}
            onEdit={() => setEditing(job)}
            // Pressing the button of the menu that is already open closes it.
            onMenu={(trigger) => setMenu(menu?.trigger === trigger ? null : { job, ...anchorOf(trigger) })}
          />
        ))}
        {onCreate ? (
          <li className="po-new" style={tileSpan(jobs.length)}>
            <button type="button" className="ag-nw" onClick={onCreate}>
              <Plus aria-hidden />
              <b>{t('schedulesPage.new')}</b>
              <p>{t('schedules_ui.new_tile')}</p>
            </button>
          </li>
        ) : null}
      </ul>

      {menu ? <PosterMenu anchor={menu} items={items(menu.job)} onClose={() => setMenu(null)} /> : null}
      <Toast text={toast} />
      {editing ? <ScheduleJobDialog job={editing} projectName={editing.project_name ?? undefined} onClose={() => setEditing(null)} onSaved={() => void api.reload()} /> : null}
      {history ? <RunHistoryDialog job={history} onClose={() => setHistory(null)} /> : null}
      {deleting ? (
        <DeleteDialog
          name={deleting.name}
          text={t('schedules_ui.delete_text')}
          confirmLabel={t('schedulesPage.delete')}
          busy={busy === deleting.job_id}
          error={null}
          onConfirm={() => void confirmDelete()}
          onClose={() => setDeleting(null)}
        />
      ) : null}
    </>
  )
}
