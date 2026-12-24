"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { ArchiveRestore, Cloud, HardDrive, Loader2, Play, RefreshCw, Save, ShieldCheck } from "lucide-react";
import { apiFetch } from "@/lib/api/headers";
import { apiBase } from "@/lib/api";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";
import { getLocale } from "@/lib/i18n/i18n-store";
import { PageToast, type ToastState } from "@/components/PageToast";
import { outlineBtn, solidBtn } from "@/components/ui/classes";
import { useIsSuperadmin } from "@/lib/auth/admin-access";
import {
  Field,
  FieldGrid,
  Group,
  Note,
  SecretInput,
  SectionHead,
  SettingsReadOnly,
  Switch,
  TextInput,
} from "@/components/settings/ui";

const m = "admin_backup";
const POLL_MS = 5000;

type BackupConfig = {
  enabled: boolean;
  schedule_cron: string;
  timezone: string;
  keep_daily: number;
  keep_weekly: number;
  keep_monthly: number;
  include_sessions: boolean;
  destination: "local" | "s3";
  local_path: string;
  s3_endpoint_url: string;
  s3_bucket: string;
  s3_prefix: string;
  s3_region: string;
  s3_access_key_id: string;
  s3_secret_access_key_set: boolean;
  repo_password_set: boolean;
  restic_repository: string;
  configured: boolean;
  missing_fields: string[];
};

type Run = {
  status: string;
  triggered_by?: string;
  started_at?: string;
  finished_at?: string;
  duration_sec?: number;
  snapshot_id?: string;
  data_added?: number;
  error?: string;
  detail?: string;
  prune_error?: string;
  check_error?: string;
  warnings?: string[];
};

type StatusPayload = {
  config: BackupConfig;
  restic: { available: boolean; version: string | null };
  status: {
    state: string;
    running: boolean;
    last_run: Run | null;
    history: Run[];
    updated_at?: string | null;
  };
  next_run: string | null;
};

type Snapshot = {
  id: string;
  short_id: string;
  time: string;
  hostname?: string;
  paths?: string[];
  tags?: string[];
};

type Draft = {
  enabled: boolean;
  schedule_cron: string;
  timezone: string;
  keep_daily: string;
  keep_weekly: string;
  keep_monthly: string;
  include_sessions: boolean;
  destination: "local" | "s3";
  local_path: string;
  s3_endpoint_url: string;
  s3_bucket: string;
  s3_prefix: string;
  s3_region: string;
  s3_access_key_id: string;
  s3_secret_access_key: string;
  repo_password: string;
};

const toDraft = (c: BackupConfig): Draft => ({
  enabled: c.enabled,
  schedule_cron: c.schedule_cron,
  timezone: c.timezone,
  keep_daily: String(c.keep_daily),
  keep_weekly: String(c.keep_weekly),
  keep_monthly: String(c.keep_monthly),
  include_sessions: c.include_sessions,
  destination: c.destination,
  local_path: c.local_path,
  s3_endpoint_url: c.s3_endpoint_url,
  s3_bucket: c.s3_bucket,
  s3_prefix: c.s3_prefix,
  s3_region: c.s3_region,
  s3_access_key_id: c.s3_access_key_id,
  s3_secret_access_key: "",
  repo_password: "",
});

function formatBytes(n: number | undefined | null): string {
  if (typeof n !== "number" || !isFinite(n) || n < 0) return "—";
  if (n < 1024) return `${n} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let v = n / 1024;
  let i = 0;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i += 1;
  }
  return `${v.toFixed(v >= 10 ? 1 : 2)} ${units[i]}`;
}

function formatWhen(value: string | undefined | null, locale: string): string {
  if (!value) return "—";
  const d = new Date(value);
  if (isNaN(d.getTime())) return value;
  return new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeStyle: "short" }).format(d);
}

export default function BackupsPage() {
  const t = useT();
  const locale = getLocale();
  const canWrite = useIsSuperadmin();
  const [payload, setPayload] = useState<StatusPayload | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [snapshots, setSnapshots] = useState<Snapshot[]>([]);
  const [snapshotsError, setSnapshotsError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadFailed, setLoadFailed] = useState(false);
  const [saving, setSaving] = useState(false);
  const [starting, setStarting] = useState(false);
  const [toast, setToast] = useState<ToastState>(null);
  const wasRunning = useRef(false);

  const errorText = useCallback(
    (code: string | undefined, fallback: string) => {
      if (!code) return fallback;
      const key = `${m}.errors.${code}`;
      const msg = t(key);
      return msg === key ? `${fallback} (${code})` : msg;
    },
    [t],
  );

  const loadSnapshots = useCallback(async () => {
    try {
      const res = await apiFetch(`${apiBase()}/admin/backups/snapshots`);
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error(body?.detail?.code || String(res.status));
      }
      const data = await res.json();
      setSnapshots(Array.isArray(data.snapshots) ? data.snapshots : []);
      setSnapshotsError(null);
    } catch (e) {
      setSnapshotsError(e instanceof Error ? e.message : "error");
    }
  }, []);

  const loadStatus = useCallback(
    async (initDraft: boolean) => {
      try {
        const res = await apiFetch(`${apiBase()}/admin/backups`);
        if (!res.ok) throw new Error(String(res.status));
        const data = (await res.json()) as StatusPayload;
        setPayload(data);
        if (initDraft) setDraft(toDraft(data.config));
        setLoadFailed(false);
        const running = !!data.status?.running;
        if (wasRunning.current && !running) {
          const last = data.status?.last_run;
          if (last?.status === "success") {
            setToast({ message: t(`${m}.run_done`), variant: "success" });
            void loadSnapshots();
          } else if (last?.status === "error") {
            setToast({ message: errorText(last.error, t(`${m}.run_failed`)), variant: "error" });
          }
        }
        wasRunning.current = running;
      } catch {
        setLoadFailed(true);
      } finally {
        setLoading(false);
      }
    },
    [t, errorText, loadSnapshots],
  );

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- fetch on mount
    void loadStatus(true);
    void loadSnapshots();
  }, [loadStatus, loadSnapshots]);

  useEffect(() => {
    const id = setInterval(() => {
      void loadStatus(false);
    }, POLL_MS);
    return () => clearInterval(id);
  }, [loadStatus]);

  const patch = (p: Partial<Draft>) => setDraft((d) => (d ? { ...d, ...p } : d));

  const dirty =
    !!payload &&
    !!draft &&
    (draft.enabled !== payload.config.enabled ||
      draft.schedule_cron !== payload.config.schedule_cron ||
      draft.timezone !== payload.config.timezone ||
      draft.keep_daily !== String(payload.config.keep_daily) ||
      draft.keep_weekly !== String(payload.config.keep_weekly) ||
      draft.keep_monthly !== String(payload.config.keep_monthly) ||
      draft.include_sessions !== payload.config.include_sessions ||
      draft.destination !== payload.config.destination ||
      draft.local_path !== payload.config.local_path ||
      draft.s3_endpoint_url !== payload.config.s3_endpoint_url ||
      draft.s3_bucket !== payload.config.s3_bucket ||
      draft.s3_prefix !== payload.config.s3_prefix ||
      draft.s3_region !== payload.config.s3_region ||
      draft.s3_access_key_id !== payload.config.s3_access_key_id ||
      draft.s3_secret_access_key !== "" ||
      draft.repo_password !== "");

  const save = async () => {
    if (!draft) return;
    const daily = parseInt(draft.keep_daily, 10);
    const weekly = parseInt(draft.keep_weekly, 10);
    const monthly = parseInt(draft.keep_monthly, 10);
    if (!draft.schedule_cron.trim() || isNaN(daily) || isNaN(weekly) || isNaN(monthly)) {
      setToast({ message: t(`${m}.validation_failed`), variant: "error" });
      return;
    }
    setSaving(true);
    try {
      const body: Record<string, unknown> = {
        enabled: draft.enabled,
        schedule_cron: draft.schedule_cron.trim(),
        timezone: draft.timezone.trim() || "UTC",
        keep_daily: daily,
        keep_weekly: weekly,
        keep_monthly: monthly,
        include_sessions: draft.include_sessions,
        destination: draft.destination,
        local_path: draft.local_path.trim(),
        s3_endpoint_url: draft.s3_endpoint_url.trim(),
        s3_bucket: draft.s3_bucket.trim(),
        s3_prefix: draft.s3_prefix.trim(),
        s3_region: draft.s3_region.trim() || "us-east-1",
        s3_access_key_id: draft.s3_access_key_id.trim(),
        s3_secret_access_key: draft.s3_secret_access_key || null,
        repo_password: draft.repo_password || null,
      };
      const res = await apiFetch(`${apiBase()}/admin/backups/config`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        setToast({ message: errorText(data?.detail?.code, t(`${m}.save_failed`)), variant: "error" });
        return;
      }
      setPayload(data as StatusPayload);
      setDraft(toDraft((data as StatusPayload).config));
      setToast({ message: t(`${m}.saved`), variant: "success" });
      void loadSnapshots();
    } catch {
      setToast({ message: t(`${m}.save_failed`), variant: "error" });
    } finally {
      setSaving(false);
    }
  };

  const runNow = async () => {
    setStarting(true);
    try {
      const res = await apiFetch(`${apiBase()}/admin/backups/run`, { method: "POST" });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        setToast({ message: errorText(data?.detail?.code, t(`${m}.run_failed`)), variant: "error" });
        return;
      }
      setToast({ message: t(`${m}.run_accepted`), variant: "info" });
      wasRunning.current = true;
      void loadStatus(false);
    } catch {
      setToast({ message: t(`${m}.run_failed`), variant: "error" });
    } finally {
      setStarting(false);
    }
  };

  const config = payload?.config;
  const status = payload?.status;
  const last = status?.last_run || null;
  const running = !!status?.running;
  const stateTone =
    status?.state === "success" ? "text-success" : status?.state === "error" ? "text-destructive" : "text-muted-foreground";
  const stateLabel = running
    ? t(`${m}.state_running`)
    : status?.state === "success"
      ? t(`${m}.state_success`)
      : status?.state === "error"
        ? t(`${m}.state_error`)
        : t(`${m}.state_idle`);

  return (
    <div className="mx-auto flex max-w-[84rem] flex-col gap-6">
      <header className="flex flex-col gap-4 pt-2 sm:flex-row sm:items-end">
        <div className="min-w-0 flex-1">
          <h1 className="text-balance text-2xl font-semibold tracking-[-0.02em] sm:text-[28px]">{t(`${m}.title`)}</h1>
          <p className="mt-1 max-w-[70ch] text-sm text-muted-foreground">{t(`${m}.subtitle`)}</p>
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            className={outlineBtn}
            onClick={() => {
              void loadStatus(true);
              void loadSnapshots();
            }}
            disabled={loading}
          >
            <RefreshCw className={cn("h-3.5 w-3.5", loading && "animate-spin")} aria-hidden />
            {t(`${m}.refresh`)}
          </button>
        </div>
      </header>

      <PageToast toast={toast} onDismiss={() => setToast(null)} />

      {loadFailed && !payload ? (
        <div className="flex flex-col items-start gap-3 rounded-3xl border border-dashed border-border px-6 py-14">
          <p className="text-sm text-destructive" role="alert">
            {t(`${m}.load_failed`)}
          </p>
          <button type="button" className={outlineBtn} onClick={() => void loadStatus(true)}>
            {t(`${m}.retry`)}
          </button>
        </div>
      ) : loading && !payload ? (
        <div className="flex items-center gap-2 px-1 text-sm text-muted-foreground" role="status">
          <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
          {t(`${m}.loading`)}
        </div>
      ) : (
        <SettingsReadOnly readOnly={!canWrite}>
          {payload && !payload.restic.available && (
            <Note tone="warn">{t(`${m}.restic_missing`)}</Note>
          )}
          {config && !config.configured && (
            <Note tone="warn">{t(`${m}.not_configured`)}</Note>
          )}

          <Group
            title={t(`${m}.status.title`)}
            description={t(`${m}.status.description`)}
            action={
              <button
                type="button"
                className={solidBtn}
                onClick={() => void runNow()}
                disabled={!canWrite || !config?.configured || running || starting}
              >
                {running || starting ? (
                  <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
                ) : (
                  <Play className="h-4 w-4" aria-hidden />
                )}
                {t(`${m}.run_now`)}
              </button>
            }
          >
            <div className="grid gap-x-8 gap-y-4 px-5 py-5 md:grid-cols-[minmax(0,18rem)_minmax(0,1fr)]">
              <div>
                <p className={cn("text-sm font-semibold", stateTone)}>{stateLabel}</p>
                <p className="mt-1 text-xs text-muted-foreground">
                  {t(`${m}.status.restic`, { version: payload?.restic.version || t(`${m}.na`) })}
                </p>
              </div>
              <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-6 gap-y-2 text-sm">
                <dt className="text-muted-foreground">{t(`${m}.status.next_run`)}</dt>
                <dd className="text-right font-medium">{config?.enabled ? formatWhen(payload?.next_run, locale) : t(`${m}.disabled`)}</dd>
                <dt className="text-muted-foreground">{t(`${m}.status.last_run`)}</dt>
                <dd className="text-right font-medium">
                  {last?.finished_at || last?.started_at ? formatWhen(last.finished_at || last.started_at, locale) : t(`${m}.status.never`)}
                </dd>
                {last?.snapshot_id && (
                  <>
                    <dt className="text-muted-foreground">{t(`${m}.status.snapshot`)}</dt>
                    <dd className="break-all text-right font-mono text-xs">{last.snapshot_id}</dd>
                  </>
                )}
                {typeof last?.duration_sec === "number" && (
                  <>
                    <dt className="text-muted-foreground">{t(`${m}.status.duration`)}</dt>
                    <dd className="text-right font-medium tabular-nums">{last.duration_sec.toFixed(1)} s</dd>
                  </>
                )}
                {typeof last?.data_added === "number" && (
                  <>
                    <dt className="text-muted-foreground">{t(`${m}.status.size_added`)}</dt>
                    <dd className="text-right font-medium tabular-nums">{formatBytes(last.data_added)}</dd>
                  </>
                )}
                {last?.triggered_by && (
                  <>
                    <dt className="text-muted-foreground">{t(`${m}.status.triggered_by`)}</dt>
                    <dd className="text-right font-medium">{last.triggered_by}</dd>
                  </>
                )}
                {last?.status === "error" && (
                  <>
                    <dt className="text-muted-foreground">{t(`${m}.status.error`)}</dt>
                    <dd className="break-words text-right text-destructive">
                      {errorText(last.error, t(`${m}.run_failed`))}
                      {last.detail ? ` — ${last.detail}` : ""}
                    </dd>
                  </>
                )}
                {last?.prune_error && (
                  <>
                    <dt className="text-muted-foreground">{t(`${m}.status.prune`)}</dt>
                    <dd className="text-right text-warning">{last.prune_error}</dd>
                  </>
                )}
                {last?.check_error && (
                  <>
                    <dt className="text-muted-foreground">{t(`${m}.status.check`)}</dt>
                    <dd className="text-right text-warning">{last.check_error}</dd>
                  </>
                )}
                {config?.restic_repository && (
                  <>
                    <dt className="text-muted-foreground">{t(`${m}.status.repository`)}</dt>
                    <dd className="break-all text-right font-mono text-xs">{config.restic_repository}</dd>
                  </>
                )}
              </dl>
            </div>
          </Group>

          {draft && (
            <>
              <SectionHead title={t(`${m}.config.title`)} description={t(`${m}.config.description`)} />

              <Group
                title={t(`${m}.schedule.title`)}
                description={t(`${m}.schedule.description`)}
                action={
                  <div className="flex items-center gap-3">
                    <span className="text-sm text-muted-foreground" aria-hidden>
                      {t(draft.enabled ? `${m}.enabled` : `${m}.disabled`)}
                    </span>
                    <Switch checked={draft.enabled} onChange={(v) => patch({ enabled: v })} label={t(`${m}.schedule.enabled`)} />
                  </div>
                }
              >
                <FieldGrid>
                  <Field label={t(`${m}.schedule.cron`)} hint={t(`${m}.schedule.cron_hint`)} env="AION_BACKUP_SCHEDULE_CRON">
                    <TextInput value={draft.schedule_cron} onChange={(v) => patch({ schedule_cron: v })} placeholder="0 2 * * *" mono />
                  </Field>
                  <Field label={t(`${m}.schedule.timezone`)} hint={t(`${m}.schedule.timezone_hint`)} env="AION_BACKUP_TIMEZONE">
                    <TextInput value={draft.timezone} onChange={(v) => patch({ timezone: v })} placeholder="UTC" mono />
                  </Field>
                  <Field label={t(`${m}.schedule.keep_daily`)} env="AION_BACKUP_KEEP_DAILY">
                    <TextInput value={draft.keep_daily} onChange={(v) => patch({ keep_daily: v })} type="number" inputMode="numeric" mono />
                  </Field>
                  <Field label={t(`${m}.schedule.keep_weekly`)} env="AION_BACKUP_KEEP_WEEKLY">
                    <TextInput value={draft.keep_weekly} onChange={(v) => patch({ keep_weekly: v })} type="number" inputMode="numeric" mono />
                  </Field>
                  <Field label={t(`${m}.schedule.keep_monthly`)} env="AION_BACKUP_KEEP_MONTHLY">
                    <TextInput value={draft.keep_monthly} onChange={(v) => patch({ keep_monthly: v })} type="number" inputMode="numeric" mono />
                  </Field>
                </FieldGrid>
              </Group>

              <Group title={t(`${m}.content.title`)} description={t(`${m}.content.description`)}>
                <div className="flex items-center gap-4 px-5 py-3.5">
                  <div className="min-w-0 flex-1">
                    <p className="text-sm font-medium">{t(`${m}.content.include_sessions`)}</p>
                    <p className="mt-0.5 text-xs text-muted-foreground">{t(`${m}.content.include_sessions_hint`)}</p>
                  </div>
                  <Switch
                    checked={draft.include_sessions}
                    onChange={(v) => patch({ include_sessions: v })}
                    label={t(`${m}.content.include_sessions`)}
                  />
                </div>
              </Group>

              <Group title={t(`${m}.destination.title`)} description={t(`${m}.destination.description`)}>
                <div className="px-5 py-5">
                  <div className="mb-4 flex flex-wrap gap-3">
                    {(["local", "s3"] as const).map((kind) => (
                      <button
                        key={kind}
                        type="button"
                        onClick={() => patch({ destination: kind })}
                        disabled={!canWrite}
                        className={cn(
                          "focus-ring inline-flex items-center gap-2 rounded-xl border px-4 py-2.5 text-sm font-medium transition-colors",
                          draft.destination === kind
                            ? "border-foreground/50 bg-secondary text-foreground"
                            : "border-border bg-background text-muted-foreground hover:bg-secondary/60",
                        )}
                      >
                        {kind === "s3" ? <Cloud className="h-4 w-4" aria-hidden /> : <HardDrive className="h-4 w-4" aria-hidden />}
                        {t(kind === "s3" ? `${m}.destination.s3` : `${m}.destination.local`)}
                      </button>
                    ))}
                  </div>
                  {draft.destination === "local" ? (
                    <FieldGrid>
                      <Field label={t(`${m}.destination.local_path`)} hint={t(`${m}.destination.local_path_hint`)} env="AION_BACKUP_LOCAL_PATH">
                        <TextInput value={draft.local_path} onChange={(v) => patch({ local_path: v })} placeholder="/app/data/_backups/restic" mono />
                      </Field>
                    </FieldGrid>
                  ) : (
                    <FieldGrid>
                      <Field label={t(`${m}.destination.s3_endpoint`)} hint={t(`${m}.destination.s3_endpoint_hint`)} env="AION_BACKUP_S3_ENDPOINT_URL">
                        <TextInput value={draft.s3_endpoint_url} onChange={(v) => patch({ s3_endpoint_url: v })} placeholder="https://s3.eu-central-1.amazonaws.com" mono />
                      </Field>
                      <Field label={t(`${m}.destination.s3_bucket`)} env="AION_BACKUP_S3_BUCKET">
                        <TextInput value={draft.s3_bucket} onChange={(v) => patch({ s3_bucket: v })} placeholder="my-backups-bucket" mono />
                      </Field>
                      <Field label={t(`${m}.destination.s3_prefix`)} env="AION_BACKUP_S3_PREFIX">
                        <TextInput value={draft.s3_prefix} onChange={(v) => patch({ s3_prefix: v })} placeholder="aion-agent" mono />
                      </Field>
                      <Field label={t(`${m}.destination.s3_region`)} env="AION_BACKUP_S3_REGION">
                        <TextInput value={draft.s3_region} onChange={(v) => patch({ s3_region: v })} placeholder="us-east-1" mono />
                      </Field>
                      <Field label={t(`${m}.destination.s3_access_key`)} env="AION_BACKUP_S3_ACCESS_KEY_ID">
                        <TextInput value={draft.s3_access_key_id} onChange={(v) => patch({ s3_access_key_id: v })} mono />
                      </Field>
                      <Field
                        label={t(`${m}.destination.s3_secret_key`)}
                        hint={config?.s3_secret_access_key_set ? t(`${m}.secret_saved`) : undefined}
                        env="AION_BACKUP_S3_SECRET_ACCESS_KEY"
                      >
                        <SecretInput
                          value={draft.s3_secret_access_key}
                          onChange={(v) => patch({ s3_secret_access_key: v })}
                          placeholder={config?.s3_secret_access_key_set ? t(`${m}.keep_secret`) : ""}
                          showLabel={t(`${m}.show`)}
                          hideLabel={t(`${m}.hide`)}
                        />
                      </Field>
                    </FieldGrid>
                  )}
                </div>
              </Group>

              <Group title={t(`${m}.security.title`)} description={t(`${m}.security.description`)}>
                <FieldGrid>
                  <Field
                    label={t(`${m}.security.repo_password`)}
                    hint={t(`${m}.security.repo_password_hint`)}
                    env="AION_BACKUP_REPO_PASSWORD"
                    wide
                  >
                    <SecretInput
                      value={draft.repo_password}
                      onChange={(v) => patch({ repo_password: v })}
                      placeholder={config?.repo_password_set ? t(`${m}.keep_secret`) : ""}
                      showLabel={t(`${m}.show`)}
                      hideLabel={t(`${m}.hide`)}
                    />
                  </Field>
                </FieldGrid>
              </Group>

              <div className="flex items-center justify-between gap-3">
                <p className="text-xs text-muted-foreground">{config?.repo_password_set ? t(`${m}.security.password_set`) : t(`${m}.security.password_missing`)}</p>
                <button
                  type="button"
                  className={solidBtn}
                  onClick={() => void save()}
                  disabled={!canWrite || saving || !dirty}
                >
                  {saving ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden /> : <Save className="h-4 w-4" aria-hidden />}
                  {t(`${m}.save`)}
                </button>
              </div>
            </>
          )}

          <Group title={t(`${m}.snapshots.title`)} description={t(`${m}.snapshots.description`)}>
            {snapshotsError ? (
              <div className="px-5 py-5 text-sm text-destructive">{errorText(snapshotsError, t(`${m}.snapshots.load_failed`))}</div>
            ) : snapshots.length === 0 ? (
              <div className="px-5 py-5 text-sm text-muted-foreground">{t(`${m}.snapshots.empty`)}</div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead>
                    <tr className="border-b border-border text-left text-xs uppercase tracking-wide text-muted-foreground">
                      <th className="px-5 py-2.5 font-medium">{t(`${m}.snapshots.snapshot`)}</th>
                      <th className="px-5 py-2.5 font-medium">{t(`${m}.snapshots.when`)}</th>
                      <th className="px-5 py-2.5 font-medium">{t(`${m}.snapshots.host`)}</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border/40">
                    {snapshots.map((s) => (
                      <tr key={s.id}>
                        <td className="px-5 py-2.5 font-mono text-xs">{s.short_id}</td>
                        <td className="px-5 py-2.5 tabular-nums">{formatWhen(s.time, locale)}</td>
                        <td className="px-5 py-2.5 text-muted-foreground">{s.hostname || "—"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            <div className="flex items-start gap-2 border-t border-border/50 px-5 py-3 text-xs text-muted-foreground">
              <ArchiveRestore className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden />
              <span>{t(`${m}.snapshots.restore_hint`)}</span>
            </div>
          </Group>

          {payload && (
            <p className="flex items-center gap-2 px-1 text-xs text-muted-foreground">
              <ShieldCheck className="h-3.5 w-3.5" aria-hidden />
              {t(`${m}.encryption_note`)}
            </p>
          )}
        </SettingsReadOnly>
      )}
    </div>
  );
}
