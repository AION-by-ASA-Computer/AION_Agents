"use client";

/**
 * The clock of an automation: hands on the time it runs at, large and cropped by the corner of its poster.
 *
 * Role: tells the schedules apart at a glance. A schedule with a time shows both hands; one that repeats within the hour
 * shows the slice of the hour between two runs; a hand-written cron with no single time shows the bare dial. The hands
 * glide when the schedule changes (editor) and the minute hand turns once on hover (poster.css). Decorative: the same
 * information is written in words beside it.
 * Used by: `ScheduleArt`. Ported from AION Desktop.
 */
import '@/components/poster/styles'
import { clockOf } from './schedules-logic'

/** Point of the dial at `minutes` (0–60 clockwise from the top) and distance `r` from the centre (50, 50). */
function at(minutes: number, r: number): string {
  const angle = (minutes / 60) * 2 * Math.PI
  return `${(50 + r * Math.sin(angle)).toFixed(2)} ${(50 - r * Math.cos(angle)).toFixed(2)}`
}

export function ClockFace({ cron }: { cron: string }) {
  const { hour, minute, every } = clockOf(cron)
  return (
    <svg viewBox="0 0 100 100" className="po-clock" aria-hidden>
      {every !== null && every < 60 ? <path className="slice" d={`M50 50 L${at(0, 46)} A46 46 0 0 1 ${at(every, 46)} Z`} /> : null}
      <circle className="rim" cx="50" cy="50" r="46" />
      {Array.from({ length: 12 }, (_, i) => (
        // The quarters are longer, as on a real dial.
        <path key={i} className="tick" d={`M${at(i * 5, i % 3 === 0 ? 37 : 40)} L${at(i * 5, 42)}`} />
      ))}
      {hour !== null ? <path className="hand h" d="M50 50 V27" style={{ rotate: `${((hour % 12) + (minute ?? 0) / 60) * 30}deg` }} /> : null}
      {minute !== null ? <path className="hand m" d="M50 50 V16" style={{ rotate: `${minute * 6}deg` }} /> : null}
    </svg>
  )
}
