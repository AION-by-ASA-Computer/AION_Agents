"use client";

import { useCallback, useEffect, useState } from "react";
import { Loader2, Save } from "lucide-react";
import { apiBase } from "@/lib/api";
import { apiFetch } from "@/lib/api/headers";
import { useT } from "@/lib/i18n/use-t";
import { inputCls, solidBtn } from "@/components/ui/classes";
import { readApiError, type DatasetLimits } from "./types";

const FLOAT_FIELDS = ["score_threshold"] as const;
const RETRIEVAL_INT_FIELDS = ["candidates_per_query", "results_top_k"] as const;
const LIMIT_INT_FIELDS = [
  "max_file_mb",
  "max_documents_per_dataset",
  "max_dataset_mb",
  "max_pages_per_document",
  "max_archive_files",
  "max_archive_unpacked_mb",
  "parse_concurrency",
] as const;
const ALL_FIELDS = [...FLOAT_FIELDS, ...RETRIEVAL_INT_FIELDS, ...LIMIT_INT_FIELDS] as const;
type LimitField = (typeof ALL_FIELDS)[number];

const k = "admin_datasets.limits";

/**
 * Tenant-wide dataset limits and retrieval defaults (`GET/PUT /admin/dataset-settings`).
 *
 * These replace the old document limits of the Projects settings: they apply
 * to library and project datasets alike. Document limits live under the
 * `settings` admin permission, not `datasets`, so the tab is only shown to
 * admins who hold it.
 */
export function DatasetLimitsPanel({
  canWrite,
  show,
}: {
  canWrite: boolean;
  show: (message: string, variant?: "success" | "error") => void;
}) {
  const t = useT();
  const [limits, setLimits] = useState<DatasetLimits | null>(null);
  const [draft, setDraft] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const res = await apiFetch(`${apiBase()}/admin/dataset-settings`);
      if (!res.ok) throw await readApiError(res);
      const data = (await res.json()) as DatasetLimits;
      setLimits(data);
      setDraft(Object.fromEntries(ALL_FIELDS.map((f) => [f, String(data[f])])));
      setLoadError(null);
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : String(err));
    }
  }, []);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- fetch on mount
    void load();
  }, [load]);

  const save = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!limits) return;
    const patch: Partial<Record<LimitField, number>> = {};
    for (const field of ALL_FIELDS) {
      const raw = (draft[field] ?? "").trim();
      const value = Number(raw);
      if (raw === "" || !Number.isFinite(value)) {
        show(t(`${k}.invalid`, { field: t(`${k}.${field}`) }), "error");
        return;
      }
      if (field === "score_threshold") {
        if (value < 0 || value > 1) {
          show(t(`${k}.invalid`, { field: t(`${k}.${field}`) }), "error");
          return;
        }
      } else {
        if (!Number.isInteger(value) || value < 1) {
          show(t(`${k}.invalid`, { field: t(`${k}.${field}`) }), "error");
          return;
        }
        if (field === "parse_concurrency" && value > 16) {
          show(t(`${k}.invalid`, { field: t(`${k}.${field}`) }), "error");
          return;
        }
        if (field === "results_top_k" && value > 100) {
          show(t(`${k}.invalid`, { field: t(`${k}.${field}`) }), "error");
          return;
        }
        if (field === "candidates_per_query" && value > 200) {
          show(t(`${k}.invalid`, { field: t(`${k}.${field}`) }), "error");
          return;
        }
      }
      if (value !== limits[field]) patch[field] = value;
    }
    if (Object.keys(patch).length === 0) return;
    setSaving(true);
    try {
      const res = await apiFetch(`${apiBase()}/admin/dataset-settings`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(patch),
      });
      if (!res.ok) throw await readApiError(res);
      show(t(`${k}.saved`));
      await load();
    } catch (err) {
      show(t(`${k}.save_error`, { error: err instanceof Error ? err.message : String(err) }), "error");
    } finally {
      setSaving(false);
    }
  };

  if (loadError) {
    return (
      <div className="rounded-2xl border border-destructive/30 bg-destructive/10 px-4 py-3 text-sm text-destructive" role="alert">
        {t(`${k}.load_error`, { error: loadError })}
      </div>
    );
  }
  if (!limits) {
    return (
      <div className="flex items-center justify-center gap-2 py-12 text-sm text-muted-foreground" role="status">
        <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
        {t("admin_datasets.loading")}
      </div>
    );
  }

  const renderField = (field: LimitField, step: string) => (
    <label key={field} className="flex flex-col gap-1.5">
      <span className="text-sm font-medium">{t(`${k}.${field}`)}</span>
      <input
        type="number"
        min={0}
        max={field === "score_threshold" ? 1 : undefined}
        step={step}
        disabled={!canWrite}
        value={draft[field] ?? ""}
        onChange={(e) => setDraft((d) => ({ ...d, [field]: e.target.value }))}
        className={inputCls}
      />
      <span className="text-xs text-muted-foreground">{t(`${k}.${field}_hint`)}</span>
    </label>
  );

  return (
    <form onSubmit={(e) => void save(e)} className="flex max-w-4xl flex-col gap-5 rounded-3xl border border-border/70 bg-card p-6">
      <div>
        <h2 className="text-lg font-semibold tracking-[-0.015em]">{t(`${k}.title`)}</h2>
        <p className="mt-1 text-sm text-muted-foreground">{t(`${k}.hint`)}</p>
      </div>
      <section className="flex flex-col gap-3">
        <h3 className="text-sm font-semibold">{t(`${k}.group_search`)}</h3>
        <div className="grid gap-4 sm:grid-cols-3">
          {FLOAT_FIELDS.map((f) => renderField(f, "0.01"))}
          {RETRIEVAL_INT_FIELDS.map((f) => renderField(f, "1"))}
        </div>
      </section>
      <section className="flex flex-col gap-3 border-t border-border/60 pt-5">
        <h3 className="text-sm font-semibold">{t(`${k}.group_limits`)}</h3>
        <div className="grid gap-4 sm:grid-cols-2">
          {LIMIT_INT_FIELDS.map((f) => renderField(f, "1"))}
        </div>
      </section>
      {canWrite && (
        <div className="flex justify-end">
          <button type="submit" disabled={saving} className={solidBtn}>
            {saving ? <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden /> : <Save className="h-3.5 w-3.5" aria-hidden />}
            {t(`${k}.save`)}
          </button>
        </div>
      )}
    </form>
  );
}
