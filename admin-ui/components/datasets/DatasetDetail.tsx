"use client";

import { useCallback, useEffect, useState } from "react";
import { ArrowLeft, Database, Loader2, RotateCcw } from "lucide-react";
import { apiBase } from "@/lib/api";
import { apiFetch } from "@/lib/api/headers";
import { useT } from "@/lib/i18n/use-t";
import { cn } from "@/lib/cn";
import { ghostBtn, outlineBtn } from "@/components/ui/classes";
import { apiErrorMessage, formatBytes, readApiError, type Dataset, type DatasetsHealth } from "./types";
import { DatasetFilesTab } from "./DatasetFilesTab";
import { DatasetSearchTab } from "./DatasetSearchTab";
import { DatasetAgentsTab } from "./DatasetAgentsTab";
import { DatasetSettingsTab } from "./DatasetSettingsTab";

const k = "admin_datasets";

type DetailTab = "files" | "search" | "agents" | "settings";

/**
 * Detail view of one library dataset.
 *
 * Loads `GET /admin/datasets/{id}` (counters + active generation + generations
 * + limits) and polls it every 3 seconds while open so reindex generations and
 * document counters stay current; the Files tab polls its own list and jobs.
 * Each tab lives in its own component under `components/datasets/`.
 */
export function DatasetDetail({
  datasetId,
  canWrite,
  show,
  onBack,
  onDeleted,
}: {
  datasetId: string;
  canWrite: boolean;
  show: (message: string, variant?: "success" | "error" | "warning" | "info") => void;
  onBack: () => void;
  onDeleted: () => void;
}) {
  const t = useT();
  const [dataset, setDataset] = useState<Dataset | null>(null);
  const [health, setHealth] = useState<DatasetsHealth | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [tab, setTab] = useState<DetailTab>("files");

  const load = useCallback(
    async (initial = false) => {
      try {
        const res = await apiFetch(`${apiBase()}/admin/datasets/${encodeURIComponent(datasetId)}`);
        if (!res.ok) throw await readApiError(res);
        const data = (await res.json()) as Dataset;
        setDataset(data);
        setError(null);
      } catch (err) {
        if (initial) setError(apiErrorMessage(t, err));
      } finally {
        if (initial) setLoading(false);
      }
    },
    [datasetId, t],
  );

  const loadHealth = useCallback(async () => {
    try {
      const res = await apiFetch(`${apiBase()}/admin/datasets/health`);
      if (res.ok) setHealth((await res.json()) as DatasetsHealth);
    } catch {
      /* health is informative */
    }
  }, []);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- fetch on mount / dataset change
    void load(true);
    void loadHealth();
  }, [load, loadHealth]);

  // Poll detail every 3 seconds: generations, counters and linked agents refresh.
  useEffect(() => {
    const id = window.setInterval(() => void load(false), 3000);
    return () => window.clearInterval(id);
  }, [load]);

  const tabs: { id: DetailTab; label: string }[] = [
    { id: "files", label: t(`${k}.detail.tab_files`) },
    { id: "search", label: t(`${k}.detail.tab_search`) },
    { id: "agents", label: t(`${k}.detail.tab_agents`) },
    { id: "settings", label: t(`${k}.detail.tab_settings`) },
  ];

  if (loading) {
    return (
      <div className="flex items-center justify-center gap-2 py-16 text-sm text-muted-foreground" role="status">
        <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
        {t(`${k}.loading`)}
      </div>
    );
  }

  if (error || !dataset) {
    return (
      <div className="flex flex-col gap-4">
        <button type="button" className={cn(ghostBtn, "w-fit")} onClick={onBack}>
          <ArrowLeft className="h-4 w-4" aria-hidden />
          {t(`${k}.detail.back`)}
        </button>
        <div className="flex flex-col items-start gap-3 rounded-2xl border border-destructive/30 bg-destructive/10 px-4 py-4 text-sm text-destructive" role="alert">
          <p>{t(`${k}.load_error`, { error: error || "" })}</p>
          <button
            type="button"
            className={outlineBtn}
            onClick={() => {
              setLoading(true);
              void load(true);
            }}
          >
            <RotateCcw className="h-3.5 w-3.5" aria-hidden />
            {t(`${k}.retry`)}
          </button>
        </div>
      </div>
    );
  }

  const docCount = dataset.documents_count ?? 0;
  const gen = dataset.generation;

  return (
    <div className="flex flex-col gap-5">
      <header className="flex flex-col gap-3">
        <button type="button" className={cn(ghostBtn, "-ml-2 w-fit")} onClick={onBack}>
          <ArrowLeft className="h-4 w-4" aria-hidden />
          {t(`${k}.detail.back`)}
        </button>
        <div className="flex flex-wrap items-start gap-4">
          <span aria-hidden className="flex h-11 w-11 shrink-0 items-center justify-center rounded-2xl bg-secondary text-muted-foreground">
            <Database className="h-5 w-5" />
          </span>
          <div className="min-w-0 flex-1">
            <h1 className="text-balance text-2xl font-semibold tracking-[-0.02em]">{dataset.name}</h1>
            <p className="mt-0.5 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-xs text-muted-foreground">
              <span className="font-mono">{dataset.slug}</span>
              <span aria-hidden>·</span>
              <span>{t(`${k}.detail.counts`, { documents: docCount, size: formatBytes(dataset.size_bytes) })}</span>
              {gen && (
                <>
                  <span aria-hidden>·</span>
                  <span>
                    {t(`${k}.detail.active_generation`, {
                      gen: gen.generation,
                      provider: gen.provider,
                      model: gen.model,
                    })}
                  </span>
                </>
              )}
            </p>
            {dataset.description && (
              <p className="mt-1.5 max-w-[76ch] text-sm text-muted-foreground">{dataset.description}</p>
            )}
          </div>
        </div>
      </header>

      <div role="tablist" className="flex gap-1 border-b border-border">
        {tabs.map((x) => {
          const active = tab === x.id;
          return (
            <button
              key={x.id}
              type="button"
              role="tab"
              aria-selected={active}
              onClick={() => setTab(x.id)}
              className={cn(
                "focus-ring -mb-px border-b-2 px-3 pb-2.5 pt-1 text-sm font-medium transition-colors",
                active ? "border-foreground text-foreground" : "border-transparent text-muted-foreground hover:text-foreground",
              )}
            >
              {x.label}
            </button>
          );
        })}
      </div>

      <div role="tabpanel">
        {tab === "files" && (
          <DatasetFilesTab datasetId={datasetId} canWrite={canWrite} show={show} onChanged={() => void load(false)} />
        )}
        {tab === "search" && <DatasetSearchTab datasetId={datasetId} canWrite={canWrite} />}
        {tab === "agents" && (
          <DatasetAgentsTab dataset={dataset} canWrite={canWrite} show={show} onChanged={() => void load(false)} />
        )}
        {tab === "settings" && (
          <DatasetSettingsTab
            dataset={dataset}
            health={health}
            canWrite={canWrite}
            show={show}
            onChanged={() => void load(false)}
            onDeleted={onDeleted}
          />
        )}
      </div>
    </div>
  );
}
