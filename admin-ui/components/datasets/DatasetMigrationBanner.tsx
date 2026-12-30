"use client";

import { AlertTriangle, Loader2, RotateCcw } from "lucide-react";
import { useT } from "@/lib/i18n/use-t";
import { cn } from "@/lib/cn";
import { outlineBtn } from "@/components/ui/classes";
import type { MigrationStatus } from "./types";

/**
 * Banner of the legacy documents migration (`GET /admin/dataset-migration`).
 *
 * Shown on the Dataset page while the migration is running or when it ended
 * with failures / missing sources / missing embedding configuration. The retry
 * button runs the idempotent migration again (`POST /admin/dataset-migration/retry`).
 */
export function DatasetMigrationBanner({
  status,
  busy,
  error,
  onRetry,
}: {
  status: MigrationStatus;
  busy: boolean;
  error?: string | null;
  onRetry: () => void;
}) {
  const t = useT();
  const hasProblem =
    !status.finished ||
    status.documents_failed > 0 ||
    status.documents_missing_source > 0 ||
    status.errors.length > 0 ||
    status.configuration_missing;
  if (!hasProblem) return null;

  const running = !status.finished;
  return (
    <section
      className={cn(
        "rounded-2xl border px-4 py-3.5 text-sm",
        running
          ? "border-primary/25 bg-primary/[0.06]"
          : "border-warning/30 bg-warning/[0.08]",
      )}
      role={running ? "status" : "alert"}
    >
      <div className="flex flex-wrap items-start gap-3">
        <span
          aria-hidden
          className={cn(
            "mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-xl",
            running ? "bg-primary/10 text-primary" : "bg-warning/15 text-warning",
          )}
        >
          {running ? <Loader2 className="h-4 w-4 animate-spin" /> : <AlertTriangle className="h-4 w-4" />}
        </span>
        <div className="min-w-0 flex-1">
          <p className="font-medium">{t(running ? "admin_datasets.migration.running_title" : "admin_datasets.migration.title")}</p>
          <p className="mt-1 text-muted-foreground">
            {t("admin_datasets.migration.summary", {
              migrated: status.documents_migrated,
              failed: status.documents_failed,
              missing: status.documents_missing_source,
              datasets: status.datasets,
            })}
          </p>
          {status.configuration_missing && (
            <p className="mt-1 text-warning">{t("admin_datasets.migration.configuration_missing")}</p>
          )}
          {status.errors.length > 0 && (
            <details className="mt-2">
              <summary className="cursor-pointer text-xs font-medium text-muted-foreground">
                {t("admin_datasets.migration.errors_title", { count: status.errors.length })}
              </summary>
              <ul className="mt-1.5 list-disc space-y-1 pl-5 text-xs text-muted-foreground">
                {status.errors.slice(-5).map((e, i) => (
                  // The API sends {key, code}; rendering the object itself crashed the page.
                  <li key={i} className="break-words">{typeof e === "string" ? e : `${e.code} (${e.key})`}</li>
                ))}
              </ul>
            </details>
          )}
          {error && <p className="mt-1.5 text-destructive">{error}</p>}
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <button type="button" className={outlineBtn} disabled={busy} onClick={onRetry}>
            {busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden /> : <RotateCcw className="h-3.5 w-3.5" aria-hidden />}
            {busy ? t("admin_datasets.migration.retrying") : t("admin_datasets.migration.retry")}
          </button>
        </div>
      </div>
    </section>
  );
}
