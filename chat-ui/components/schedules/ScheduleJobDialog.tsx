"use client";

/**
 * Create / edit dialog of an automation: a live poster on the left, the form in three steps on the right.
 *
 * Role: "Compito" (name, colour, prompt, agent), "Quando" (`CronScheduleBuilder`, time zone) and "Chat" (one chat for
 * every run or a new one each time). Creating walks through them, editing shows them as free tabs. The three panels stay
 * mounted, so the schedule builder keeps its state when another step is shown.
 * `projectSlug` creates the job inside that project (its runs become chats of the project); the project of an existing
 * job never changes, so it is only sent on create.
 * Look ported from AION Desktop; it writes `/v1/cron-jobs`. Used by `SchedulesPanel`, `AutomationGrid` and
 * `AutomationsSection` (project panel).
 */
import { ArrowLeft, Bot, Check } from "lucide-react";
import { useEffect, useId, useState } from "react";

import { ProfileSelectorDropdown, type ProfileItem } from "@/components/chat/ProfileSelectorDropdown";
import { ColorField } from "@/components/poster/ColorPicker";
import { colorFor, colorOf } from "@/components/poster/look";
import { PosterDialog } from "@/components/poster/PosterDialog";
import { AppSelect } from "@/components/ui/radix-select";
import { createCronJob, fetchProfiles, patchCronJobOrThrow, type ScheduledJobRow } from "@/lib/api/aion";
import { isFeatureNotAllowed } from "@/lib/api/feature-errors";
import { readStoredDefaultProfileSlug, resolveDefaultProfileSlug } from "@/lib/api/user-preferences";
import { useStoredToken, useStoredUserId } from "@/lib/auth/use-stored-auth";
import { isValidCronShape } from "@/lib/cron/schedule-builder";
import { useT } from "@/lib/i18n/use-t";
import type { CardColor } from "@/lib/look";
import { CronScheduleBuilder } from "./CronScheduleBuilder";
import { ScheduleArt } from "./ScheduleArt";
import { describeCronHuman, type AutomationSeed } from "./schedules-logic";

/** Steps of the form, in order. */
const STEPS = ["task", "when", "chat"] as const;
type Step = (typeof STEPS)[number];

/** Values of `session_mode`: the same chat for every run, or a new one each time. */
const SESSION_MODES = ["fixed", "new"] as const;

const COMMON_TIMEZONES = [
  "Europe/Rome",
  "Europe/London",
  "Europe/Berlin",
  "Europe/Paris",
  "UTC",
  "America/New_York",
  "America/Los_Angeles",
  "Asia/Tokyo",
];

export function ScheduleJobDialog({
  job,
  seed,
  projectSlug,
  projectName,
  onClose,
  onSaved,
}: {
  /** The job to edit, or `null` to create one. */
  job: ScheduledJobRow | null;
  /** What a new automation starts with (example chosen at first run). */
  seed?: AutomationSeed;
  /** Project of a new job (project panel); omitted = personal job. */
  projectSlug?: string;
  /** Display name of the project, on the poster. */
  projectName?: string;
  onClose: () => void;
  /** After a successful save, just before `onClose`: the caller reloads its list. */
  onSaved: () => void;
}) {
  const t = useT();
  const userId = useStoredUserId();
  const token = useStoredToken();
  const creating = job === null;
  const sessionId = useId();
  const [agents, setAgents] = useState<ProfileItem[]>([]);
  // What the form starts with, also the reference for "unsaved changes".
  const [start] = useState(() => ({
    name: job?.name ?? seed?.name ?? "",
    cron: job?.cron_expression ?? seed?.cron ?? "0 9 * * *",
    prompt: job?.prompt ?? seed?.prompt ?? "",
    profile: job?.profile_slug ?? "",
    sessionMode: job?.session_mode ?? "fixed",
    timezone: job?.timezone || Intl.DateTimeFormat().resolvedOptions().timeZone || "Europe/Rome",
    // An older automation starts from the colour it is drawn with, so saving it under a new name does not change it.
    color: job ? colorOf(job.color, job.name) : null,
  }));
  const [name, setName] = useState(start.name);
  /** Null until the user picks one for a new automation: meanwhile the colour follows the name. */
  const [color, setColor] = useState<CardColor | null>(start.color);
  const shownColor = color ?? colorFor(name);
  const [cron, setCron] = useState(start.cron);
  const [prompt, setPrompt] = useState(start.prompt);
  const [profile, setProfile] = useState(start.profile);
  const [sessionMode, setSessionMode] = useState(start.sessionMode);
  const [timezone, setTimezone] = useState(start.timezone);
  const [step, setStep] = useState<Step>("task");
  /** Furthest step reached while creating: later ones stay disabled until the user gets there. */
  const [reached, setReached] = useState(0);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // The agents the user may use; a new automation starts with the default agent of new chats.
  useEffect(() => {
    let alive = true;
    fetchProfiles(userId, token)
      .then((rows) => {
        if (!alive) return;
        setAgents(rows.map((p) => ({ name: p.name, slug: p.slug || p.name, description: p.description, private: p.private })));
        setProfile((current) => current || resolveDefaultProfileSlug(rows, readStoredDefaultProfileSlug()));
      })
      // Without the list the selector stays hidden; the backend uses its default and validates the agent on save.
      .catch((err: unknown) => console.error("Failed to load the agents", err));
    return () => {
      alive = false;
    };
  }, [userId, token]);

  // The zone of the browser may not be in the short list: offer it too.
  const tzItems = Array.from(new Set([start.timezone, ...COMMON_TIMEZONES])).map((tz) => ({ value: tz, label: tz }));

  // The agent of a new automation is filled in by the load above: that alone is not a change of the user.
  const dirty =
    name !== start.name ||
    color !== start.color ||
    cron !== start.cron ||
    prompt !== start.prompt ||
    (start.profile !== "" && profile !== start.profile) ||
    sessionMode !== start.sessionMode ||
    timezone !== start.timezone;

  /** First step that cannot be saved yet, with what is missing. */
  const problem = (): { step: Step; message: string } | null => {
    if (!name.trim() || !prompt.trim()) return { step: "task", message: t("schedulesPage.form_required") };
    if (!isValidCronShape(cron)) return { step: "when", message: t("schedulesPage.cron.invalid") };
    return null;
  };

  /** Shows `next`; going forward from a step that is not complete explains what is missing instead. */
  const goTo = (next: Step) => {
    const wrong = problem();
    if (wrong && STEPS.indexOf(next) > STEPS.indexOf(wrong.step)) {
      setStep(wrong.step);
      setError(wrong.message);
      return;
    }
    setError(null);
    setStep(next);
    setReached((r) => Math.max(r, STEPS.indexOf(next)));
  };

  const save = async () => {
    if (saving) return;
    const wrong = problem();
    if (wrong) {
      setStep(wrong.step);
      setError(wrong.message);
      return;
    }
    setSaving(true);
    setError(null);
    const fields = {
      name: name.trim(),
      cron_expression: cron,
      prompt: prompt.trim(),
      ...(profile ? { profile_slug: profile } : {}),
      session_mode: sessionMode,
      timezone,
      color: shownColor,
    };
    try {
      if (job) await patchCronJobOrThrow(userId, job.job_id, fields, token);
      else await createCronJob(userId, { ...fields, enabled: true, ...(projectSlug ? { project_slug: projectSlug } : {}) }, token);
      onSaved();
      onClose();
    } catch (err) {
      // `schedules` chat feature revoked by an admin: translated message, not the raw API text.
      if (isFeatureNotAllowed(err)) setError(t("features.not_allowed"));
      else setError(err instanceof Error && err.message ? err.message : t("schedulesPage.save_error"));
      setSaving(false);
    }
  };

  const index = STEPS.indexOf(step);
  const last = index === STEPS.length - 1;
  const agentName = agents.find((a) => a.slug === profile)?.name;

  return (
    <PosterDialog
      label={creating ? t("schedulesPage.create_title") : t("schedulesPage.edit_title")}
      color={shownColor}
      dirty={dirty}
      busy={saving}
      onClose={onClose}
      // Enter in a field moves on while creating and saves while editing, like the main button.
      onSubmit={() => {
        if (creating && !last) goTo(STEPS[index + 1]);
        else if (creating || dirty) void save();
      }}
      poster={
        <>
          <ScheduleArt cron={cron} />
          <h2>{name.trim() || t("schedulesPage.new")}</h2>
          <p>{isValidCronShape(cron) ? describeCronHuman(cron, t) : t("schedulesPage.cron.invalid")}</p>
          <div className="po-meta">
            {agentName ? (
              <span>
                <Bot aria-hidden />
                <span>{agentName}</span>
              </span>
            ) : null}
            {projectName ? (
              <span>
                <span>{projectName}</span>
              </span>
            ) : null}
          </div>
        </>
      }
      bar={
        <ol aria-label={t("cards.steps")}>
          {STEPS.map((s, i) => (
            <li key={s}>
              <button type="button" aria-current={step === s ? "step" : undefined} disabled={creating && i > reached} onClick={() => goTo(s)}>
                {creating && i < index ? <Check aria-hidden /> : null}
                {t(`schedules_ui.step_${s}`)}
              </button>
            </li>
          ))}
        </ol>
      }
      footer={
        <>
          {error ? (
            <p role="alert" style={{ color: "hsl(var(--dt))" }}>
              {error}
            </p>
          ) : null}
          {creating && index > 0 ? (
            <button type="button" className="ag-btn q" onClick={() => goTo(STEPS[index - 1])}>
              <ArrowLeft aria-hidden />
              {t("cards.back")}
            </button>
          ) : null}
          {creating && !last ? (
            <button type="submit" className="ag-btn pri">
              {t("cards.next")}
            </button>
          ) : (
            <button type="submit" className="ag-btn pri" disabled={saving || (!creating && !dirty)}>
              {saving ? t("schedulesPage.saving") : creating ? t("schedulesPage.create") : t("schedulesPage.save")}
            </button>
          )}
        </>
      }
    >
      {/* What to do and who does it. */}
      <div hidden={step !== "task"}>
        <label className="ag-f">
          <b>{t("schedulesPage.field_name")}</b>
          <input className="ag-in" value={name} maxLength={256} autoFocus onChange={(e) => setName(e.target.value)} placeholder={t("schedulesPage.name_placeholder")} />
        </label>
        <ColorField value={shownColor} onChange={setColor} />
        <label className="ag-f">
          <b>{t("schedulesPage.field_prompt")}</b>
          <textarea className="ag-in" value={prompt} onChange={(e) => setPrompt(e.target.value)} rows={8} placeholder={t("schedulesPage.prompt_placeholder")} />
        </label>
        {agents.length > 0 && profile ? (
          <div className="ag-f">
            <ProfileSelectorDropdown profiles={agents} value={profile} onChange={setProfile} label={t("schedulesPage.field_profile")} />
          </div>
        ) : null}
      </div>

      {/* When. The time zone is rarely changed, so it lives in the builder's "Avanzato" tab. */}
      <div hidden={step !== "when"}>
        <CronScheduleBuilder
          initialValue={start.cron}
          onChange={setCron}
          timezone={timezone}
          advancedExtra={
            <div>
              <span className="mb-1 block text-sm font-medium text-foreground">{t("schedulesPage.field_timezone")}</span>
              <AppSelect
                value={timezone}
                onValueChange={setTimezone}
                items={tzItems}
                aria-label={t("schedulesPage.field_timezone")}
                triggerClassName="w-full max-w-none border-border/80 dark:border-white/15 bg-background dark:bg-black/50"
              />
            </div>
          }
        />
      </div>

      {/* Where the answers go. Native radios: arrows and screen readers work by themselves. */}
      <div hidden={step !== "chat"}>
        <div role="radiogroup" aria-labelledby={sessionId} className="ag-f">
          <b id={sessionId}>{t("schedulesPage.session_legend")}</b>
          <div className="mt-2 space-y-2">
            {SESSION_MODES.map((mode) => (
              <label
                key={mode}
                className="flex cursor-pointer items-start gap-3 rounded-2xl border border-border p-3.5 has-checked:border-foreground has-checked:bg-foreground/5 has-focus-visible:outline-2 has-focus-visible:outline-offset-2 has-focus-visible:outline-ring"
              >
                <input type="radio" name={sessionId} className="mt-1 accent-foreground" checked={sessionMode === mode} onChange={() => setSessionMode(mode)} />
                <span>
                  <span className="block text-sm font-semibold text-foreground">{t(`schedulesPage.session_${mode}`)}</span>
                  <span className="mt-0.5 block text-[13px] leading-snug text-muted-foreground">{t(`schedulesPage.session_${mode}_desc`)}</span>
                </span>
              </label>
            ))}
          </div>
        </div>
      </div>
    </PosterDialog>
  );
}
