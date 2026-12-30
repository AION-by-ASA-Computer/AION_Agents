"use client";

/**
 * First run of the automations page: the invitation to create one beside four ready examples.
 *
 * Role: same layout as the first run of the Agents page. An example opens the editor already filled, with the schedule its
 * description promises.
 * Used by: `SchedulesPanel`.
 */
import { Plus } from 'lucide-react'
import type { CSSProperties } from 'react'

import '@/components/poster/styles'
import { useT } from '@/lib/i18n/use-t'
import { colorFor, colorStyle } from '@/components/poster/look'
import { ScheduleArt } from './ScheduleArt'
import { describeCronHuman, type AutomationSeed } from './schedules-logic'

/** The examples: texts in `schedulesPage.templates.<id>`. */
const TEMPLATES: { id: string; cron: string }[] = [
  { id: 'briefing', cron: '0 8 * * *' },
  { id: 'inbox', cron: '30 9 * * 1' },
  { id: 'weekly', cron: '0 17 * * 5' },
  { id: 'research', cron: '0 11 * * 3' },
]

/** @param onCreate opens the editor, empty or filled from an example */
export function SchedulesEmptyState({ onCreate }: { onCreate: (seed?: AutomationSeed) => void }) {
  const t = useT()
  return (
    <div className="po-first">
      <button type="button" className="ag-nw" onClick={() => onCreate()}>
        <Plus aria-hidden />
        <b>{t('schedules_ui.first_title')}</b>
        <p>{t('schedules_ui.first_text')}</p>
      </button>
      <ul className="po-exs">
        {TEMPLATES.map(({ id, cron }, i) => (
          <li key={id} style={{ '--i': i + 1 } as CSSProperties}>
            <button
              type="button"
              className="ag-ps po-ex"
              style={colorStyle(colorFor(t(`schedulesPage.templates.${id}.name`)))}
              onClick={() => onCreate({ name: t(`schedulesPage.templates.${id}.name`), prompt: t(`schedulesPage.templates.${id}.prompt`), cron })}
            >
              <ScheduleArt cron={cron} />
              <b className="t">{t(`schedulesPage.templates.${id}.name`)}</b>
              <span className="d">{describeCronHuman(cron, t)}</span>
            </button>
          </li>
        ))}
      </ul>
    </div>
  )
}
