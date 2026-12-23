"use client";

/**
 * Guided form of a trigger, create and edit: where to look, what must happen,
 * details and hours, what the agent does, then the sentence that sums it up with
 * "Try". The rules are in `lib/triggers/model.ts`.
 */

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { Bell, Camera, DoorOpen, Ear, Eye, Gauge, Hand, MousePointerClick, PersonStanding, ScanSearch, Timer, Wifi, WifiOff, Zap } from "lucide-react";

import { dayName, useTriggerText } from "@/components/triggers/text";
import { TriggerRuns } from "@/components/triggers/TriggerRuns";
import { Dialog, Field, inputCls, Note, outlineBtn, solidBtn } from "@/components/settings/ui";
import type { DeviceAgent } from "@/lib/devices/api";
import { type Catalogue, type Trigger, type TriggerKind, type TriggersApi } from "@/lib/triggers/api";
import {
  canCheck,
  choosable,
  defaultParams,
  DESCRIPTION_MAX,
  EVERY_DAY,
  GESTURES,
  grantsOnSave,
  INSTRUCTIONS_MAX,
  missing,
  newTrigger,
  notAnAlarm,
  POSES,
  sortCatalogue,
  toDraft,
  toInput,
  type Draft,
} from "@/lib/triggers/model";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";

const ICONS: Record<TriggerKind, typeof Zap> = {
  motion_started: Eye,
  motion_ended: Eye,
  person_entered: PersonStanding,
  person_left: DoorOpen,
  person_stays: Timer,
  object_detected: ScanSearch,
  pose: PersonStanding,
  gesture: Hand,
  described: Camera,
  speech_started: Ear,
  sound_detected: Bell,
  sensor_threshold: Gauge,
  button: MousePointerClick,
  device_offline: WifiOff,
  device_online: Wifi,
};

const STEPS = ["where", "what", "details", "action", "summary"] as const;
type Step = (typeof STEPS)[number];

/** Ports an event can come from. */
const WATCHABLE = new Set(["camera", "microphone", "sensor"]);

export function TriggerDialog({
  api,
  agents,
  trigger,
  onClose,
}: {
  api: TriggersApi;
  agents: DeviceAgent[];
  /** The trigger being edited; `null` for a new one. */
  trigger: Trigger | null;
  onClose: () => void;
}) {
  const t = useT();
  const text = useTriggerText();
  const [draft, setDraft] = useState<Draft>(() => (trigger ? toDraft(trigger) : newTrigger()));
  const [step, setStep] = useState<Step>(trigger ? "summary" : "where");
  const [catalogue, setCatalogue] = useState<{ port: string; data: Catalogue | null }>({ port: "", data: null });
  const [problem, setProblem] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  /** Set once saved: the form turns into the result of "Try". */
  const [saved, setSaved] = useState<Trigger | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);

  const set = (patch: Partial<Draft>) => {
    setDraft((now) => ({ ...now, ...patch }));
    setProblem(null);
  };
  const setParams = (patch: Draft["params"]) => set({ params: { ...draft.params, ...patch } });

  const ports = agents.flatMap((agent) =>
    agent.ports.filter((p) => WATCHABLE.has(p.kind)).map((port) => ({ agent, port, value: `${agent.slug}/${port.name}` })),
  );
  const chosenPort = draft.port ? `${draft.agent_slug}/${draft.port}` : "";
  const agentName = agents.find((a) => a.slug === draft.agent_slug)?.name ?? draft.agent_slug;

  // What the chosen port can report.
  useEffect(() => {
    if (!draft.agent_slug || !draft.port) return;
    const port = `${draft.agent_slug}/${draft.port}`;
    let gone = false;
    api.catalogue(draft.agent_slug, draft.port).then(
      (data) => !gone && setCatalogue({ port, data }),
      () => !gone && setCatalogue({ port, data: { items: [] } }),
    );
    return () => {
      gone = true;
    };
  }, [api, draft.agent_slug, draft.port]);

  // Each step starts from its title, for keyboards and screen readers.
  useEffect(() => {
    heading.current?.focus();
  }, [step, saved]);

  const offered = catalogue.port === chosenPort ? catalogue.data : null;
  const items = offered?.items ?? null;
  const chosen = items?.find((i) => i.id === draft.kind);
  // "A thing you describe" also needs the event that says when to look.
  const lookAfter = draft.kind === "described" ? items?.find((i) => i.id === draft.params.after) : undefined;
  const labels = chosen?.labels;
  /** Why the picture check cannot be used on this port, if it cannot. */
  const noCheck = offered?.check && offered.check.availability !== "ready" ? text.unavailable(offered.check) : null;
  const index = STEPS.indexOf(step);

  const next = () => {
    const lack = step === "summary" ? null : missing(draft, step);
    if (lack) return setProblem(t(`triggers.missing.${lack}`));
    setProblem(null);
    setStep(STEPS[index + 1]);
  };

  const save = async (andTry: boolean) => {
    for (const s of ["where", "what", "details", "action"] as const) {
      const lack = missing(draft, s);
      if (lack) {
        setStep(s);
        return setProblem(t(`triggers.missing.${lack}`));
      }
    }
    setSaving(true);
    setProblem(null);
    try {
      // The form said that saving allows the device to report the event.
      const input = { ...toInput(draft), ...((grantsOnSave(chosen) || grantsOnSave(lookAfter)) && { grant_events: true }) };
      const result = trigger ? await api.update(trigger.id, input) : await api.create(input);
      if (!andTry) return onClose();
      setSaved(result);
      await api.test(result.id);
    } catch (error) {
      setProblem(text.problem(error));
    } finally {
      setSaving(false);
    }
  };

  const toggle = (list: string[] | undefined, value: string) =>
    list?.includes(value) ? list.filter((v) => v !== value) : [...(list ?? []), value];

  const checks = (values: readonly string[], selected: string[] | undefined, onChange: (next: string[]) => void, legend: string) => (
    <fieldset className="flex flex-col gap-2">
      <legend className="mb-1 text-sm font-medium">{legend}</legend>
      <div className="flex max-h-48 flex-wrap gap-2 overflow-y-auto">
        {values.map((value) => (
          <label key={value} className="flex cursor-pointer items-center gap-2 rounded-xl border border-border px-3 py-2 text-sm">
            <input type="checkbox" checked={!!selected?.includes(value)} onChange={() => onChange(toggle(selected, value))} />
            {text.label(value)}
          </label>
        ))}
      </div>
    </fieldset>
  );

  const number = (label: string, value: number | undefined, min: number, max: number, onChange: (v: number) => void, hint?: string) => (
    <Field label={label} hint={hint}>
      <input type="number" inputMode="numeric" className={inputCls} min={min} max={max} value={value ?? ""} onChange={(e) => onChange(Number(e.target.value))} />
    </Field>
  );

  return (
    <div className="settings-scope">
      <Dialog
        title={t(trigger ? "schedulesPage.edit_title" : "triggers.dialog.title")}
        closeLabel={t("btn.close")}
        onClose={onClose}
        className="max-w-2xl"
      >
        {saved ? (
          <div className="flex flex-col gap-4">
            <h3 ref={heading} tabIndex={-1} className="text-base font-semibold outline-none">
              {t("triggers.dialog.trying")}
            </h3>
            <p className="text-sm text-muted-foreground">{t("triggers.dialog.trying_hint")}</p>
            {problem ? <Note tone="error">{problem}</Note> : null}
            <TriggerRuns api={api} id={saved.id} limit={5} />
            <button type="button" className={cn(solidBtn, "self-end")} onClick={onClose}>
              {t("btn.close")}
            </button>
          </div>
        ) : (
          <form
            className="flex flex-col gap-4"
            noValidate
            onSubmit={(e) => {
              e.preventDefault();
              if (step === "summary") void save(false);
              else next();
            }}
          >
            <div>
              <p className="text-xs text-muted-foreground">{t("triggers.dialog.step", { n: String(index + 1), total: String(STEPS.length) })}</p>
              <h3 ref={heading} tabIndex={-1} className="text-base font-semibold outline-none">
                {t(`triggers.step.${step}`)}
              </h3>
            </div>

            {step === "where" &&
              (ports.length ? (
                <fieldset className="flex flex-col gap-2">
                  <legend className="sr-only">{t("triggers.step.where")}</legend>
                  {ports.map(({ agent, port, value }) => (
                    <label
                      key={value}
                      className={cn(
                        "flex items-start gap-3 rounded-2xl border border-border p-3",
                        value === chosenPort && "border-foreground/50 bg-secondary/60",
                        port.connected ? "cursor-pointer" : "opacity-70",
                      )}
                    >
                      <input
                        type="radio"
                        name="trigger-port"
                        className="mt-1"
                        disabled={!port.connected}
                        checked={value === chosenPort}
                        onChange={() => set({ agent_slug: agent.slug, port: port.name, kind: "", params: {} })}
                      />
                      <span className="min-w-0 break-words text-sm">
                        <span className="block font-semibold">
                          {agent.name} · {port.name}
                        </span>
                        <span className="block text-xs text-muted-foreground">
                          {port.connected ? port.connected.device_name : t("triggers.dialog.not_connected")}
                        </span>
                      </span>
                    </label>
                  ))}
                </fieldset>
              ) : (
                <Note tone="warn">{t("triggers.dialog.no_ports")}</Note>
              ))}
            {step === "where" && ports.some((p) => !p.port.connected) && (
              <Link href="/devices" className="focus-ring self-start rounded-lg text-sm font-semibold underline">
                {t("triggers.dialog.open_devices")}
              </Link>
            )}

            {step === "what" &&
              (items === null ? (
                <p className="text-sm text-muted-foreground">{t("schedulesPage.loading")}</p>
              ) : items.length === 0 ? (
                <Note tone="warn">{t("triggers.dialog.no_catalogue")}</Note>
              ) : (
                <fieldset className="grid gap-2 sm:grid-cols-2">
                  <legend className="sr-only">{t("triggers.step.what")}</legend>
                  {sortCatalogue(items).map((item) => {
                    const Icon = ICONS[item.id] ?? Zap;
                    const open = choosable(item);
                    return (
                      <label
                        key={item.id}
                        className={cn(
                          "flex items-start gap-3 rounded-2xl border border-border p-3",
                          draft.kind === item.id && "border-foreground/50 bg-secondary/60",
                          open ? "cursor-pointer" : "border-dashed",
                        )}
                      >
                        <input
                          type="radio"
                          name="trigger-kind"
                          className="sr-only peer"
                          disabled={!open}
                          checked={draft.kind === item.id}
                          onChange={() => set({ kind: item.id, params: defaultParams(item.id), check_text: null })}
                        />
                        <Icon className={cn("mt-0.5 h-5 w-5 shrink-0 rounded peer-focus-visible:ring-2 peer-focus-visible:ring-ring", !open && "text-muted-foreground")} aria-hidden />
                        <span className="min-w-0 text-sm">
                          <span className="block font-semibold">{t(`triggers.kind.${item.id}.name`)}</span>
                          <span className="block text-xs text-muted-foreground">{t(`triggers.kind.${item.id}.hint`)}</span>
                          {item.availability !== "ready" && (
                            <span className="mt-1 block text-xs font-medium text-warning">{text.unavailable(item)}</span>
                          )}
                          {["connect_device", "approve_capability", "allow_station"].includes(item.action ?? "") && (
                            <Link href="/devices" className="focus-ring mt-1 inline-block rounded text-xs font-semibold underline">
                              {t("triggers.dialog.open_devices")}
                            </Link>
                          )}
                        </span>
                      </label>
                    );
                  })}
                </fieldset>
              ))}

            {step === "details" && draft.kind && (
              <>
                {grantsOnSave(chosen) && <Note>{t("triggers.dialog.will_grant")}</Note>}
                {notAnAlarm(draft.kind) && <Note tone="warn">{t("triggers.dialog.not_an_alarm")}</Note>}
                {draft.kind === "described" && (
                  <>
                    <Field label={t("triggers.field.description")} hint={t("triggers.field.description_hint")}>
                      <textarea className={inputCls} rows={2} maxLength={DESCRIPTION_MAX} value={draft.params.text ?? ""} onChange={(e) => setParams({ text: e.target.value })} />
                    </Field>
                    <Field label={t("triggers.field.after")}>
                      <select className={inputCls} value={draft.params.after} onChange={(e) => setParams({ after: e.target.value as Draft["params"]["after"] })}>
                        {(["person_entered", "motion_started", "motion_ended"] as const).map((after) => (
                          <option key={after} value={after} disabled={items?.some((i) => i.id === after && !choosable(i))}>
                            {t(`triggers.kind.${after}.name`)}
                          </option>
                        ))}
                      </select>
                    </Field>
                  </>
                )}
                {(draft.kind === "person_stays" || draft.kind === "device_offline") &&
                  number(t("triggers.field.minutes"), draft.params.minutes, 1, 120, (minutes) => setParams({ minutes }))}
                {draft.kind === "pose" && checks(POSES, draft.params.states, (states) => setParams({ states }), t("triggers.field.states"))}
                {draft.kind === "gesture" && checks(labels?.length ? labels : GESTURES, draft.params.labels, (l) => setParams({ labels: l }), t("triggers.field.labels"))}
                {(draft.kind === "object_detected" || draft.kind === "sound_detected") &&
                  (labels?.length ? (
                    checks(labels, draft.params.labels, (l) => setParams({ labels: l }), t("triggers.field.labels"))
                  ) : (
                    <Field label={t("triggers.field.labels")} hint={t("triggers.field.labels_hint")}>
                      <input
                        className={inputCls}
                        defaultValue={draft.params.labels?.join(", ")}
                        onChange={(e) => setParams({ labels: e.target.value.split(",").map((v) => v.trim().toLowerCase().replaceAll(" ", "_")).filter(Boolean) })}
                      />
                    </Field>
                  ))}

                <label className="flex items-center gap-2 text-sm font-medium">
                  <input
                    type="checkbox"
                    checked={!!draft.schedule}
                    onChange={(e) =>
                      set({ schedule: e.target.checked ? { days: EVERY_DAY, from: "19:00", to: "08:00", tz: Intl.DateTimeFormat().resolvedOptions().timeZone } : null })
                    }
                  />
                  {t("triggers.field.hours_only")}
                </label>
                {draft.schedule && (
                  <div className="flex flex-col gap-3 rounded-2xl border border-border p-3">
                    <div className="grid grid-cols-2 gap-3">
                      {(["from", "to"] as const).map((edge) => (
                        <Field key={edge} label={t(`triggers.field.${edge}`)}>
                          <input type="time" className={inputCls} value={draft.schedule![edge]} onChange={(e) => set({ schedule: { ...draft.schedule!, [edge]: e.target.value } })} />
                        </Field>
                      ))}
                    </div>
                    <fieldset>
                      <legend className="mb-1 text-sm font-medium">{t("triggers.field.days")}</legend>
                      <div className="flex flex-wrap gap-2">
                        {EVERY_DAY.map((day) => (
                          <label key={day} className="flex cursor-pointer items-center gap-1.5 rounded-xl border border-border px-2.5 py-1.5 text-sm">
                            <input
                              type="checkbox"
                              checked={draft.schedule!.days.includes(day)}
                              onChange={() => {
                                const days = draft.schedule!.days;
                                set({ schedule: { ...draft.schedule!, days: days.includes(day) ? days.filter((d) => d !== day) : [...days, day].sort() } });
                              }}
                            />
                            {dayName(day)}
                          </label>
                        ))}
                      </div>
                    </fieldset>
                    <p className="text-xs text-muted-foreground">{t("triggers.field.hours_hint", { tz: draft.schedule.tz })}</p>
                  </div>
                )}
                {canCheck(draft.kind) && (
                  <Field label={t("triggers.field.check")} hint={noCheck ?? t("triggers.field.check_hint")}>
                    {/* A check already written stays editable, so that it can be removed. */}
                    <input className={inputCls} maxLength={DESCRIPTION_MAX} disabled={!!noCheck && !draft.check_text} value={draft.check_text ?? ""} onChange={(e) => set({ check_text: e.target.value })} />
                  </Field>
                )}
              </>
            )}

            {step === "action" && (
              <>
                <Field label={t("schedulesPage.field_name")}>
                  <input className={inputCls} maxLength={120} value={draft.name} onChange={(e) => set({ name: e.target.value })} />
                </Field>
                <Field label={t("triggers.field.instructions")} hint={t("triggers.field.instructions_hint")}>
                  <textarea className={inputCls} rows={4} maxLength={INSTRUCTIONS_MAX} value={draft.instructions} onChange={(e) => set({ instructions: e.target.value })} />
                </Field>
                <fieldset className="flex flex-col gap-2">
                  <legend className="mb-1 text-sm font-medium">{t("triggers.field.deliver")}</legend>
                  <label className="flex items-center gap-2 text-sm">
                    <input type="checkbox" checked disabled />
                    {t("triggers.deliver.chat")}
                  </label>
                  {(["telegram", "email"] as const).map((channel) => (
                    <label key={channel} className="flex items-start gap-2 text-sm">
                      <input type="checkbox" className="mt-1" checked={draft.deliver[channel]} onChange={(e) => set({ deliver: { ...draft.deliver, [channel]: e.target.checked } })} />
                      <span>
                        {t(`triggers.deliver.${channel}`)}
                        <span className="block text-xs text-muted-foreground">{t(`triggers.deliver.${channel}_hint`)}</span>
                      </span>
                    </label>
                  ))}
                </fieldset>
                <label className="flex items-start gap-2 text-sm">
                  <input type="checkbox" className="mt-1" checked={draft.may_speak} onChange={(e) => set({ may_speak: e.target.checked })} />
                  <span>
                    {t("triggers.field.may_speak")}
                    <span className="block text-xs text-muted-foreground">{t("triggers.field.may_speak_hint")}</span>
                  </span>
                </label>
                <Field label={t("schedulesPage.session_legend")}>
                  <select className={inputCls} value={draft.session_mode} onChange={(e) => set({ session_mode: e.target.value as Draft["session_mode"] })}>
                    {(["daily", "new", "fixed"] as const).map((mode) => (
                      <option key={mode} value={mode}>
                        {t(`triggers.session.${mode}`)}
                      </option>
                    ))}
                  </select>
                </Field>
                <div className="grid gap-3 sm:grid-cols-2">
                  {number(t("triggers.field.cooldown"), draft.cooldown_sec, 10, 86_400, (v) => set({ cooldown_sec: v }))}
                  {number(t("triggers.field.max"), draft.max_runs_per_hour, 1, 60, (v) => set({ max_runs_per_hour: v }))}
                </div>
              </>
            )}

            {step === "summary" && (
              <>
                <p className="rounded-2xl border border-border bg-secondary/60 p-4 text-sm leading-relaxed">{text.summary(draft, agentName)}</p>
                <p className="whitespace-pre-wrap break-words text-sm text-muted-foreground">{draft.instructions}</p>
                <p className="text-xs text-muted-foreground">{t("triggers.dialog.observe_only")}</p>
                {draft.kind && notAnAlarm(draft.kind) && <Note tone="warn">{t("triggers.dialog.not_an_alarm")}</Note>}
              </>
            )}

            {problem ? <Note tone="error">{problem}</Note> : null}

            <div className="flex flex-wrap justify-end gap-2">
              {index > 0 && (
                <button type="button" className={cn(outlineBtn, "mr-auto")} onClick={() => (setProblem(null), setStep(STEPS[index - 1]))}>
                  {t("btn.back")}
                </button>
              )}
              {step === "summary" ? (
                <>
                  <button type="button" className={outlineBtn} disabled={saving} onClick={() => void save(true)}>
                    {t("triggers.dialog.save_try")}
                  </button>
                  <button type="submit" className={solidBtn} disabled={saving}>
                    {saving ? t("schedulesPage.saving") : t(trigger ? "schedulesPage.save" : "schedulesPage.create")}
                  </button>
                </>
              ) : (
                <button type="submit" className={solidBtn}>
                  {t("triggers.dialog.next")}
                </button>
              )}
            </div>
          </form>
        )}
      </Dialog>
    </div>
  );
}
