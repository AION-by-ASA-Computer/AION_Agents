"use client";

/**
 * Step by step form of an automation on events, create and edit: where to look,
 * what starts it, when, what the agent does, then the whole automation at a
 * glance with "Try". A draft written by the AI opens on the last step, where it
 * can also be changed in one's own words. Rules in `lib/triggers/model.ts`.
 */

import Link from "next/link";
import { useEffect, useRef, useState, type ReactNode } from "react";
import {
  Bell,
  Bot,
  Camera,
  Check,
  ClipboardCheck,
  Clock,
  DoorOpen,
  Ear,
  Eye,
  Gauge,
  Hand,
  Mic,
  MousePointerClick,
  Pencil,
  PersonStanding,
  ScanSearch,
  Send,
  Sparkles,
  Timer,
  Wifi,
  WifiOff,
  Zap,
} from "lucide-react";

import { AiPrompt } from "@/components/triggers/AiPrompt";
import { Stepper } from "@/components/triggers/Stepper";
import { dayName, useTriggerText } from "@/components/triggers/text";
import { TriggerRuns } from "@/components/triggers/TriggerRuns";
import { Dialog, Field, inputCls, Note, outlineBtn, solidBtn, Switch } from "@/components/settings/ui";
import { type Catalogue, type Trigger, type TriggerAgent, type TriggerInput, type TriggerKind, type TriggerParams, type TriggersApi } from "@/lib/triggers/api";
import {
  canCheck,
  canKeepLooking,
  choosable,
  DESCRIPTION_MAX,
  EVENTS_MAX,
  EVERY_DAY,
  firstIncomplete,
  GESTURES,
  grantsOnSave,
  INSTRUCTIONS_MAX,
  INTERVAL_MAX,
  INTERVAL_MIN,
  INTERVALS,
  missing,
  newTrigger,
  notAnAlarm,
  POSES,
  REASONING,
  RUNS_MAX,
  sortCatalogue,
  STEPS,
  toDraft,
  toggleEvent,
  toInput,
  type Draft,
  type Step,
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

const STEP_ICONS = { where: Camera, what: Zap, details: Clock, action: Bot, summary: ClipboardCheck } satisfies Record<Step, typeof Zap>;

/** A choice drawn as a tile; the real input stays inside for keyboards and screen readers. */
const tileCls = (on: boolean, open = true) =>
  cn(
    "relative flex items-start gap-3 rounded-2xl border p-3.5 transition-colors has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-ring",
    on ? "border-foreground bg-secondary/70" : "border-border",
    open ? "cursor-pointer" : "border-dashed",
    open && !on && "hover:border-foreground/40 hover:bg-secondary/40",
  );
const chipCls = (on: boolean) =>
  cn(
    "inline-flex cursor-pointer items-center gap-2 rounded-xl border px-3 py-2 text-sm transition-colors has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-ring",
    on ? "border-foreground bg-foreground text-background" : "border-border hover:border-foreground/40",
  );

export function TriggerDialog({
  api,
  agents,
  trigger,
  initial,
  onClose,
}: {
  api: TriggersApi;
  agents: TriggerAgent[];
  /** The trigger being edited; `null` for a new one. */
  trigger: Trigger | null;
  /** What the AI wrote for a new one. */
  initial?: TriggerInput;
  onClose: () => void;
}) {
  const t = useT();
  const text = useTriggerText();
  const [draft, setDraft] = useState<Draft>(() => (trigger || initial ? toDraft((trigger ?? initial)!) : newTrigger()));
  const [step, setStep] = useState<Step>(trigger || initial ? "summary" : "where");
  const [reached, setReached] = useState(trigger || initial ? STEPS.length - 1 : 0);
  const [catalogue, setCatalogue] = useState<{ port: string; data: Catalogue | null }>({ port: "", data: null });
  const [problem, setProblem] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  /** What the AI said about its last change. */
  const [aiNote, setAiNote] = useState("");
  const [aiBusy, setAiBusy] = useState(false);
  /** Set once saved: the form turns into the result of "Try". */
  const [saved, setSaved] = useState<Trigger | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);

  const set = (patch: Partial<Draft>) => {
    setDraft((now) => ({ ...now, ...patch }));
    setProblem(null);
  };
  const setParams = (kind: TriggerKind, patch: TriggerParams) =>
    set({ events: draft.events.map((e) => (e.kind === kind ? { kind, params: { ...e.params, ...patch } } : e)) });

  const ports = agents.flatMap((agent) => agent.ports.map((port) => ({ agent, port, value: `${agent.slug}/${port.name}` })));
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
  const itemOf = (kind: string | undefined) => items?.find((i) => i.id === kind);
  const kinds = draft.events.map((e) => e.kind);
  const checkable = canCheck(draft.events);
  const lasting = canKeepLooking(draft.events);
  // Besides the chosen events: when "described" looks, and the exit that ends "keep looking".
  const used = [...kinds, ...draft.events.map((e) => e.params.after), draft.keep_looking && lasting ? "person_left" : undefined];
  const willGrant = used.some((kind) => grantsOnSave(itemOf(kind)));
  const alarm = kinds.some(notAnAlarm);
  /** Why the picture question cannot be used on this port, if it cannot. */
  const noCheck = offered?.check && offered.check.availability !== "ready" ? text.unavailable(offered.check) : null;
  const index = STEPS.indexOf(step);

  const go = (to: Step) => {
    setProblem(null);
    setStep(to);
    setReached((now) => Math.max(now, STEPS.indexOf(to)));
  };
  const next = () => {
    const lack = missing(draft, step);
    if (lack) return setProblem(t(`triggers.missing.${lack}`));
    go(STEPS[index + 1]);
  };

  const save = async (andTry: boolean) => {
    const incomplete = firstIncomplete(draft);
    if (incomplete) {
      setStep(incomplete);
      return setProblem(t(`triggers.missing.${missing(draft, incomplete)}`));
    }
    setSaving(true);
    setProblem(null);
    try {
      // The form said that saving allows the device to report the events.
      const input = { ...toInput(draft), ...(willGrant && { grant_events: true }) };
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
    <fieldset>
      <legend className="mb-2 text-sm font-medium">{legend}</legend>
      <div className="flex max-h-48 flex-wrap gap-2 overflow-y-auto p-0.5">
        {values.map((value) => (
          <label key={value} className={chipCls(!!selected?.includes(value))}>
            <input type="checkbox" className="sr-only" checked={!!selected?.includes(value)} onChange={() => onChange(toggle(selected, value))} />
            {text.label(value)}
          </label>
        ))}
      </div>
    </fieldset>
  );

  /** One of a few values, as chips. */
  const pick = <V extends string | number>(name: string, legend: string, value: V, options: { value: V; label: string }[], onChange: (v: V) => void, hint?: string) => (
    <fieldset>
      <legend className="mb-2 text-sm font-medium">{legend}</legend>
      <div className="flex flex-wrap gap-2">
        {options.map((o) => (
          <label key={o.value} className={chipCls(o.value === value)}>
            <input type="radio" name={name} className="sr-only" checked={o.value === value} onChange={() => onChange(o.value)} />
            {o.label}
          </label>
        ))}
      </div>
      {hint ? <p className="mt-2 text-xs text-muted-foreground">{hint}</p> : null}
    </fieldset>
  );

  const number = (label: string, value: number | undefined, min: number, max: number, onChange: (v: number) => void, hint?: string) => (
    <Field label={label} hint={hint}>
      <input type="number" inputMode="numeric" className={inputCls} min={min} max={max} value={value || ""} onChange={(e) => onChange(Number(e.target.value))} />
    </Field>
  );

  /** A switch with its explanation, in a bordered row. */
  const option = (label: string, hint: string, checked: boolean, onChange: (v: boolean) => void, more?: ReactNode) => (
    <div className="rounded-2xl border border-border p-4">
      <div className="flex items-start gap-4">
        <div className="min-w-0 flex-1 text-sm">
          <p className="font-medium">{label}</p>
          <p className="mt-0.5 text-xs text-muted-foreground">{hint}</p>
        </div>
        <Switch checked={checked} onChange={onChange} label={label} />
      </div>
      {checked && more ? <div className="mt-4">{more}</div> : null}
    </div>
  );

  /** The questions of one chosen event, if it has any. */
  const details = ({ kind, params }: Draft["events"][number]): ReactNode => {
    const labels = itemOf(kind)?.labels;
    const setLabels = (l: string[]) => setParams(kind, { labels: l });
    if (kind === "described")
      return (
        <>
          <Field label={t("triggers.field.description")} hint={t("triggers.field.description_hint")}>
            <textarea className={inputCls} rows={2} maxLength={DESCRIPTION_MAX} value={params.text ?? ""} onChange={(e) => setParams(kind, { text: e.target.value })} />
          </Field>
          <Field label={t("triggers.field.after")}>
            <select className={inputCls} value={params.after} onChange={(e) => setParams(kind, { after: e.target.value as TriggerParams["after"] })}>
              {(["person_entered", "motion_started", "motion_ended"] as const).map((after) => (
                <option key={after} value={after} disabled={items?.some((i) => i.id === after && !choosable(i))}>
                  {t(`triggers.kind.${after}.name`)}
                </option>
              ))}
            </select>
          </Field>
        </>
      );
    if (kind === "person_stays" || kind === "device_offline") return number(t("triggers.field.minutes"), params.minutes, 1, 120, (minutes) => setParams(kind, { minutes }));
    if (kind === "pose") return checks(POSES, params.states, (states) => setParams(kind, { states }), t("triggers.field.states"));
    if (kind === "gesture") return checks(labels?.length ? labels : GESTURES, params.labels, setLabels, t("triggers.field.labels"));
    if (kind === "object_detected" || kind === "sound_detected")
      return labels?.length ? (
        checks(labels, params.labels, setLabels, t("triggers.field.labels"))
      ) : (
        <Field label={t("triggers.field.labels")} hint={t("triggers.field.labels_hint")}>
          <input
            className={inputCls}
            defaultValue={params.labels?.join(", ")}
            onChange={(e) => setLabels(e.target.value.split(",").map((v) => v.trim().toLowerCase().replaceAll(" ", "_")).filter(Boolean))}
          />
        </Field>
      );
    return null;
  };

  /** One stop of the summary: what happens there, and the way back to its step. */
  const stop = (Icon: typeof Zap, title: string, to: Step, body: ReactNode, last = false) => (
    <li className="relative flex gap-4 pb-5 last:pb-0">
      {!last && <span aria-hidden className="absolute bottom-0 left-[1.1875rem] top-10 w-0.5 rounded-full bg-border" />}
      <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border border-border bg-secondary">
        <Icon className="h-[1.125rem] w-[1.125rem]" aria-hidden />
      </span>
      <div className="min-w-0 flex-1 pt-0.5 text-sm">
        <p className="text-xs text-muted-foreground">{title}</p>
        <div className="mt-0.5 break-words leading-relaxed">{body}</div>
      </div>
      <button type="button" onClick={() => go(to)} aria-label={`${t("schedulesPage.edit")}: ${title}`} className="focus-ring flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-muted-foreground transition-colors hover:bg-secondary hover:text-foreground">
        <Pencil className="h-3.5 w-3.5" aria-hidden />
      </button>
    </li>
  );

  const capital = (words: string) => words.charAt(0).toUpperCase() + words.slice(1);
  const speeds = [{ value: "", label: t("triggers.speed.agent") }, ...REASONING.map((value) => ({ value: value as string, label: t(`triggers.speed.${value}`) }))];
  const custom = !INTERVALS.includes(draft.cooldown_sec);

  return (
    <div className="settings-scope">
      <Dialog title={t(trigger ? "schedulesPage.edit_title" : "triggers.dialog.title")} closeLabel={t("btn.close")} onClose={onClose} className="max-w-3xl">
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
            className="flex flex-col"
            noValidate
            onSubmit={(e) => {
              e.preventDefault();
              if (step === "summary") void save(false);
              else next();
            }}
          >
            <div className="pb-5 pt-3">
              <Stepper
                steps={STEPS.map((id) => ({ id, label: t(`triggers.steps.${id}`), Icon: STEP_ICONS[id] }))}
                current={step}
                reached={reached}
                label={t("triggers.dialog.step", { n: String(index + 1), total: String(STEPS.length) })}
                onGo={go}
              />
            </div>

            {/* A height that holds most steps, so that the buttons do not jump. */}
            <div key={step} className="flex min-h-[21rem] flex-col gap-5 duration-300 animate-in fade-in slide-in-from-right-2 motion-reduce:animate-none">
              <div>
                <h3 ref={heading} tabIndex={-1} className="text-lg font-semibold tracking-[-0.015em] outline-none">
                  {t(`triggers.step.${step}`)}
                </h3>
                <p className="mt-0.5 text-sm text-muted-foreground">{t(`triggers.step_hint.${step}`)}</p>
              </div>

              {step === "where" &&
                (ports.length ? (
                  <fieldset className="grid gap-3 sm:grid-cols-2">
                    <legend className="sr-only">{t("triggers.step.where")}</legend>
                    {ports.map(({ agent, port, value }) => {
                      const Icon = port.kind === "camera" ? Camera : port.kind === "microphone" ? Mic : Gauge;
                      return (
                        <label key={value} className={tileCls(value === chosenPort, !!port.connected)}>
                          <input
                            type="radio"
                            name="trigger-port"
                            className="sr-only"
                            disabled={!port.connected}
                            checked={value === chosenPort}
                            onChange={() => set({ agent_slug: agent.slug, port: port.name, events: [] })}
                          />
                          <Icon className={cn("mt-0.5 h-5 w-5 shrink-0", !port.connected && "text-muted-foreground")} aria-hidden />
                          <span className="min-w-0 flex-1 break-words text-sm">
                            <span className="block font-semibold">{port.name}</span>
                            <span className="block text-xs text-muted-foreground">{agent.name}</span>
                            <span className="mt-1.5 flex items-center gap-1.5 text-xs text-muted-foreground">
                              <span aria-hidden className={cn("h-1.5 w-1.5 shrink-0 rounded-full", port.connected?.online ? "bg-success" : "bg-muted-foreground/40")} />
                              {port.connected ? port.connected.device_name : t("triggers.dialog.not_connected")}
                            </span>
                          </span>
                          {value === chosenPort && <Check className="h-4 w-4 shrink-0" aria-hidden />}
                        </label>
                      );
                    })}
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
                  <>
                    <fieldset className="grid gap-3 sm:grid-cols-2">
                      <legend className="sr-only">{t("triggers.step.what")}</legend>
                      {sortCatalogue(items).map((item) => {
                        const Icon = ICONS[item.id] ?? Zap;
                        const on = kinds.includes(item.id);
                        const open = choosable(item);
                        return (
                          // One already chosen can always be taken away.
                          <label key={item.id} className={tileCls(on, open || on)}>
                            <input
                              type="checkbox"
                              className="sr-only"
                              disabled={!on && (!open || (kinds.length >= EVENTS_MAX && item.id !== "described"))}
                              checked={on}
                              onChange={() => set({ events: toggleEvent(draft.events, item.id) })}
                            />
                            <Icon className={cn("mt-0.5 h-5 w-5 shrink-0", !open && "text-muted-foreground")} aria-hidden />
                            <span className="min-w-0 flex-1 text-sm">
                              <span className="block font-semibold">{t(`triggers.kind.${item.id}.name`)}</span>
                              <span className="block text-xs text-muted-foreground">{t(`triggers.kind.${item.id}.hint`)}</span>
                              {item.availability !== "ready" && <span className="mt-1 block text-xs font-medium text-warning">{text.unavailable(item)}</span>}
                              {open && item.resting && <span className="mt-1 block text-xs text-muted-foreground">{t("triggers.dialog.resting")}</span>}
                              {["connect_device", "approve_capability", "allow_station"].includes(item.action ?? "") && (
                                <Link href="/devices" className="focus-ring mt-1 inline-block rounded text-xs font-semibold underline">
                                  {t("triggers.dialog.open_devices")}
                                </Link>
                              )}
                            </span>
                            <span aria-hidden className={cn("flex h-5 w-5 shrink-0 items-center justify-center rounded-md border", on ? "border-foreground bg-foreground text-background" : "border-border")}>
                              {on && <Check className="h-3.5 w-3.5" />}
                            </span>
                          </label>
                        );
                      })}
                    </fieldset>
                    {draft.events.map((event) => {
                      const body = details(event);
                      return body ? (
                        <section key={event.kind} className="flex flex-col gap-4 rounded-2xl border border-border p-4">
                          <h4 className="text-sm font-semibold">{t(`triggers.kind.${event.kind}.name`)}</h4>
                          {body}
                        </section>
                      ) : null;
                    })}
                    {alarm && <Note tone="warn">{t("triggers.dialog.not_an_alarm")}</Note>}
                  </>
                ))}

              {step === "details" && (
                <>
                  {checkable && (
                    <Field label={t("triggers.field.check")} hint={noCheck ?? t("triggers.field.check_hint")}>
                      {/* A question already written stays editable, so that it can be removed. */}
                      <input
                        className={inputCls}
                        maxLength={DESCRIPTION_MAX}
                        disabled={!!noCheck && !draft.check_text}
                        placeholder={t("triggers.field.check_example")}
                        value={draft.check_text ?? ""}
                        onChange={(e) =>
                          // What is asked about often shows up after the first moment, so a new question keeps looking.
                          set({ check_text: e.target.value, ...(!draft.check_text && lasting && { keep_looking: true }) })
                        }
                      />
                    </Field>
                  )}
                  {lasting &&
                    option(
                      t("triggers.field.keep_looking"),
                      t(draft.check_text?.trim() || kinds.includes("described") ? "triggers.field.keep_looking_check" : "triggers.field.keep_looking_hint"),
                      draft.keep_looking,
                      (keep_looking) => set({ keep_looking }),
                    )}
                  <div className="flex flex-col gap-3">
                    {pick(
                      "trigger-interval",
                      t("triggers.field.cooldown"),
                      custom ? 0 : draft.cooldown_sec,
                      [...INTERVALS.map((value) => ({ value, label: text.interval(value) })), { value: 0, label: t("triggers.field.other") }],
                      // "Other" starts from a value that has no chip of its own.
                      (seconds) => set({ cooldown_sec: seconds || 120 }),
                      t("triggers.field.cooldown_hint"),
                    )}
                    {custom && number(t("triggers.field.seconds"), draft.cooldown_sec, INTERVAL_MIN, INTERVAL_MAX, (v) => set({ cooldown_sec: v }))}
                  </div>
                  {option(
                    t("triggers.field.hours_only"),
                    draft.schedule ? t("triggers.field.hours_hint", { tz: draft.schedule.tz }) : t("triggers.field.hours_off"),
                    !!draft.schedule,
                    (on) => set({ schedule: on ? { days: EVERY_DAY, from: "19:00", to: "08:00", tz: Intl.DateTimeFormat().resolvedOptions().timeZone } : null }),
                    draft.schedule && (
                      <div className="flex flex-col gap-4">
                        <div className="grid grid-cols-2 gap-3">
                          {(["from", "to"] as const).map((edge) => (
                            <Field key={edge} label={t(`triggers.field.${edge}`)}>
                              <input type="time" className={inputCls} value={draft.schedule![edge]} onChange={(e) => set({ schedule: { ...draft.schedule!, [edge]: e.target.value } })} />
                            </Field>
                          ))}
                        </div>
                        <fieldset>
                          <legend className="mb-2 text-sm font-medium">{t("triggers.field.days")}</legend>
                          <div className="flex flex-wrap gap-2">
                            {EVERY_DAY.map((day) => {
                              const days = draft.schedule!.days;
                              const on = days.includes(day);
                              return (
                                <label key={day} className={chipCls(on)}>
                                  <input
                                    type="checkbox"
                                    className="sr-only"
                                    checked={on}
                                    onChange={() => set({ schedule: { ...draft.schedule!, days: on ? days.filter((d) => d !== day) : [...days, day].sort() } })}
                                  />
                                  {dayName(day)}
                                </label>
                              );
                            })}
                          </div>
                        </fieldset>
                      </div>
                    ),
                  )}
                </>
              )}

              {step === "action" && (
                <>
                  <Field label={t("schedulesPage.field_name")}>
                    <input className={inputCls} maxLength={120} value={draft.name} onChange={(e) => set({ name: e.target.value })} />
                  </Field>
                  <Field label={t("triggers.field.instructions")} hint={t("triggers.field.instructions_hint")}>
                    <textarea className={cn(inputCls, "[field-sizing:content] max-h-72 min-h-28")} maxLength={INSTRUCTIONS_MAX} value={draft.instructions} onChange={(e) => set({ instructions: e.target.value })} />
                  </Field>
                  {pick("trigger-speed", t("triggers.field.speed"), draft.reasoning ?? "", speeds, (v) => set({ reasoning: (v || null) as Draft["reasoning"] }), t("triggers.field.speed_hint"))}
                  {option(t("triggers.field.may_speak"), t("triggers.field.may_speak_hint"), draft.may_speak, (may_speak) => set({ may_speak }))}
                  <fieldset>
                    <legend className="mb-2 text-sm font-medium">{t("triggers.field.deliver")}</legend>
                    <div className="flex flex-wrap gap-2">
                      {(["chat", "telegram", "email"] as const).map((channel) => {
                        const on = channel === "chat" || draft.deliver[channel];
                        return (
                          <label key={channel} className={cn(chipCls(on), channel === "chat" && "cursor-default")}>
                            <input type="checkbox" className="sr-only" checked={on} disabled={channel === "chat"} onChange={(e) => set({ deliver: { ...draft.deliver, [channel]: e.target.checked } })} />
                            {on && <Check className="h-3.5 w-3.5" aria-hidden />}
                            {t(`triggers.deliver.${channel}`)}
                          </label>
                        );
                      })}
                    </div>
                    {(["telegram", "email"] as const).map((channel) =>
                      draft.deliver[channel] ? (
                        <p key={channel} className="mt-2 text-xs text-muted-foreground">
                          {t(`triggers.deliver.${channel}`)}: {t(`triggers.deliver.${channel}_hint`)}
                        </p>
                      ) : null,
                    )}
                  </fieldset>
                  <div className="grid gap-4 sm:grid-cols-2">
                    <Field label={t("schedulesPage.session_legend")}>
                      <select className={inputCls} value={draft.session_mode} onChange={(e) => set({ session_mode: e.target.value as Draft["session_mode"] })}>
                        {(["daily", "new", "fixed"] as const).map((mode) => (
                          <option key={mode} value={mode}>
                            {t(`triggers.session.${mode}`)}
                          </option>
                        ))}
                      </select>
                    </Field>
                    {number(t("triggers.field.max"), draft.max_runs_per_hour, 1, RUNS_MAX, (v) => set({ max_runs_per_hour: v }), t("triggers.field.max_hint"))}
                  </div>
                </>
              )}

              {step === "summary" && (
                <>
                  {aiNote || initial ? (
                    <div className="rounded-2xl border border-border bg-secondary/50 p-4">
                      <p className="mb-3 flex items-start gap-2 text-sm">
                        <Sparkles className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
                        <span role="status">{aiNote || t("triggers.ai.made")}</span>
                      </p>
                      {aiPrompt()}
                    </div>
                  ) : null}
                  <div>
                    <p className="mb-4 break-words text-base font-semibold">{draft.name}</p>
                    <ol>
                      {stop(
                        ICONS[kinds[0]] ?? Zap,
                        t("triggers.flow.when"),
                        "what",
                        <>
                          {capital(draft.events.map(text.happens).join(t("triggers.summary.or")))}
                          <span className="block text-xs text-muted-foreground">
                            {draft.port} · {agentName} · {text.hours(draft.schedule)}
                          </span>
                        </>,
                      )}
                      {checkable && draft.check_text?.trim()
                        ? stop(
                            ScanSearch,
                            t("triggers.flow.check"),
                            "details",
                            <>
                              {draft.check_text}
                              {draft.keep_looking && lasting ? <span className="block text-xs text-muted-foreground">{t("triggers.flow.until_yes")}</span> : null}
                            </>,
                          )
                        : null}
                      {stop(
                        Bot,
                        agentName,
                        "action",
                        <>
                          <span className="whitespace-pre-wrap">{draft.instructions}</span>
                          <span className="mt-1 block text-xs text-muted-foreground">
                            {[draft.reasoning ? `${t("triggers.field.speed")}: ${t(`triggers.speed.${draft.reasoning}`).toLowerCase()}` : "", draft.may_speak ? t("triggers.field.may_speak") : ""].filter(Boolean).join(" · ")}
                          </span>
                        </>,
                      )}
                      {stop(
                        Send,
                        t("triggers.field.deliver"),
                        "action",
                        (["chat", "telegram", "email"] as const).filter((c) => c === "chat" || draft.deliver[c]).map((c) => t(`triggers.deliver.${c}`)).join(", "),
                      )}
                      {stop(
                        Timer,
                        t("triggers.flow.again"),
                        "details",
                        t(draft.keep_looking && lasting ? "triggers.flow.again_keep" : "triggers.flow.again_event", { interval: text.interval(draft.cooldown_sec) }),
                        true,
                      )}
                    </ol>
                  </div>
                  {willGrant && <Note>{t("triggers.dialog.will_grant")}</Note>}
                  {alarm && <Note tone="warn">{t("triggers.dialog.not_an_alarm")}</Note>}
                  <p className="text-xs text-muted-foreground">{t("triggers.dialog.observe_only")}</p>
                  {!aiNote && !initial ? aiPrompt() : null}
                </>
              )}
            </div>

            <div className="sticky bottom-0 z-10 -mx-6 -mb-6 mt-5 flex flex-col gap-3 border-t border-border bg-card px-6 py-4">
              {problem ? <Note tone="error">{problem}</Note> : null}
              <div className="flex flex-wrap justify-end gap-2">
                {index > 0 && (
                  <button type="button" className={cn(outlineBtn, "mr-auto")} onClick={() => go(STEPS[index - 1])}>
                    {t("btn.back")}
                  </button>
                )}
                {step === "summary" ? (
                  <>
                    <button type="button" className={outlineBtn} disabled={saving || aiBusy} onClick={() => void save(true)}>
                      {t("triggers.dialog.save_try")}
                    </button>
                    <button type="submit" className={solidBtn} disabled={saving || aiBusy}>
                      {saving ? t("schedulesPage.saving") : t(trigger ? "schedulesPage.save" : "schedulesPage.create")}
                    </button>
                  </>
                ) : (
                  <button type="submit" className={solidBtn}>
                    {t("triggers.dialog.next")}
                  </button>
                )}
              </div>
            </div>
          </form>
        )}
      </Dialog>
    </div>
  );

  /** "Change something?": the AI rewrites the draft on screen. */
  function aiPrompt() {
    return (
      <AiPrompt
        api={api}
        current={toInput(draft)}
        placeholder={t("triggers.ai.change")}
        onBusy={setAiBusy}
        onDraft={(made) => {
          // This form is for events; a request for a time belongs to the other one.
          if (made.type === "event") set(toDraft(made.draft));
          setAiNote(made.type === "event" ? made.message || t("triggers.ai.made") : t("triggers.ai.is_time"));
        }}
      />
    );
  }
}
