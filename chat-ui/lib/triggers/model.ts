/**
 * Rules of the trigger form and of its list, without React: which kinds can be
 * chosen, the values a new trigger starts with, what is still missing before it
 * can be saved and how hours and outcomes are read.
 */

import type { Availability, CatalogueItem, Reasoning, State, Trigger, TriggerEvent, TriggerInput, TriggerKind, TriggerParams, TriggerRun } from "./api.ts";

export const INSTRUCTIONS_MAX = 4000;
export const DESCRIPTION_MAX = 300;
export const POSES = ["fallen", "lying", "hands_raised"] as const;
export const GESTURES = ["open_palm", "closed_fist", "thumb_up", "thumb_down", "victory", "pointing_up"] as const;
export const EVERY_DAY = [1, 2, 3, 4, 5, 6, 7];
/** Same as `MAX_EVENTS` of the backend. */
export const EVENTS_MAX = 6;
export const REASONING: Reasoning[] = ["off", "low", "medium", "high"];
/** Intervals offered with one click, in seconds; any other can be typed. */
export const INTERVALS = [10, 30, 60, 300, 900, 3600];
export const INTERVAL_MIN = 5;
export const INTERVAL_MAX = 86_400;
export const RUNS_MAX = 120;

/** Kinds that must not be taken for a certified alarm; the form says so. */
export const notAnAlarm = (kind: TriggerKind): boolean => kind === "pose" || kind === "sound_detected" || kind === "described";

/** Kinds whose event comes from a picture, where an optional check by the vision model makes sense. */
const PICTURE: TriggerKind[] = ["motion_started", "motion_ended", "person_entered", "person_left", "person_stays", "object_detected", "pose", "gesture"];
export const canCheck = (events: TriggerEvent[]): boolean => events.length > 0 && events.every((e) => PICTURE.includes(e.kind));

/** Something is still going on after these, so looking again makes sense. */
export const canKeepLooking = (events: TriggerEvent[]): boolean =>
  events.some(({ kind, params }) => ["motion_started", "person_entered"].includes(kind === "described" ? (params.after ?? "") : kind));

/** Saving grants the event: only on the person's own device, after a sentence saying so. */
export const grantsOnSave = (state: State | undefined): boolean => state?.action === "grant_on_create";

/** Whether a card of the catalogue can be chosen. */
export const choosable = (state: State): boolean => state.availability === "ready" || grantsOnSave(state);

/** Ready ones first, then what can be fixed, what is not supported last; catalogue order within. */
export function sortCatalogue(items: CatalogueItem[]): CatalogueItem[] {
  const rank = (a: Availability) => (a === "ready" ? 0 : a === "needs_approval" ? 1 : a === "not_supported" ? 3 : 2);
  return [...items].sort((a, b) => rank(a.availability) - rank(b.availability));
}

export function defaultParams(kind: TriggerKind): TriggerParams {
  if (kind === "person_stays") return { minutes: 5 };
  if (kind === "device_offline") return { minutes: 10 };
  // Looking after movement works on every camera; after a person needs detection (AION Node).
  if (kind === "described") return { text: "", after: "motion_started" };
  if (kind === "object_detected" || kind === "gesture" || kind === "sound_detected") return { labels: [] };
  if (kind === "pose") return { states: ["fallen"] };
  if (kind === "sensor_threshold") return { state: "above" };
  return {};
}

/** Add or take away one kind. "Described" stays alone: it has its own question. */
export function toggleEvent(events: TriggerEvent[], kind: TriggerKind): TriggerEvent[] {
  if (events.some((e) => e.kind === kind)) return events.filter((e) => e.kind !== kind);
  const added = { kind, params: defaultParams(kind) };
  if (kind === "described") return [added];
  return [...events.filter((e) => e.kind !== "described"), added].slice(-EVENTS_MAX);
}

export type Draft = TriggerInput;

export function newTrigger(): Draft {
  return {
    name: "",
    agent_slug: "",
    port: "",
    events: [],
    schedule: null,
    check_text: null,
    keep_looking: false,
    instructions: "",
    deliver: { chat: true, telegram: false, email: false },
    session_mode: "daily",
    cooldown_sec: 60,
    max_runs_per_hour: 30,
    may_speak: false,
    reasoning: null,
  };
}

/** Steps of the form, in order. */
export const STEPS = ["where", "what", "details", "action", "summary"] as const;
export type Step = (typeof STEPS)[number];

/** The first step with something missing, or `null` when it can be saved. */
export const firstIncomplete = (draft: Draft): Step | null => STEPS.find((step) => missing(draft, step)) ?? null;

/** The first thing missing in a step of the form, or `null` when the step is complete. */
export type Missing = "port" | "kind" | "text" | "labels" | "states" | "minutes" | "hours" | "name" | "instructions" | "limits" | "interval";

const inRange = (value: unknown, min: number, max: number) => typeof value === "number" && Number.isInteger(value) && value >= min && value <= max;

export function missing(draft: Draft, step: Step): Missing | null {
  const { events, schedule } = draft;
  if (step === "where") return draft.agent_slug && draft.port ? null : "port";
  if (step === "what") {
    if (!events.length) return "kind";
    for (const { kind, params } of events) {
      if (kind === "described" && !params.text?.trim()) return "text";
      if ((kind === "object_detected" || kind === "gesture" || kind === "sound_detected") && !params.labels?.length) return "labels";
      if (kind === "pose" && !params.states?.length) return "states";
      if ((kind === "person_stays" || kind === "device_offline") && !inRange(params.minutes, 1, 120)) return "minutes";
    }
    return null;
  }
  if (step === "details") {
    if (schedule && (!schedule.days.length || !schedule.from || !schedule.to || schedule.from === schedule.to)) return "hours";
    return inRange(draft.cooldown_sec, INTERVAL_MIN, INTERVAL_MAX) ? null : "interval";
  }
  if (step === "summary") return null;
  if (!draft.name.trim()) return "name";
  if (!draft.instructions.trim()) return "instructions";
  return inRange(draft.max_runs_per_hour, 1, RUNS_MAX) ? null : "limits";
}

/** What is sent to the backend: trimmed, and without what the chosen events do not use. */
export function toInput(draft: Draft): TriggerInput {
  const { events } = draft;
  return {
    ...toDraft(draft),
    name: draft.name.trim(),
    events: events.map(({ kind, params }) => ({ kind, params: params.text === undefined ? params : { ...params, text: params.text.trim() } })),
    check_text: canCheck(events) ? draft.check_text?.trim() || null : null,
    keep_looking: canKeepLooking(events) && draft.keep_looking,
    instructions: draft.instructions.trim(),
    // The conversation is always written, whatever else is asked.
    deliver: { ...draft.deliver, chat: true },
  };
}

/** The fields of the form, out of a saved trigger or of what the AI wrote. */
export function toDraft(from: Trigger | TriggerInput): Draft {
  const { name, agent_slug, port, events, schedule, check_text, keep_looking, instructions, deliver, session_mode, cooldown_sec, max_runs_per_hour, may_speak, reasoning } = from;
  return { name, agent_slug, port, events, schedule, check_text, keep_looking, instructions, deliver, session_mode, cooldown_sec, max_runs_per_hour, may_speak, reasoning };
}

/** The run that says how the trigger is doing: still going, or the newest one. */
export const running = (run: TriggerRun | null | undefined): boolean =>
  !!run && (run.outcome === "running" || (!run.outcome && !run.finished_at));

/** Why the picture check decided as it did, when the backend says. */
export function checkReason(run: TriggerRun): string {
  const answer = run.check_answer;
  if (!answer) return "";
  if (typeof answer !== "string") return answer.reason ?? "";
  try {
    return (JSON.parse(answer) as { reason?: string }).reason ?? "";
  } catch {
    return answer;
  }
}

/** A label of a model as words ("cell_phone" -> "cell phone"). */
export const labelText = (label: string): string => label.replaceAll("_", " ");
