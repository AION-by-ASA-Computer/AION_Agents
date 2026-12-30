/**
 * Tests of the pure helpers behind the automations screens: list splitting, search, clock and calendar, texts.
 * Run with `npm test` (Node's built-in runner).
 */
import assert from "node:assert/strict";
import { test } from "node:test";

import type { ScheduledJobRow } from "@/lib/api/aion";
import { clockOf, dayOf, describeCronHuman, formatNextRun, pauseReasonKey, runStatusKey, splitAutomations } from "./schedules-logic.ts";

function make(over: Partial<ScheduledJobRow>): ScheduledJobRow {
  return { job_id: "x", name: "a", cron_expression: "0 9 * * *", timezone: "UTC", profile_slug: "default", prompt: "p", session_mode: "new", enabled: true, ...over };
}

// The calendar shows only for one weekday or one day of the month; daily, Monday to Friday, hourly and lists have none.
test("finds the single day of a schedule", () => {
  assert.deepEqual(dayOf("0 17 * * 5"), { weekday: 5 });
  assert.deepEqual(dayOf("0 17 * * 7"), { weekday: 0 });
  assert.deepEqual(dayOf("0 9 15 * *"), { monthDay: 15 });
  for (const cron of ["0 9 * * *", "0 9 * * 1-5", "5 * * * *", "*/15 * * * *", "0 9 1,15 * *", "0 9 * * 1,3", "x"]) assert.equal(dayOf(cron), null);
});

// The clock shows the time, the interval of a repeating schedule, or nothing for a cron with several times.
test("reads the clock of a schedule", () => {
  assert.deepEqual(clockOf("30 17 * * 5"), { hour: 17, minute: 30, every: null });
  assert.deepEqual(clockOf("*/15 * * * *"), { hour: null, minute: 15, every: 15 });
  assert.deepEqual(clockOf("0 9,18 * * *"), { hour: null, minute: null, every: null });
});

// Active sorted by next run, paused by name; the search also hits the display name of the agent.
test("splits, sorts and searches", () => {
  const list = [
    make({ name: "late", next_run_at: "2026-02-02T00:00:00Z" }),
    make({ name: "soon", next_run_at: "2026-02-01T00:00:00Z", profile_slug: "usr_1" }),
    make({ name: "zeta", enabled: false }),
    make({ name: "alpha", enabled: false }),
  ];
  const all = splitAutomations(list, "");
  assert.deepEqual(all.active.map((a) => a.name), ["soon", "late"]);
  assert.deepEqual(all.paused.map((a) => a.name), ["alpha", "zeta"]);
  const found = splitAutomations(list, "mario", new Map([["usr_1", "Mario"]]));
  assert.deepEqual([...found.active, ...found.paused].map((a) => a.name), ["soon"]);
});

// Codes this version does not know still get a sentence.
test("maps unknown codes to a fallback", () => {
  assert.equal(pauseReasonKey("weird"), "schedulesPage.pause_reason.other");
  assert.equal(runStatusKey("weird"), "schedules_ui.run_status.error");
});

// A cron the builder cannot express is shown as it is; an hourly one passes its minute, or the text shows the placeholder.
test("describes a cron", () => {
  assert.equal(describeCronHuman("0 9 1,15 * *", (k) => k), "0 9 1,15 * *");
  assert.equal(describeCronHuman("20 * * * *", (k, v) => `${k} ${v?.minute}`), "schedulesPage.cron.summary.hourly 20");
});

// The next run reads as a day near now, in the zone of the automation; a timestamp without offset is UTC.
test("says when the next run is", () => {
  const now = new Date("2026-02-01T21:30:00Z"); // Sunday evening in UTC, already 22:30 in Rome
  assert.equal(formatNextRun("2026-02-01T22:15:00Z", "Europe/Rome", "en", now), "today, 23:15");
  assert.equal(formatNextRun("2026-02-01T23:15:00", "Europe/Rome", "en", now), "tomorrow, 00:15");
  assert.equal(formatNextRun("2026-02-06T16:00:00+00:00", "Europe/Rome", "it", now), "venerdì, 17:00");
  assert.equal(formatNextRun("garbage", "UTC", "en"), "garbage");
  assert.notEqual(formatNextRun("2026-02-01T10:00:00Z", "Not/AZone", "en"), "");
});
