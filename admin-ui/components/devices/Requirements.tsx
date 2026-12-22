"use client";

/**
 * What devices need before they work, each with the button that fixes it
 * (`GET /admin/devices/readiness`). Shown on the Devices page (everything) and
 * in an agent's Devices tab (only what its ports need).
 *
 * The transcription model is downloaded through the same endpoints as
 * Settings → Audio; Python libraries are never installed from here.
 */

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { CircleAlert, CircleCheck, CircleHelp, CircleX, Loader2 } from "lucide-react";
import { useT } from "@/lib/i18n/use-t";
import { outlineBtn } from "@/components/ui/classes";
import { adminCall, errorText, k, type Check } from "@/components/devices/shared";

const ICONS = {
  ok: [CircleCheck, "text-success"],
  missing: [CircleX, "text-destructive"],
  warning: [CircleAlert, "text-warning"],
  unknown: [CircleHelp, "text-muted-foreground"],
} as const;

/** The running download of `/admin/stt/local-models`. */
interface Download {
  model: string | null;
  state: "idle" | "running" | "done" | "error";
  progress: number | null;
}

const megabytes = (bytes?: number) => (bytes ? Math.round(bytes / 1_000_000) : "?");

export function Requirements({ agent, version, onChange }: { agent?: string; version: number; onChange: () => void }) {
  const t = useT();
  const [checks, setChecks] = useState<Check[] | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [download, setDownload] = useState<Download | null>(null);
  const query = agent ? `?agent=${encodeURIComponent(agent)}` : "";

  useEffect(() => {
    let cancelled = false;
    adminCall<{ items: Check[] }>(`/admin/devices/readiness${query}`).then((out) => {
      if (cancelled) return;
      if ("data" in out) setChecks(out.data.items);
    });
    return () => {
      cancelled = true;
    };
  }, [query, version]);

  // Follow a running model download until it ends, then check again.
  const downloading = download?.state === "running";
  useEffect(() => {
    if (!downloading) return;
    const timer = setInterval(async () => {
      const out = await adminCall<{ download: Download }>("/admin/stt/local-models");
      if (!("data" in out)) return;
      setDownload(out.data.download);
      if (out.data.download.state !== "running") onChange();
    }, 1500);
    return () => clearInterval(timer);
  }, [downloading, onChange]);

  const run = useCallback(
    async (path: string, method: string, body?: unknown) => {
      setBusy(true);
      setError("");
      const out = await adminCall<{ download?: Download }>(path, method, body);
      setBusy(false);
      if (!("data" in out)) return setError(errorText(t, out));
      if (out.data.download) setDownload(out.data.download);
      onChange();
    },
    // `t` changes identity on every render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [onChange],
  );

  const fix = (check: Check) => {
    const action = check.action;
    if (!action) return null;
    if (!action.allowed) return <span className="text-xs text-muted-foreground">{t(`${k}.checks.ask_admin`)}</span>;
    switch (action.kind) {
      case "enable_feature":
        return (
          <button type="button" className={outlineBtn} disabled={busy} onClick={() => void run("/admin/device-settings", "PUT", { enabled: true })}>
            {t(`${k}.checks.action.enable_feature`)}
          </button>
        );
      case "test_vision":
        return (
          <button type="button" className={outlineBtn} disabled={busy} onClick={() => void run(`/admin/devices/readiness/vision-test${query}`, "POST")}>
            {busy && <Loader2 className="h-4 w-4 animate-spin" aria-hidden />}
            {t(`${k}.checks.action.test_vision`)}
          </button>
        );
      case "download_stt_model":
        if (downloading) {
          const percent = Math.round((download?.progress ?? 0) * 100);
          return (
            <span className="flex items-center gap-2 text-xs text-muted-foreground">
              <progress className="h-2 w-32" max={100} value={percent} aria-label={t(`${k}.checks.downloading`)} />
              {percent}%
            </span>
          );
        }
        return (
          <button
            type="button"
            className={outlineBtn}
            disabled={busy}
            onClick={() => void run(`/admin/stt/local-models/${encodeURIComponent(action.model ?? "")}/download`, "POST")}
          >
            {t(`${k}.checks.action.download_stt_model`, { size: megabytes(action.size_bytes) })}
          </button>
        );
      case "install_dependency":
        return <code className="max-w-full break-all rounded-lg bg-secondary px-2 py-1 font-mono text-[13px]">{action.command}</code>;
      default:
        return (
          <Link
            href={action.kind === "configure_stt" || action.kind === "configure_tts" ? "/settings#stt" : "/devices"}
            className={outlineBtn}
          >
            {t(`${k}.checks.action.${action.kind}`)}
          </Link>
        );
    }
  };

  if (!checks) return null;
  return (
    <section className="mt-6 rounded-2xl border border-border bg-card p-4">
      <h2 className="text-base font-semibold">{t(`${k}.checks.title`)}</h2>
      {(error || download?.state === "error") && <p className="mt-1 text-sm text-destructive">{error || t(`${k}.checks.download_failed`)}</p>}
      <ul className="mt-2 divide-y divide-border/60">
        {checks.map((check) => {
          const [Icon, tone] = ICONS[check.status];
          return (
            <li key={check.id} className="flex flex-wrap items-center gap-3 py-2">
              <Icon className={`h-4 w-4 shrink-0 ${tone}`} aria-label={t(`${k}.checks.status.${check.status}`)} />
              <div className="min-w-0 flex-1 basis-48">
                <p className="text-sm">{t(`${k}.checks.id.${check.id}`)}</p>
                {check.detail && <p className="text-xs text-muted-foreground">{t(`${k}.checks.detail.${check.detail}`)}</p>}
                {check.capability === "microphone" && check.status === "missing" && <p className="text-xs text-muted-foreground">{t(`${k}.checks.other_engine`)}</p>}
              </div>
              {fix(check)}
            </li>
          );
        })}
      </ul>
    </section>
  );
}
