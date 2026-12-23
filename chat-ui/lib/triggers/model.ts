/**
 * Rules of the trigger form and of its list, without React: which kinds can be
 * chosen, the values a new trigger starts with, what is still missing before it
 * can be saved and how hours and outcomes are read.
 */

import type { Availability, CatalogueItem, State, Trigger, TriggerInput, TriggerKind, TriggerParams, TriggerRun } from "./api.ts";

export const INSTRUCTIONS_MAX = 4000;
export const DESCRIPTION_MAX = 300;
export const POSES = ["fallen", "lying", "hands_raised"] as const;
export const GESTURES = ["open_palm", "closed_fist", "thumb_up", "thumb_down", "victory", "pointing_up"] as const;
export const EVERY_DAY = [1, 2, 3, 4, 5, 6, 7];

/** Kinds that must not be taken for a certified alarm; the form says so. */
export const notAnAlarm = (kind: TriggerKind): boolean => kind === "pose" || kind === "sound_detected" || kind === "described";

/** Kinds whose event comes from a picture, where an optional check by the vision model makes sense. */
export const canCheck = (kind: TriggerKind): boolean =>
  ["motion_started", "motion_ended", "person_entered", "person_left", "person_stays", "object_detected", "pose", "gesture"].includes(kind);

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

export type Draft = Omit<TriggerInput, "kind"> & { kind: TriggerKind | "" };

export function newTrigger(): Draft {
  return {
    name: "",
    agent_slug: "",
    port: "",
    kind: "",
    params: {},
    schedule: null,
    check_text: null,
    instructions: "",
    deliver: { chat: true, telegram: false, email: false },
    session_mode: "daily",
    cooldown_sec: 60,
    max_runs_per_hour: 6,
    may_speak: false,
  };
}

/** The first thing missing in a step of the form, or `null` when the step is complete. */
export type Missing = "port" | "kind" | "text" | "labels" | "states" | "minutes" | "hours" | "name" | "instructions" | "limits";

const inRange = (value: unknown, min: number, max: number) => typeof value === "number" && Number.isInteger(value) && value >= min && value <= max;

export function missing(draft: Draft, step: "where" | "what" | "details" | "action"): Missing | null {
  const { kind, params, schedule } = draft;
  if (step === "where") return draft.agent_slug && draft.port ? null : "port";
  if (step === "what") return kind ? null : "kind";
  if (step === "details") {
    if (kind === "described" && !params.text?.trim()) return "text";
    if ((kind === "object_detected" || kind === "gesture" || kind === "sound_detected") && !params.labels?.length) return "labels";
    if (kind === "pose" && !params.states?.length) return "states";
    if ((kind === "person_stays" || kind === "device_offline") && !inRange(params.minutes, 1, 120)) return "minutes";
    if (schedule && (!schedule.days.length || !schedule.from || !schedule.to || schedule.from === schedule.to)) return "hours";
    return null;
  }
  if (!draft.name.trim()) return "name";
  if (!draft.instructions.trim()) return "instructions";
  return inRange(draft.cooldown_sec, 10, 86_400) && inRange(draft.max_runs_per_hour, 1, 60) ? null : "limits";
}

/** What is sent to the backend: trimmed, and without what the chosen kind does not use. */
export function toInput(draft: Draft): TriggerInput {
  const kind = draft.kind as TriggerKind;
  const params = { ...draft.params };
  if (params.text !== undefined) params.text = params.text.trim();
  return {
    name: draft.name.trim(),
    agent_slug: draft.agent_slug,
    port: draft.port,
    kind,
    params,
    schedule: draft.schedule,
    check_text: canCheck(kind) ? draft.check_text?.trim() || null : null,
    instructions: draft.instructions.trim(),
    // The conversation is always written, whatever else is asked.
    deliver: { ...draft.deliver, chat: true },
    session_mode: draft.session_mode,
    cooldown_sec: draft.cooldown_sec,
    max_runs_per_hour: draft.max_runs_per_hour,
    may_speak: draft.may_speak,
  };
}

export function toDraft(trigger: Trigger): Draft {
  const { name, agent_slug, port, kind, params, schedule, check_text, instructions, deliver, session_mode, cooldown_sec, max_runs_per_hour, may_speak } = trigger;
  return {
    name,
    agent_slug,
    port,
    kind,
    params,
    schedule,
    check_text,
    instructions,
    deliver,
    session_mode,
    cooldown_sec,
    max_runs_per_hour,
    may_speak,
  };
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
