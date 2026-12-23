"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import {
  CalendarClock,
  ChevronDown,
  ChevronUp,
  Clock,
  MessageSquare,
  Sparkles,
  X,
} from "lucide-react";

import { ComposerOptionRow } from "@/components/chat/ComposerOptionRow";
import { ProfileSelectorDropdown } from "@/components/chat/ProfileSelectorDropdown";
import {
  CronScheduleBuilder,
} from "@/components/schedules/CronScheduleBuilder";
import { AppSelect } from "@/components/ui/radix-select";
import {
  createCronJob,
  fetchProfiles,
  listCronJobRuns,
  patchCronJob,
  type ScheduledJobRow,
  type ScheduledRunRow,
} from "@/lib/api/aion";
import { isFeatureNotAllowed } from "@/lib/api/feature-errors";
import type { TimeDraft } from "@/lib/triggers/api";
import { isValidCronShape } from "@/lib/cron/schedule-builder";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";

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

const PROMPT_TEMPLATES = ["briefing", "inbox", "weekly", "research"] as const;

/**
 * Floating label input component with smooth transition animation.
 * When unfocused and empty, the label acts as a placeholder.
 * When focused or containing text, the label floats to the top border.
 */
function FloatingInput({
  id,
  label,
  value,
  onChange,
  required,
  placeholder,
  className,
  isTitle = false,
}: {
  id: string;
  label: string;
  value: string;
  onChange: (e: React.ChangeEvent<HTMLInputElement>) => void;
  required?: boolean;
  placeholder?: string;
  className?: string;
  isTitle?: boolean;
}) {
  const [isFocused, setIsFocused] = useState(false);
  const isFloating = isFocused || Boolean(value);

  return (
    <div className="relative">
      <input
        id={id}
        value={value}
        onChange={onChange}
        onFocus={() => setIsFocused(true)}
        onBlur={() => setIsFocused(false)}
        required={required}
        placeholder={isFloating ? placeholder : ""}
        className={cn(
          "peer w-full rounded-2xl border border-border/80 dark:border-white/15 bg-background dark:bg-black/50 transition-all duration-200 outline-none text-foreground hover:border-border dark:hover:border-white/25",
          isTitle
            ? "px-4 pt-6 pb-2.5 text-base sm:text-lg font-semibold tracking-tight"
            : "px-4 pt-5 pb-2 text-sm",
          isFocused ? "border-zinc-400 dark:border-zinc-500 ring-2 ring-zinc-400/20 dark:ring-zinc-400/20" : "",
          className,
        )}
      />
      <label
        htmlFor={id}
        className={cn(
          "pointer-events-none absolute left-4 transition-all duration-200 select-none",
          isFloating
            ? cn(
              "top-1.5 font-semibold uppercase tracking-wider",
              isTitle
                ? "text-[10px] text-muted-foreground peer-focus:text-foreground"
                : "text-[11px] text-foreground",
            )
            : cn(
              "font-medium text-muted-foreground",
              isTitle ? "top-4 text-base" : "top-3.5 text-sm",
            ),
        )}
      >
        {label}
        {required ? <span className="ml-1 text-destructive">*</span> : null}
      </label>
    </div>
  );
}

/**
 * Create / edit dialog of a scheduled job. Used by the personal
 * "Automazioni" page and by the "Automazioni" tab of a project panel:
 * `projectSlug` creates the job inside that project (its runs become chats
 * of the project, with its instructions, documents and memory). The project
 * of an existing job never changes, so it is only sent on create.
 */
export function ScheduleJobDialog({
  mode,
  job,
  userId,
  token,
  initialName,
  initialPrompt,
  initial,
  projectSlug,
  projectName,
  onClose,
}: {
  mode: "create" | "edit";
  job: ScheduledJobRow | null;
  userId: string;
  token: string | null;
  initialName?: string;
  initialPrompt?: string;
  /** Whole draft of a new job, written by the AI mode. */
  initial?: TimeDraft;
  /** Project of a new job (project panel); omitted = personal job. */
  projectSlug?: string;
  /** Display name of that project, for the dialog subtitle. */
  projectName?: string;
  onClose: () => void;
}) {
  const t = useT();
  const [profiles, setProfiles] = useState<
    Array<{ name: string; slug: string; description?: string }>
  >([]);
  const [name, setName] = useState(job?.name ?? initial?.name ?? initialName ?? "");
  const [cron, setCron] = useState(job?.cron_expression ?? initial?.cron_expression ?? "0 9 * * *");
  const [prompt, setPrompt] = useState(job?.prompt ?? initial?.prompt ?? initialPrompt ?? "");
  const [profile, setProfile] = useState(job?.profile_slug ?? initial?.profile_slug ?? "generic_assistant");
  const [sessionMode, setSessionMode] = useState<"fixed" | "new">(
    (job?.session_mode as "fixed" | "new") ?? initial?.session_mode ?? "fixed",
  );
  const [timezone, setTimezone] = useState(job?.timezone ?? initial?.timezone ?? "Europe/Rome");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!userId) return;
    void fetchProfiles(userId, token).then((rows) => {
      const mapped = rows.map((row) => ({
        name: row.name,
        slug: (row as { slug?: string }).slug || row.name,
        description: row.description,
        private: row.private,
      }));
      setProfiles(mapped);
      if (!job && !initial && mapped[0]?.slug) setProfile(mapped[0].slug);
    });
  }, [userId, token, job, initial]);

  const zones = COMMON_TIMEZONES.includes(timezone) ? COMMON_TIMEZONES : [timezone, ...COMMON_TIMEZONES];
  const tzItems = zones.map((tz) => ({ value: tz, label: tz }));

  async function save(e: React.FormEvent) {
    e.preventDefault();
    if (!userId || !name.trim() || !prompt.trim()) {
      setError(t("schedulesPage.form_required"));
      return;
    }
    if (!isValidCronShape(cron)) {
      setError(t("schedulesPage.cron.invalid"));
      return;
    }
    setSaving(true);
    setError(null);
    try {
      if (mode === "create") {
        const created = await createCronJob(
          userId,
          {
            name: name.trim(),
            cron_expression: cron,
            prompt: prompt.trim(),
            profile_slug: profile,
            session_mode: sessionMode,
            timezone,
            enabled: true,
            ...(projectSlug ? { project_slug: projectSlug } : {}),
          },
          token,
        );
        if (!created) throw new Error(t("schedulesPage.save_error"));
      } else if (job) {
        const updated = await patchCronJob(
          userId,
          job.job_id,
          {
            name: name.trim(),
            cron_expression: cron,
            prompt: prompt.trim(),
            profile_slug: profile,
            session_mode: sessionMode,
            timezone,
          },
          token,
        );
        if (!updated) throw new Error(t("schedulesPage.save_error"));
      }
      onClose();
    } catch (err: unknown) {
      // `schedules` chat feature revoked by an admin: translated message, not the raw API text.
      if (isFeatureNotAllowed(err)) setError(t("features.not_allowed"));
      else setError(err instanceof Error ? err.message : t("schedulesPage.save_error"));
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4 sm:p-6 backdrop-blur-md animate-in fade-in duration-200">
      <div className="max-h-[92vh] w-full max-w-2xl flex flex-col rounded-3xl border border-border/80 dark:border-white/10 bg-card dark:bg-[#18181b] text-card-foreground shadow-2xl overflow-hidden relative animate-in zoom-in-95 duration-200 before:absolute before:inset-x-0 before:top-0 before:h-px before:bg-gradient-to-r before:from-transparent before:via-white/20 before:to-transparent">
        {/* Header Modale */}
        <div className="flex items-center justify-between border-b border-border/70 dark:border-white/10 p-5 sm:p-6 bg-muted/25 dark:bg-zinc-900/60 shrink-0">
          <div className="flex items-center gap-3.5 min-w-0 pr-4">
            <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-2xl border border-border/80 dark:border-white/10 bg-muted/60 dark:bg-zinc-800 text-foreground dark:text-zinc-200 shadow-sm">
              <CalendarClock className="h-5 w-5" aria-hidden />
            </div>
            <div className="min-w-0 flex-1">
              <h2 className="text-lg sm:text-xl font-bold tracking-tight text-foreground truncate">
                {mode === "create" ? t("schedulesPage.create_title") : t("schedulesPage.edit_title")}
              </h2>
              <p className="mt-0.5 text-xs text-muted-foreground">
                {projectName || job?.project_name
                  ? t("schedulesPage.dialog_subtitle_project", {
                    name: projectName || job?.project_name || "",
                  })
                  : t("schedulesPage.dialog_subtitle")}
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded-xl p-2 text-muted-foreground hover:bg-muted dark:hover:bg-zinc-800 hover:text-foreground transition cursor-pointer shrink-0"
            aria-label={t("schedulesPage.cancel")}
          >
            <X className="h-5 w-5" />
          </button>
        </div>

        {/* Form Container */}
        <form onSubmit={(e) => void save(e)} className="flex flex-col flex-1 min-h-0 overflow-hidden bg-card dark:bg-[#18181b]">
          {/* Form Body Scrollabile */}
          <div className="flex-1 overflow-y-auto p-5 sm:p-6 space-y-6 bg-muted/10 dark:bg-zinc-950/40">
            {/* 1. Nome dell'automazione */}
            <div>
              <FloatingInput
                id="schedule-name"
                label={t("schedulesPage.field_name")}
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder={t("schedulesPage.name_placeholder")}
                isTitle
                required
              />
            </div>

            {/* 2. Pianificazione & Frequenza */}
            <div className="rounded-2xl border border-border/80 dark:border-white/10 bg-card/90 dark:bg-zinc-900/70 p-4 sm:p-5 space-y-4 shadow-xs">
              <div className="flex items-center gap-2 border-b border-border/60 dark:border-white/10 pb-2.5">
                <Clock className="h-4 w-4 text-muted-foreground dark:text-zinc-400" />
                <span className="text-xs font-semibold uppercase tracking-wide text-foreground">
                  {t("schedulesPage.schedule_label")}
                </span>
              </div>

              <div>
                <CronScheduleBuilder
                  key={job?.job_id ?? "new"}
                  initialValue={job?.cron_expression ?? cron}
                  onChange={setCron}
                  timezone={timezone}
                />
              </div>

              <div className="pt-2 border-t border-border/60 dark:border-white/10">
                <label className="mb-1.5 block text-xs font-semibold uppercase tracking-wide text-muted-foreground">
                  {t("schedulesPage.field_timezone")}
                </label>
                <AppSelect
                  value={timezone}
                  onValueChange={setTimezone}
                  items={tzItems}
                  triggerClassName="w-full max-w-none border-border/80 dark:border-white/15 bg-background dark:bg-black/50"
                />
              </div>
            </div>

            {/* 3. Profilo Agente AI */}
            {profiles.length > 0 && (
              <div>
                <ProfileSelectorDropdown
                  profiles={profiles}
                  value={profile}
                  onChange={setProfile}
                />
              </div>
            )}

            {/* 4. Istruzioni / Prompt */}
            <div className="space-y-2.5">
              <div className="flex items-center justify-between pb-1">
                <div className="flex items-center gap-2">
                  <Sparkles className="h-4 w-4 text-amber-500 dark:text-amber-400" />
                  <span className="text-xs font-semibold uppercase tracking-wide text-foreground">
                    {t("schedulesPage.field_prompt")}
                  </span>
                </div>
                <span className="text-[11px] text-muted-foreground font-medium">
                  {t("schedulesPage.prompt_templates")}
                </span>
              </div>

              {/* Template rapidi */}
              <div className="flex flex-wrap gap-1.5">
                {PROMPT_TEMPLATES.map((key) => (
                  <button
                    key={key}
                    type="button"
                    onClick={() => {
                      setPrompt(t(`schedulesPage.templates.${key}.prompt`));
                      if (!name.trim()) setName(t(`schedulesPage.templates.${key}.name`));
                    }}
                    className="rounded-full border border-border/80 dark:border-white/10 bg-background/90 dark:bg-zinc-800/80 px-3 py-1 text-xs font-medium text-muted-foreground transition hover:border-foreground/30 hover:bg-muted dark:hover:bg-zinc-700/60 hover:text-foreground cursor-pointer shadow-2xs"
                  >
                    {t(`schedulesPage.templates.${key}.name`)}
                  </button>
                ))}
              </div>

              <textarea
                id="schedule-prompt"
                value={prompt}
                onChange={(e) => setPrompt(e.target.value)}
                required
                rows={4}
                placeholder={t("schedulesPage.prompt_placeholder")}
                className="w-full rounded-2xl border border-border/80 dark:border-white/15 bg-background dark:bg-black/50 p-3.5 text-sm leading-relaxed text-foreground placeholder:text-muted-foreground/60 transition-all duration-200 outline-none resize-y hover:border-border dark:hover:border-white/25 focus:border-zinc-400 dark:focus:border-zinc-500 focus:ring-2 focus:ring-zinc-400/20 dark:focus:ring-zinc-400/20"
              />
            </div>

            {/* 6. Conversazione */}
            <fieldset className="space-y-2 rounded-2xl border border-border/80 dark:border-white/10 bg-card/90 dark:bg-zinc-900/70 p-4 shadow-xs">
              <legend className="flex items-center gap-1.5 px-1 text-xs font-semibold uppercase tracking-wide text-muted-foreground">
                <MessageSquare className="h-3.5 w-3.5 text-muted-foreground dark:text-zinc-400" />
                <span>{t("schedulesPage.session_legend")}</span>
              </legend>
              <ComposerOptionRow
                label={t("schedulesPage.session_fixed")}
                description={t("schedulesPage.session_fixed_desc")}
                selected={sessionMode === "fixed"}
                onClick={() => setSessionMode("fixed")}
              />
              <ComposerOptionRow
                label={t("schedulesPage.session_new")}
                description={t("schedulesPage.session_new_desc")}
                selected={sessionMode === "new"}
                onClick={() => setSessionMode("new")}
              />
            </fieldset>

            {/* Messaggio di Errore */}
            {error ? (
              <div className="rounded-2xl border border-red-500/30 bg-red-500/10 px-4 py-3 text-xs font-semibold text-red-500">
                {error}
              </div>
            ) : null}

          </div>

          {/* Footer Fisso */}
          <div className="border-t border-border/70 dark:border-white/10 p-4 sm:px-6 bg-muted/25 dark:bg-zinc-900/60 flex items-center justify-end gap-3 shrink-0">
            <button
              type="button"
              onClick={onClose}
              className="rounded-xl border border-border/80 dark:border-white/15 bg-background dark:bg-zinc-800/80 px-4 py-2 text-xs font-semibold text-foreground hover:bg-muted dark:hover:bg-zinc-700/80 transition cursor-pointer"
            >
              {t("schedulesPage.cancel")}
            </button>
            <button
              type="submit"
              disabled={saving}
              className="rounded-xl bg-zinc-900 text-white dark:bg-zinc-100 dark:text-zinc-900 font-semibold px-5 py-2 text-xs shadow-sm hover:bg-zinc-800 dark:hover:bg-white transition cursor-pointer disabled:opacity-50"
            >
              {saving
                ? t("schedulesPage.saving")
                : mode === "create"
                  ? t("schedulesPage.create")
                  : t("schedulesPage.save")}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}

/**
 * ScheduleJobRuns: Displays recent job executions.
 * By default, only the single latest execution is shown.
 * A button allows expanding to view up to the last 8 executions.
 */
export function ScheduleJobRuns({
  jobId,
  userId,
  token,
  expanded: controlledExpanded,
  onToggleExpand,
}: {
  jobId: string;
  userId: string;
  token: string | null;
  expanded?: boolean;
  onToggleExpand?: () => void;
}) {
  const t = useT();
  const [runs, setRuns] = useState<ScheduledRunRow[]>([]);
  const [loading, setLoading] = useState(true);
  const [localExpanded, setLocalExpanded] = useState(false);
  const isExpanded = controlledExpanded !== undefined ? controlledExpanded : localExpanded;
  const toggleExpanded = onToggleExpand ?? (() => setLocalExpanded((v) => !v));

  const loadRuns = useCallback(async () => {
    try {
      const rows = await listCronJobRuns(userId, jobId, token);
      setRuns(rows.slice(0, 8));
    } catch {
      setRuns([]);
    } finally {
      setLoading(false);
    }
  }, [userId, jobId, token]);

  useEffect(() => {
    setLoading(true);
    void loadRuns();
  }, [loadRuns]);

  useEffect(() => {
    if (!runs.some((r) => r.status === "running")) return;
    const timer = setInterval(() => void loadRuns(), 2000);
    return () => clearInterval(timer);
  }, [runs, loadRuns]);

  function renderRunItem(run: ScheduledRunRow) {
    const chatId = run.conversation_id || run.session_id;
    const when = run.started_at ? new Date(run.started_at).toLocaleString() : "";
    const statusClass =
      run.status === "success"
        ? "bg-emerald-500/15 text-emerald-700 dark:text-emerald-400"
        : run.status === "error"
          ? "bg-destructive/15 text-destructive"
          : run.status === "running"
            ? "bg-amber-500/15 text-amber-700 dark:text-amber-300"
            : "bg-muted text-muted-foreground";

    return (
      <div
        key={run.run_id}
        className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-border/50 bg-card p-2.5 text-xs shadow-2xs"
      >
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className={cn("px-2 py-0.5 rounded-full text-[10px] font-bold uppercase", statusClass)}>
              {run.status === "success" ? "Completata" : run.status === "error" ? "Errore" : run.status}
            </span>
            <span className="text-muted-foreground text-[11px]">{when}</span>
          </div>
          {run.error_message ? (
            <p className="mt-1 line-clamp-2 text-[11px] text-destructive leading-relaxed">
              {run.error_message}
            </p>
          ) : null}
          {run.assistant_preview && !run.error_message ? (
            <p className="mt-1 line-clamp-1 text-[11px] text-muted-foreground leading-relaxed">
              {run.assistant_preview}
            </p>
          ) : null}
        </div>
        {chatId ? (
          <Link
            href={`/c/${chatId}`}
            className="shrink-0 rounded-lg border border-border/80 dark:border-white/10 bg-background dark:bg-zinc-800/80 px-2.5 py-1 text-[11px] font-semibold text-foreground dark:text-zinc-200 hover:text-sky-600 dark:hover:text-sky-400 hover:border-sky-500/30 transition shadow-2xs"
          >
            {t("schedulesPage.open_run_chat")}
          </Link>
        ) : null}
      </div>
    );
  }

  return (
    <div className="border-t border-border/50 bg-muted/20 px-4 py-3 sm:px-5">
      <div className="flex items-center justify-between gap-2 mb-2">
        <p className="text-[11px] font-bold uppercase tracking-wider text-muted-foreground">
          {t("schedulesPage.recent_runs")}
        </p>
        {runs.length > 1 && (
          <button
            type="button"
            onClick={toggleExpanded}
            className="inline-flex items-center gap-1 text-[11px] font-semibold text-sky-600 dark:text-sky-400 hover:underline cursor-pointer"
          >
            {isExpanded ? (
              <>
                <ChevronUp className="h-3 w-3" />
                <span>Mostra solo ultima</span>
              </>
            ) : (
              <>
                <ChevronDown className="h-3 w-3" />
                <span>Altre esecuzioni</span>
              </>
            )}
          </button>
        )}
      </div>

      {loading ? (
        <p className="text-xs text-muted-foreground">{t("schedulesPage.runs_loading")}</p>
      ) : runs.length === 0 ? (
        <p className="text-xs text-muted-foreground italic">{t("schedulesPage.runs_empty")}</p>
      ) : (
        <div className="space-y-1.5">
          {/* Mostra sempre l'ultima esecuzione */}
          {renderRunItem(runs[0])}

          {/* Se espanso, mostra le altre fino a 8 */}
          {isExpanded && runs.length > 1 && (
            <div className="space-y-1.5 pt-1 animate-in fade-in duration-200">
              {runs.slice(1, 8).map(renderRunItem)}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
