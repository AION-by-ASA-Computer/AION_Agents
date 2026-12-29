"use client";

/**
 * Background drawing of an automation: the clock of its time and, when it runs on one given day, a calendar page.
 *
 * Role: says at a glance when it runs. The page shows the weekday ("ven") or the day of the month ("15"); a schedule with no
 * single day (`dayOf`) has only the clock. The page turns on hover, and when the day changes in the editor (poster.css).
 * Decorative: the same information is written in words beside it.
 * Used by: `AutomationPoster`, `ScheduleJobDialog`, `RunHistoryDialog`, `SchedulesEmptyState`. Ported from AION Desktop.
 */
import { getLocale } from '@/lib/i18n/i18n-store'
import { ClockFace } from './ClockFace'
import { dayOf } from './schedules-logic'

/** What the calendar page says for `cron`, or null without a single day. */
function pageText(cron: string): string | null {
  const day = dayOf(cron)
  if (!day) return null
  if ('monthDay' in day) return String(day.monthDay)
  // 7 January 2024 was a Sunday, day 0 of cron. Some locales end the short name with a dot.
  const date = new Date(Date.UTC(2024, 0, 7 + day.weekday))
  return new Intl.DateTimeFormat(getLocale(), { weekday: 'short', timeZone: 'UTC' }).format(date).replace('.', '')
}

export function ScheduleArt({ cron }: { cron: string }) {
  const text = pageText(cron)
  return (
    <>
      <ClockFace cron={cron} />
      {text !== null ? (
        // The page below carries the same text: it is what remains when the top one turns.
        <span className={`po-cal${/^\d/.test(text) ? ' n' : ''}`} aria-hidden>
          <i>
            <b>{text}</b>
          </i>
          {/* The key replays the arrival when the day changes. */}
          <i key={text}>
            <b>{text}</b>
          </i>
        </span>
      ) : null}
    </>
  )
}
