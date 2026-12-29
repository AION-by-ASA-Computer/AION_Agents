"use client";

/**
 * Admin page "Dataset" (PLAN_datasets.md phase 3/5).
 *
 * Lists the tenant's library datasets (project datasets stay hidden in the
 * Projects page), creates and deletes them, shows index/model state and linked
 * agents, and hosts the tenant-wide dataset limits tab (`/admin/dataset-settings`).
 * Opening a dataset renders the detail view with Files, Search test, Agents and
 * Settings tabs (`components/datasets/DatasetDetail.tsx`).
 *
 * The page is governed by the `datasets` admin area; the limits tab needs the
 * `settings` area and is hidden otherwise. Legacy migration banner and backend
 * health (Qdrant, embedding, reranker) come from their own admin endpoints.
 */

import { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import {
  AlertTriangle,
  Database,
  Eye,
  Loader2,
  Plus,
  RotateCcw,
  Trash2,
} from "lucide-react";
import { apiBase } from "@/lib/api";
import { apiFetch } from "@/lib/api/headers";
import { useT } from "@/lib/i18n/use-t";
import { cn } from "@/lib/cn";
import { PageToast, type ToastState } from "@/components/PageToast";
import { Dialog } from "@/components/profiles/Dialog";
import { DeleteDialog, nameSlot } from "@/components/ui/ConfirmDialogs";
import { Select } from "@/components/ui/Select";
import { ghostBtn, inputCls, outlineBtn, solidBtn } from "@/components/ui/classes";
import { useAreaLevel, useCanWrite } from "@/lib/auth/admin-access";
import { DatasetDetail } from "@/components/datasets/DatasetDetail";
import { DatasetLimitsPanel } from "@/components/datasets/DatasetLimitsPanel";
import { DatasetMigrationBanner } from "@/components/datasets/DatasetMigrationBanner";
import {
  apiErrorMessage,
  formatBytes,
  readApiError,
  type Dataset,
  type DatasetsHealth,
  type MigrationStatus,
} from "@/components/datasets/types";

const k = "admin_datasets";

const LANGUAGES = ["it", "en", "de", "es", "fr"] as const;

type PageTab = "datasets" | "limits";

const LANG_LABEL: Record<string, string> = {
  it: "Italiano",
  en: "English",
  de: "Deutsch",
  es: "Español",
  fr: "Français",
};

/** Underlined tab strip of the page. */
function TabBar<V extends string>({
  value,
  onChange,
  tabs,
}: {
  value: V;
  onChange: (v: V) => void;
  tabs: { id: V; label: string }[];
}) {
  return (
    <div role="tablist" className="flex gap-1 border-b border-border">
      {tabs.map((tab) => {
        const active = tab.id === value;
        return (
          <button
            key={tab.id}
            type="button"
            role="tab"
            aria-selected={active}
            onClick={() => onChange(tab.id)}
            className={cn(
              "focus-ring -mb-px flex items-center gap-2 border-b-2 px-3 pb-2.5 pt-1 text-sm font-medium transition-colors",
              active ? "border-foreground text-foreground" : "border-transparent text-muted-foreground hover:text-foreground",
            )}
          >
            {tab.label}
          </button>
        );
      })}
    </div>
  );
}

export default function DatasetsPage() {
  const t = useT();
  const canWrite = useCanWrite("datasets");
  const settingsLevel = useAreaLevel("settings");
  const canWriteSettings = settingsLevel === "write";
  const showLimitsTab = settingsLevel !== null;

  const [toast, setToast] = useState<ToastState>(null);
  const show = useCallback((message: string, variant: "success" | "error" | "warning" | "info" = "success") => {
    setToast({ message, variant });
  }, []);

  const [tab, setTab] = useState<PageTab>("datasets");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [datasets, setDatasets] = useState<Dataset[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [health, setHealth] = useState<DatasetsHealth | null>(null);
  const [migration, setMigration] = useState<MigrationStatus | null>(null);
  const [migrationBusy, setMigrationBusy] = useState(false);
  const [migrationError, setMigrationError] = useState<string | null>(null);
  const [reindexAllBusy, setReindexAllBusy] = useState(false);

  // Create dialog state.
  const [creating, setCreating] = useState(false);
  const [busy, setBusy] = useState(false);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [language, setLanguage] = useState("it");
  const [chunkSize, setChunkSize] = useState("");
  const [chunkOverlap, setChunkOverlap] = useState("");
  const [usersCanDownload, setUsersCanDownload] = useState(true);
  const [showOriginalDocuments, setShowOriginalDocuments] = useState(true);

  // Delete dialog state.
  const [toDelete, setToDelete] = useState<Dataset | null>(null);

  // Deep link from the Projects settings note (`/datasets?tab=limits`).
  useEffect(() => {
    const read = () => {
      const params = new URLSearchParams(window.location.search);
      if (params.get("tab") === "limits" && showLimitsTab) setTab("limits");
    };
    read();
  }, [showLimitsTab]);

  const fetchDatasets = useCallback(async () => {
    try {
      const res = await apiFetch(`${apiBase()}/admin/datasets`);
      if (!res.ok) throw await readApiError(res);
      const data = (await res.json()) as Dataset[];
      setDatasets(Array.isArray(data) ? data : []);
      setError(null);
    } catch (err) {
      setError(apiErrorMessage(t, err));
    } finally {
      setLoading(false);
    }
  }, [t]);

  const fetchHealth = useCallback(async () => {
    try {
      const res = await apiFetch(`${apiBase()}/admin/datasets/health`);
      if (res.ok) setHealth((await res.json()) as DatasetsHealth);
    } catch {
      /* health is informative */
    }
  }, []);

  const fetchMigration = useCallback(async () => {
    try {
      const res = await apiFetch(`${apiBase()}/admin/dataset-migration`);
      if (res.ok) setMigration((await res.json()) as MigrationStatus);
    } catch {
      /* migration banner is informative */
    }
  }, []);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- fetch on mount
    void fetchDatasets();
    void fetchHealth();
    void fetchMigration();
  }, [fetchDatasets, fetchHealth, fetchMigration]);

  // Poll migration while legacy documents are still being copied.
  useEffect(() => {
    if (!migration || migration.finished) return;
    const id = window.setInterval(() => void fetchMigration(), 5000);
    return () => window.clearInterval(id);
  }, [migration, fetchMigration]);

  const retryMigration = async () => {
    setMigrationBusy(true);
    setMigrationError(null);
    try {
      const res = await apiFetch(`${apiBase()}/admin/dataset-migration/retry`, { method: "POST" });
      if (!res.ok) throw await readApiError(res);
      setMigration((await res.json()) as MigrationStatus);
      show(t(`${k}.migration.retried`), "success");
      void fetchDatasets();
    } catch (err) {
      setMigrationError(apiErrorMessage(t, err));
      show(apiErrorMessage(t, err), "error");
    } finally {
      setMigrationBusy(false);
    }
  };

  const reindexAll = async () => {
    setReindexAllBusy(true);
    try {
      const res = await apiFetch(`${apiBase()}/admin/datasets/reindex-all`, {
        method: "POST",
      });
      if (!res.ok) throw await readApiError(res);
      const data = (await res.json()) as { started?: string[]; skipped?: unknown[] };
      show(
        t(`${k}.reindex_all_done`, {
          started: data.started?.length ?? 0,
          skipped: data.skipped?.length ?? 0,
        }),
        (data.started?.length ?? 0) > 0 ? "success" : "info",
      );
      await fetchDatasets();
    } catch (err) {
      show(apiErrorMessage(t, err), "error");
    } finally {
      setReindexAllBusy(false);
    }
  };

  const openCreate = () => {
    setName("");
    setDescription("");
    setLanguage("it");
    setChunkSize("");
    setChunkOverlap("");
    setUsersCanDownload(true);
    setShowOriginalDocuments(true);
    setCreating(true);
  };

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    const cleanName = name.trim();
    if (!cleanName) return;
    const cs = chunkSize.trim() ? Number(chunkSize) : null;
    const co = chunkOverlap.trim() ? Number(chunkOverlap) : null;
    if (cs !== null && (!Number.isInteger(cs) || cs < 16 || cs > 4000)) {
      show(t(`${k}.create.invalid_chunk`), "error");
      return;
    }
    if (co !== null && (!Number.isInteger(co) || co < 0 || co > 2000)) {
      show(t(`${k}.create.invalid_chunk`), "error");
      return;
    }
    setBusy(true);
    try {
      const res = await apiFetch(`${apiBase()}/admin/datasets`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: cleanName,
          description: description.trim() || null,
          language,
          chunk_size: cs,
          chunk_overlap: co,
          users_can_download: usersCanDownload,
          show_original_documents: showOriginalDocuments,
        }),
      });
      if (!res.ok) throw await readApiError(res);
      const ds = (await res.json()) as Dataset;
      show(t(`${k}.create.created`, { name: ds.name }));
      setCreating(false);
      await fetchDatasets();
      setSelectedId(ds.id);
    } catch (err) {
      show(apiErrorMessage(t, err), "error");
    } finally {
      setBusy(false);
    }
  };

  const handleDelete = async () => {
    if (!toDelete) return;
    setBusy(true);
    try {
      const res = await apiFetch(`${apiBase()}/admin/datasets/${encodeURIComponent(toDelete.id)}`, { method: "DELETE" });
      if (!res.ok) throw await readApiError(res);
      show(t(`${k}.deleted`, { name: toDelete.name }));
      setToDelete(null);
      if (selectedId === toDelete.id) setSelectedId(null);
      await fetchDatasets();
    } catch (err) {
      show(apiErrorMessage(t, err), "error");
    } finally {
      setBusy(false);
    }
  };

  const healthPills = useMemo(() => {
    if (!health) return [];
    const pills: { label: string; tone: "ok" | "warn" | "err" }[] = [];
    pills.push({
      label: health.qdrant.ok ? t(`${k}.health.qdrant_ok`) : t(`${k}.health.qdrant_error`, { error: health.qdrant.error || "—" }),
      tone: health.qdrant.ok ? "ok" : "err",
    });
    pills.push({
      label: health.embedding.builtin
        ? t(`${k}.health.embedding_builtin`, { model: health.embedding.model })
        : t(`${k}.health.embedding_external`, { provider: health.embedding.provider, model: health.embedding.model }),
      tone: "ok",
    });
    pills.push({
      label: health.reranker.configured ? t(`${k}.health.reranker_on`) : t(`${k}.health.reranker_off`),
      tone: health.reranker.configured ? "ok" : "warn",
    });
    return pills;
  }, [health, t]);

  return (
    <div className="mx-auto flex max-w-[84rem] flex-col gap-6">
      <PageToast toast={toast} onDismiss={() => setToast(null)} />

      {migration && (
        <DatasetMigrationBanner
          status={migration}
          busy={migrationBusy}
          error={migrationError}
          onRetry={() => void retryMigration()}
        />
      )}

      {selectedId ? (
        <DatasetDetail
          datasetId={selectedId}
          canWrite={canWrite}
          show={show}
          onBack={() => {
            setSelectedId(null);
            void fetchDatasets();
          }}
          onDeleted={() => {
            setSelectedId(null);
            void fetchDatasets();
          }}
        />
      ) : (
        <>
          <header className="flex flex-col gap-4 pt-2 sm:flex-row sm:items-end">
            <div className="min-w-0 flex-1">
              <h1 className="text-balance text-2xl font-semibold tracking-[-0.02em] sm:text-[28px]">{t(`${k}.title`)}</h1>
              <p className="mt-1 max-w-[68ch] text-sm text-muted-foreground">{t(`${k}.subtitle`)}</p>
            </div>
            {canWrite && tab === "datasets" && (
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  className={outlineBtn}
                  disabled={reindexAllBusy}
                  onClick={() => void reindexAll()}
                >
                  {reindexAllBusy ? (
                    <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
                  ) : (
                    <RotateCcw className="h-4 w-4" aria-hidden />
                  )}
                  {t(`${k}.reindex_all`)}
                </button>
                <button type="button" className={solidBtn} onClick={openCreate}>
                  <Plus className="h-4 w-4" aria-hidden />
                  {t(`${k}.new`)}
                </button>
              </div>
            )}
          </header>

          {health && !health.datasets_enabled && (
            <div className="flex items-start gap-3 rounded-2xl border border-warning/30 bg-warning/[0.08] px-4 py-3 text-sm" role="alert">
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-warning" aria-hidden />
              <span>{t(`${k}.health.disabled`)}</span>
            </div>
          )}

          {healthPills.length > 0 && (
            <div className="flex flex-wrap items-center gap-2" aria-label={t(`${k}.health.aria`)}>
              {healthPills.map((p, i) => (
                <span
                  key={i}
                  className={cn(
                    "inline-flex max-w-full items-center gap-1.5 truncate rounded-full px-2.5 py-1 text-xs font-medium ring-1 ring-inset",
                    p.tone === "ok" && "bg-success/10 text-success ring-success/25",
                    p.tone === "warn" && "bg-warning/10 text-warning ring-warning/30",
                    p.tone === "err" && "bg-destructive/10 text-destructive ring-destructive/25",
                  )}
                >
                  {p.label}
                </span>
              ))}
            </div>
          )}

          {showLimitsTab && (
            <TabBar
              value={tab}
              onChange={setTab}
              tabs={[
                { id: "datasets", label: t(`${k}.tabs.datasets`) },
                { id: "limits", label: t(`${k}.tabs.limits`) },
              ]}
            />
          )}

          {tab === "limits" ? (
            <DatasetLimitsPanel canWrite={canWriteSettings} show={show} />
          ) : loading ? (
            <div className="flex items-center justify-center gap-2 py-12 text-sm text-muted-foreground" role="status">
              <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
              {t(`${k}.loading`)}
            </div>
          ) : error ? (
            <div className="flex flex-col items-start gap-3 rounded-2xl border border-destructive/30 bg-destructive/10 px-4 py-4 text-sm text-destructive" role="alert">
              <p>{t(`${k}.load_error`, { error })}</p>
              <button
                type="button"
                className={outlineBtn}
                onClick={() => {
                  setLoading(true);
                  void fetchDatasets();
                }}
              >
                <RotateCcw className="h-3.5 w-3.5" aria-hidden />
                {t(`${k}.retry`)}
              </button>
            </div>
          ) : datasets.length === 0 ? (
            <div className="flex flex-col items-center rounded-3xl border border-dashed border-border px-6 py-20 text-center">
              <Database className="mb-4 h-8 w-8 text-muted-foreground" strokeWidth={1.5} aria-hidden />
              <h2 className="text-lg font-semibold tracking-[-0.015em]">{t(`${k}.empty.title`)}</h2>
              <p className="mt-1.5 max-w-[48ch] text-sm text-muted-foreground">{t(`${k}.empty.body`)}</p>
              {canWrite && (
                <button type="button" className={cn(solidBtn, "mt-5")} onClick={openCreate}>
                  <Plus className="h-4 w-4" aria-hidden />
                  {t(`${k}.new`)}
                </button>
              )}
            </div>
          ) : (
            <div className="overflow-x-auto rounded-3xl border border-border/70 bg-card">
              <table className="w-full text-left">
                <thead>
                  <tr className="border-b border-border/60 text-xs font-medium uppercase tracking-wider text-muted-foreground">
                    <th className="px-5 py-3.5" scope="col">{t(`${k}.cols.name`)}</th>
                    <th className="px-5 py-3.5" scope="col">{t(`${k}.cols.documents`)}</th>
                    <th className="px-5 py-3.5" scope="col">{t(`${k}.cols.size`)}</th>
                    <th className="px-5 py-3.5" scope="col">{t(`${k}.cols.index`)}</th>
                    <th className="px-5 py-3.5" scope="col">{t(`${k}.cols.agents`)}</th>
                    <th className="px-5 py-3.5 text-right" scope="col">
                      <span className="sr-only">{t(`${k}.cols.actions`)}</span>
                    </th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border/40 text-sm">
                  {datasets.map((d) => {
                    const gen = d.generation;
                    const agents = d.agents ?? [];
                    return (
                      <tr key={d.id} className="transition-colors hover:bg-secondary/40">
                        <td className="cursor-pointer px-5 py-4" onClick={() => setSelectedId(d.id)}>
                          <div className="font-medium text-foreground">{d.name}</div>
                          <div className="mt-0.5 font-mono text-xs text-muted-foreground">{d.slug}</div>
                          {d.description && (
                            <div className="mt-1 max-w-[38ch] truncate text-xs text-muted-foreground">{d.description}</div>
                          )}
                        </td>
                        <td className="px-5 py-4 tabular-nums">{d.documents_count ?? 0}</td>
                        <td className="px-5 py-4 tabular-nums">{formatBytes(d.size_bytes)}</td>
                        <td className="px-5 py-4">
                          {gen ? (
                            <div className="flex flex-col gap-1">
                              <span
                                className={cn(
                                  "inline-flex w-fit items-center rounded-full px-2 py-0.5 text-[11px] font-medium ring-1 ring-inset",
                                  gen.status === "active" && "bg-success/12 text-success ring-success/25",
                                  gen.status === "building" && "bg-primary/10 text-primary ring-primary/20",
                                  gen.status === "failed" && "bg-destructive/10 text-destructive ring-destructive/25",
                                )}
                              >
                                {t(`${k}.generation_status.${gen.status}`, { gen: gen.generation })}
                              </span>
                              <span className="text-xs text-muted-foreground">
                                {t(`${k}.index_line`, {
                                  provider: gen.provider,
                                  model: gen.model,
                                  done: gen.documents_done ?? 0,
                                  total: gen.documents_total ?? 0,
                                })}
                              </span>
                            </div>
                          ) : (
                            <span className="text-xs text-muted-foreground">{t(`${k}.index_none`)}</span>
                          )}
                        </td>
                        <td className="px-5 py-4">
                          {agents.length > 0 ? (
                            <div className="flex flex-wrap gap-1">
                              {agents.slice(0, 3).map((slug) => (
                                <span key={slug} className="rounded-md bg-secondary px-1.5 py-0.5 font-mono text-[11px] text-muted-foreground">
                                  {slug}
                                </span>
                              ))}
                              {agents.length > 3 && (
                                <span className="text-[11px] text-muted-foreground">+{agents.length - 3}</span>
                              )}
                            </div>
                          ) : (
                            <span className="text-xs text-muted-foreground">{t(`${k}.no_agents`)}</span>
                          )}
                        </td>
                        <td className="px-5 py-4 text-right">
                          <div className="inline-flex items-center gap-1">
                            <button
                              type="button"
                              onClick={() => setSelectedId(d.id)}
                              title={t(`${k}.open`)}
                              aria-label={t(`${k}.open`)}
                              className={ghostBtn}
                            >
                              <Eye className="h-4 w-4" aria-hidden />
                            </button>
                            {canWrite && (
                              <button
                                type="button"
                                onClick={() => setToDelete(d)}
                                title={t(`${k}.delete.action`)}
                                aria-label={t(`${k}.delete.action`)}
                                className={cn(ghostBtn, "hover:text-destructive")}
                              >
                                <Trash2 className="h-4 w-4" aria-hidden />
                              </button>
                            )}
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}

          <p className="text-xs text-muted-foreground">
            {t(`${k}.project_note`)}{" "}
            <Link href="/projects" className="focus-ring font-medium text-foreground underline underline-offset-4">
              {t(`${k}.project_note_link`)}
            </Link>
          </p>
        </>
      )}

      {canWrite && creating && (
        <Dialog
          title={t(`${k}.create.title`)}
          closeLabel={t(`${k}.create.cancel`)}
          onClose={() => setCreating(false)}
          className="max-w-xl"
        >
          <form onSubmit={(e) => void handleCreate(e)} className="flex flex-col gap-4">
            <p className="text-sm text-muted-foreground">{t(`${k}.create.hint`)}</p>
            <label className="flex flex-col gap-1.5">
              <span className="text-sm font-medium">{t(`${k}.create.name`)}</span>
              <input
                required
                autoFocus
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder={t(`${k}.create.name_ph`)}
                className={inputCls}
              />
            </label>
            <label className="flex flex-col gap-1.5">
              <span className="text-sm font-medium">{t(`${k}.create.description`)}</span>
              <textarea
                rows={3}
                value={description}
                onChange={(e) => setDescription(e.target.value)}
                placeholder={t(`${k}.create.description_ph`)}
                className={cn(inputCls, "resize-none")}
              />
              <span className="text-xs text-muted-foreground">{t(`${k}.create.desc_hint`)}</span>
            </label>
            <div className="grid gap-4 sm:grid-cols-3">
              <label className="flex flex-col gap-1.5">
                <span className="text-sm font-medium">{t(`${k}.create.language`)}</span>
                <Select
                  value={language}
                  onChange={setLanguage}
                  options={LANGUAGES.map((l) => ({ value: l, label: LANG_LABEL[l] || l }))}
                />
              </label>
              <label className="flex flex-col gap-1.5">
                <span className="text-sm font-medium">{t(`${k}.create.chunk_size`)}</span>
                <input
                  type="number"
                  min={16}
                  max={4000}
                  value={chunkSize}
                  onChange={(e) => setChunkSize(e.target.value)}
                  placeholder={t(`${k}.create.chunk_auto`)}
                  className={inputCls}
                />
              </label>
              <label className="flex flex-col gap-1.5">
                <span className="text-sm font-medium">{t(`${k}.create.chunk_overlap`)}</span>
                <input
                  type="number"
                  min={0}
                  max={2000}
                  value={chunkOverlap}
                  onChange={(e) => setChunkOverlap(e.target.value)}
                  placeholder={t(`${k}.create.chunk_auto`)}
                  className={inputCls}
                />
              </label>
            </div>
            <p className="text-xs text-muted-foreground">{t(`${k}.create.chunk_hint`)}</p>
            <label className="flex items-start gap-2.5 text-sm">
              <input
                type="checkbox"
                checked={usersCanDownload}
                onChange={(e) => setUsersCanDownload(e.target.checked)}
                className="mt-0.5 h-4 w-4 accent-foreground"
              />
              <span>
                <span className="font-medium">{t(`${k}.create.users_download`)}</span>
                <span className="block text-xs text-muted-foreground">{t(`${k}.create.users_download_hint`)}</span>
              </span>
            </label>
            <label className="flex items-start gap-2.5 text-sm">
              <input
                type="checkbox"
                checked={showOriginalDocuments}
                onChange={(e) => setShowOriginalDocuments(e.target.checked)}
                className="mt-0.5 h-4 w-4 accent-foreground"
              />
              <span>
                <span className="font-medium">{t("admin_datasets.settings.show_original")}</span>
                <span className="block text-xs text-muted-foreground">{t("admin_datasets.settings.show_original_hint")}</span>
              </span>
            </label>
            <div className="flex justify-end gap-2 pt-1">
              <button type="button" onClick={() => setCreating(false)} className={ghostBtn}>
                {t(`${k}.create.cancel`)}
              </button>
              <button type="submit" disabled={busy || !name.trim()} className={solidBtn}>
                {busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden /> : <Plus className="h-3.5 w-3.5" aria-hidden />}
                {busy ? t(`${k}.create.creating`) : t(`${k}.create.submit`)}
              </button>
            </div>
          </form>
        </Dialog>
      )}

      {canWrite && toDelete && (
        <DeleteDialog
          name={toDelete.name}
          busy={busy}
          ns={`${k}.delete`}
          t={(key, vars) => t(key, { ...vars, name: nameSlot })}
          onConfirm={() => void handleDelete()}
          onClose={() => setToDelete(null)}
        />
      )}
    </div>
  );
}
