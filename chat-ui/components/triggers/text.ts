"use client";

/** The words of a trigger: its one-sentence summary, its hours and the outcome of a run. */

import { TriggerError, type State, type TriggerEvent, type TriggerRun } from "@/lib/triggers/api";
import { canKeepLooking, labelText, type Draft } from "@/lib/triggers/model";
import { getLocale } from "@/lib/i18n/i18n-store";
import { useT } from "@/lib/i18n/use-t";

/** Short weekday names in the page's language; 1 is Monday (5 Jan 2026 was one). */
export const dayName = (day: number): string =>
  new Date(Date.UTC(2026, 0, 4 + day)).toLocaleDateString(getLocale(), { weekday: "short", timeZone: "UTC" });

export function useTriggerText() {
  const t = useT();

  /** Labels of the known gestures, poses and sounds are translated; a model's own stay as they are. */
  const label = (value: string) => {
    const key = `triggers.label.${value}`;
    const text = t(key);
    return text === key ? labelText(value) : text;
  };

  const happens = ({ kind, params }: TriggerEvent) =>
    t(`triggers.when.${kind}`, {
      minutes: String(params.minutes ?? ""),
      text: params.text ?? "",
      labels: (params.labels ?? []).map(label).join(", "),
      states: (params.states ?? []).map(label).join(", "),
    });

  /** Seconds as the largest whole unit: "30 s", "5 min", "1 h". */
  const interval = (seconds: number) =>
    seconds > 0 && seconds % 3600 === 0 ? `${seconds / 3600} h` : seconds > 0 && seconds % 60 === 0 ? `${seconds / 60} min` : `${seconds} s`;

  const hours = (schedule: Draft["schedule"]) =>
    schedule
      ? t("triggers.summary.hours", {
          from: schedule.from,
          to: schedule.to,
          days: schedule.days.length === 7 ? t("triggers.summary.every_day") : schedule.days.map(dayName).join(", "),
        })
      : t("triggers.summary.always");

  /** "When a person enters or motion starts at eyes of Guard, ... at least 1 min apart." */
  const summary = (draft: Draft, agent: string) => {
    const where = (["chat", "telegram", "email"] as const)
      .filter((channel) => channel === "chat" || draft.deliver[channel])
      .map((channel) => t(`triggers.deliver.${channel}`))
      .join(", ");
    const parts = [
      t("triggers.summary.when", { event: draft.events.map(happens).join(t("triggers.summary.or")), port: draft.port, agent, hours: hours(draft.schedule) }),
      draft.check_text?.trim() ? t("triggers.summary.check", { text: draft.check_text.trim() }) : "",
      t("triggers.summary.then", { where, interval: interval(draft.cooldown_sec) }),
      draft.keep_looking && canKeepLooking(draft.events) ? t("triggers.summary.keep") : "",
    ];
    return parts.filter(Boolean).join(" ");
  };

  /** The first of these keys that has a text. */
  const first = (...keys: string[]) => keys.map((key) => ({ key, text: t(key) })).find((x) => x.text !== x.key)?.text;

  /** Why a kind cannot be used: the precise reason when known. */
  const unavailable = (state: State) =>
    // These two say who can allow it, which the reason alone does not.
    first(`triggers.action.${state.action}`, `triggers.reason.${state.reason}`, `triggers.availability.${state.availability}`) ?? state.availability;

  /** A refusal of the backend in the person's words. */
  const problem = (error: unknown) => {
    const { code, reason, message } = error instanceof TriggerError ? error : ({} as Partial<TriggerError>);
    return (
      first(`triggers.reason.${reason}`, `triggers.error.${code}`) ??
      message ??
      (error instanceof Error ? error.message : t("schedulesPage.save_error"))
    );
  };

  const outcome = (run: TriggerRun) => (run.outcome ? t(`triggers.outcome.${run.outcome}`) : t("triggers.outcome.running"));

  /** Why a run did not go through, when there is a text for its code. */
  const why = (run: TriggerRun) => (run.reason ? first(`triggers.reason.${run.reason}`, `triggers.error.${run.reason}`) : undefined);

  return { happens, interval, hours, summary, outcome, why, label, unavailable, problem };
}
