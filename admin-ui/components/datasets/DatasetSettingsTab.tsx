"use client";

import { useCallback, useEffect, useState } from "react";
import { AlertTriangle, Ban, CheckCircle2, Loader2, RotateCcw, Save, Trash2, Zap } from "lucide-react";
import { apiBase } from "@/lib/api";
import { apiFetch } from "@/lib/api/headers";
import { useT } from "@/lib/i18n/use-t";
import { cn } from "@/lib/cn";
import { Dialog } from "@/components/profiles/Dialog";
import { DeleteDialog, nameSlot } from "@/components/ui/ConfirmDialogs";
import { Select } from "@/components/ui/Select";
import { dangerBtn, ghostBtn, inputCls, outlineBtn, solidBtn } from "@/components/ui/classes";
import {
  embeddingServiceUrlFromProbeBase,
  filterModelsForKind,
  modelIdsFromProbe,
  pickDefaultModel,
  probeBaseUrlFromOcrServiceUrl,
  probeBaseUrlFromRerankServiceUrl,
  probeBaseUrlFromServiceUrl,
  rerankServiceUrlFromProbeBase,
  runDatasetModelProbe,
} from "@/lib/llm-probe";
import {
  apiErrorMessage,
  formatDate,
  generationStatusTone,
  readApiError,
  type Dataset,
  type DatasetGeneration,
  type DatasetModelSettings,
  type DatasetModelSettingsPut,
  type DatasetModelSettingsUpdateResponse,
  type DatasetsHealth,
  type EmbeddingProvider,
  type ModelMode,
} from "./types";

const k = "admin_datasets.settings";
const LANGUAGES = ["it", "en", "de", "es", "fr"] as const;
const LANG_LABEL: Record<string, string> = {
  it: "Italiano",
  en: "English",
  de: "Deutsch",
  es: "Español",
  fr: "Français",
};
const EMBEDDING_PROVIDERS: EmbeddingProvider[] = ["openai", "vllm", "ollama", "google"];
const PROVIDER_LABEL: Record<EmbeddingProvider, string> = {
  openai: "OpenAI",
  vllm: "vLLM",
  ollama: "Ollama",
  google: "Google",
};

type ModelDraft = {
  embedding: {
    mode: ModelMode;
    provider: EmbeddingProvider;
    base_url: string;
    model: string;
    api_key: string;
    api_key_touched: boolean;
  };
  rerank: {
    mode: ModelMode;
    base_url: string;
    model: string;
    api_key: string;
    api_key_touched: boolean;
  };
  ocr: {
    mode: ModelMode;
    base_url: string;
    model: string;
    api_key: string;
    api_key_touched: boolean;
  };
};

function modeOrDefault(value: string): ModelMode {
  return value === "custom" ? "custom" : "default";
}

function draftFromModelSettings(data: DatasetModelSettings): ModelDraft {
  const rawProvider = data.embedding.provider;
  const provider: EmbeddingProvider =
    rawProvider === "gemini"
      ? "google"
      : (EMBEDDING_PROVIDERS as readonly string[]).includes(rawProvider)
        ? (rawProvider as EmbeddingProvider)
        : "openai";
  return {
    embedding: {
      mode: modeOrDefault(data.embedding.mode),
      provider,
      base_url: data.embedding.base_url ?? "",
      model: data.embedding.model ?? "",
      // Mask is only a placeholder; prefilling it made typing append to ***.
      api_key: "",
      api_key_touched: false,
    },
    rerank: {
      mode: modeOrDefault(data.rerank.mode),
      base_url: data.rerank.base_url ?? "",
      model: data.rerank.model ?? "",
      api_key: "",
      api_key_touched: false,
    },
    ocr: {
      mode: modeOrDefault(data.ocr.mode),
      base_url: data.ocr.base_url ?? "",
      model: data.ocr.model ?? "",
      api_key: "",
      api_key_touched: false,
    },
  };
}

function ModeToggle({
  value,
  onChange,
  disabled,
  ariaLabel,
  defaultLabel,
  customLabel,
}: {
  value: ModelMode;
  onChange: (mode: ModelMode) => void;
  disabled?: boolean;
  ariaLabel: string;
  defaultLabel: string;
  customLabel: string;
}) {
  const options: [ModelMode, string][] = [
    ["default", defaultLabel],
    ["custom", customLabel],
  ];
  return (
    <div
      role="group"
      aria-label={ariaLabel}
      className="inline-flex w-fit rounded-xl border border-border bg-secondary/40 p-0.5"
    >
      {options.map(([mode, label]) => (
        <button
          key={mode}
          type="button"
          disabled={disabled}
          aria-pressed={value === mode}
          onClick={() => onChange(mode)}
          className={cn(
            "rounded-lg px-3 py-1.5 text-xs font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-60",
            value === mode
              ? "bg-card text-foreground shadow-sm ring-1 ring-border"
              : "text-muted-foreground hover:text-foreground",
          )}
        >
          {label}
        </button>
      ))}
    </div>
  );
}

type ModelSection = "embedding" | "rerank" | "ocr";

type ProbeState = {
  probing: boolean;
  tested: boolean;
  manual: boolean;
  ids: string[];
  latency: number | null;
  error: string | null;
};

const EMPTY_PROBE: ProbeState = {
  probing: false,
  tested: false,
  manual: false,
  ids: [],
  latency: null,
  error: null,
};

/**
 * Seed the probe widgets from saved custom values so an existing model shows
 * up immediately (as manual until the admin re-tests and gets the live list).
 */
function initialProbes(draft: ModelDraft): Record<ModelSection, ProbeState> {
  const seed = (section: ModelSection): ProbeState =>
    draft[section].mode === "custom" && draft[section].model.trim()
      ? {
          probing: false,
          tested: true,
          manual: true,
          ids: [draft[section].model.trim()],
          latency: null,
          error: null,
        }
      : { ...EMPTY_PROBE };
  return { embedding: seed("embedding"), rerank: seed("rerank"), ocr: seed("ocr") };
}

/**
 * "Settings" tab of one dataset.
 *
 * - metadata form (description is read by the agent to decide when to search
 *   this dataset, language, chunking, user download flag) via PATCH;
 * - per-dataset model overrides (Default vs Custom for embedding, reranking and
 *   OCR) via `GET/PUT .../model-settings`; changing the effective embedding
 *   automatically starts a blue/green reindex;
 * - active generation vs configured embedding model, with an outdated
 *   indicator and the blue/green reindex button (`POST .../reindex`);
 * - generations list with cancel and activate (force confirmation on the
 *   409 `generation_has_failures` answer) and the delete dataset action.
 */
export function DatasetSettingsTab({
  dataset,
  health,
  canWrite,
  show,
  onChanged,
  onDeleted,
}: {
  dataset: Dataset;
  health: DatasetsHealth | null;
  canWrite: boolean;
  show: (message: string, variant?: "success" | "error" | "warning" | "info") => void;
  onChanged: () => void;
  onDeleted: () => void;
}) {
  const t = useT();
  const base = `${apiBase()}/admin/datasets/${encodeURIComponent(dataset.id)}`;

  // Metadata form (initialized from the dataset; polling does not overwrite edits).
  const [name, setName] = useState(dataset.name);
  const [description, setDescription] = useState(dataset.description || "");
  const [language, setLanguage] = useState(dataset.language || "it");
  const [chunkSize, setChunkSize] = useState(dataset.chunk_size ? String(dataset.chunk_size) : "");
  const [chunkOverlap, setChunkOverlap] = useState(
    dataset.chunk_overlap !== null && dataset.chunk_overlap !== undefined ? String(dataset.chunk_overlap) : "",
  );
  const [usersCanDownload, setUsersCanDownload] = useState(dataset.users_can_download !== false);
  const [showOriginalDocuments, setShowOriginalDocuments] = useState(
    dataset.show_original_documents !== false,
  );
  const [saving, setSaving] = useState(false);

  // Per-dataset model overrides (fetched once per dataset, never by the 3s poll).
  const [modelSettings, setModelSettings] = useState<DatasetModelSettings | null>(null);
  const [modelDraft, setModelDraft] = useState<ModelDraft | null>(null);
  const [modelLoading, setModelLoading] = useState(true);
  const [modelError, setModelError] = useState<string | null>(null);
  const [savingModels, setSavingModels] = useState(false);
  const [probes, setProbes] = useState<Record<ModelSection, ProbeState>>({
    embedding: { ...EMPTY_PROBE },
    rerank: { ...EMPTY_PROBE },
    ocr: { ...EMPTY_PROBE },
  });

  const fetchModelSettings = useCallback(async (): Promise<DatasetModelSettings> => {
    const res = await apiFetch(`${base}/model-settings`);
    if (!res.ok) throw await readApiError(res);
    return (await res.json()) as DatasetModelSettings;
  }, [base]);

  useEffect(() => {
    let cancelled = false;
    // Reset and fetch only when the tab opens or the dataset changes.
    /* eslint-disable react-hooks/set-state-in-effect -- reset on dataset change */
    setModelLoading(true);
    setModelError(null);
    setModelSettings(null);
    setModelDraft(null);
    /* eslint-enable react-hooks/set-state-in-effect */
    void fetchModelSettings()
      .then((data) => {
        if (cancelled) return;
        setModelSettings(data);
        const draft = draftFromModelSettings(data);
        setModelDraft(draft);
        setProbes(initialProbes(draft));
      })
      .catch((err) => {
        if (!cancelled) setModelError(apiErrorMessage(t, err));
      })
      .finally(() => {
        if (!cancelled) setModelLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [fetchModelSettings, t]);

  const retryModelSettings = async () => {
    setModelLoading(true);
    setModelError(null);
    try {
      const data = await fetchModelSettings();
      setModelSettings(data);
      const draft = draftFromModelSettings(data);
      setModelDraft(draft);
      setProbes(initialProbes(draft));
    } catch (err) {
      setModelError(apiErrorMessage(t, err));
    } finally {
      setModelLoading(false);
    }
  };

  const patchEmbedding = (patch: Partial<ModelDraft["embedding"]>) =>
    setModelDraft((d) => (d ? { ...d, embedding: { ...d.embedding, ...patch } } : d));
  const patchRerank = (patch: Partial<ModelDraft["rerank"]>) =>
    setModelDraft((d) => (d ? { ...d, rerank: { ...d.rerank, ...patch } } : d));
  const patchOcr = (patch: Partial<ModelDraft["ocr"]>) =>
    setModelDraft((d) => (d ? { ...d, ocr: { ...d.ocr, ...patch } } : d));
  const patchProbe = (section: ModelSection, patch: Partial<ProbeState>) =>
    setProbes((prev) => ({ ...prev, [section]: { ...prev[section], ...patch } }));

  /** Changing endpoint/key/provider invalidates discovery and clears the picked model. */
  const resetProbeFor = (section: ModelSection) => {
    setProbes((prev) => ({ ...prev, [section]: { ...EMPTY_PROBE } }));
    setModelDraft((d) =>
      d ? { ...d, [section]: { ...d[section], model: "" } } : d,
    );
  };

  /** Same flow as global Search models: GET /models and fill the model dropdown. */
  const probeSection = async (section: ModelSection) => {
    if (!modelDraft || !modelSettings) return;
    const sectionDraft = modelDraft[section];
    let base = sectionDraft.base_url.trim();
    if (section === "embedding") base = probeBaseUrlFromServiceUrl(base);
    if (section === "rerank") base = probeBaseUrlFromRerankServiceUrl(base);
    if (section === "ocr") base = probeBaseUrlFromOcrServiceUrl(base);
    if (!base) {
      patchProbe(section, { error: t(`${k}.probe_url_required`) });
      return;
    }
    if (!/^https?:\/\//i.test(base)) {
      patchProbe(section, { error: t(`${k}.probe_url_invalid`) });
      return;
    }
    const stored = modelSettings[section];
    const apiKey = sectionDraft.api_key_touched
      ? sectionDraft.api_key
      : stored.has_api_key
        ? "***"
        : "";
    patchProbe(section, { probing: true, error: null, latency: null });
    try {
      const result = await runDatasetModelProbe(apiFetch, apiBase(), dataset.id, {
        section,
        base_url: base,
        provider: section === "embedding" ? modelDraft.embedding.provider : null,
        api_key: apiKey,
      });
      const all = modelIdsFromProbe(result);
      const ids = filterModelsForKind(all, section);
      let normalized = result.base_url || base;
      if (section === "embedding") {
        normalized = embeddingServiceUrlFromProbeBase(normalized);
      } else if (section === "rerank") {
        normalized = rerankServiceUrlFromProbeBase(normalized);
      }
      const picked = ids.length > 0 ? pickDefaultModel(all, section) : "";
      setModelDraft((d) =>
        d
          ? {
              ...d,
              [section]: {
                ...d[section],
                base_url: normalized,
                model: picked,
              },
            }
          : d,
      );
      patchProbe(section, {
        probing: false,
        tested: true,
        manual: ids.length === 0,
        ids,
        latency: result.latency_ms,
        error: null,
      });
      if (result.warning) show(result.warning, "warning");
    } catch (err) {
      patchProbe(section, {
        ...EMPTY_PROBE,
        error: apiErrorMessage(t, err),
      });
    }
  };

  const [reindexing, setReindexing] = useState(false);
  const [busyGen, setBusyGen] = useState<number | null>(null);
  const [cancelGen, setCancelGen] = useState<DatasetGeneration | null>(null);
  const [forceGen, setForceGen] = useState<{ gen: DatasetGeneration; failed: number } | null>(null);
  const [toDelete, setToDelete] = useState(false);
  const [deleting, setDeleting] = useState(false);

  const gens = dataset.generations ?? [];
  const activeGen = dataset.generation ?? gens.find((g) => g.generation === dataset.active_generation) ?? null;
  const building = gens.some((g) => g.status === "building");

  // Prefer the effective embedding from the per-dataset model settings endpoint;
  // fall back to the global health payload while it is loading or unavailable.
  const configured = modelSettings
    ? {
        provider: modelSettings.effective_embedding.provider,
        model: modelSettings.effective_embedding.model,
        builtin: modelSettings.effective_embedding.builtin,
      }
    : (health?.embedding ?? null);
  const dimensionMismatch =
    configured?.builtin && activeGen?.dimension ? activeGen.dimension !== 384 : false;
  const outdated = modelSettings
    ? modelSettings.embedding_outdated
    : Boolean(activeGen && configured) &&
      (activeGen!.provider !== configured!.provider ||
        activeGen!.model !== configured!.model ||
        dimensionMismatch);

  const save = async (e: React.FormEvent) => {
    e.preventDefault();
    const cleanName = name.trim();
    if (!cleanName) {
      show(t(`${k}.name_required`), "error");
      return;
    }
    const cs = chunkSize.trim() ? Number(chunkSize) : null;
    const co = chunkOverlap.trim() ? Number(chunkOverlap) : null;
    if (cs !== null && (!Number.isInteger(cs) || cs < 16 || cs > 4000)) {
      show(t(`${k}.invalid_chunk`), "error");
      return;
    }
    if (co !== null && (!Number.isInteger(co) || co < 0 || co > 2000)) {
      show(t(`${k}.invalid_chunk`), "error");
      return;
    }
    setSaving(true);
    try {
      const res = await apiFetch(base, {
        method: "PATCH",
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
      show(t(`${k}.saved`), "success");
      onChanged();
    } catch (err) {
      show(apiErrorMessage(t, err), "error");
    } finally {
      setSaving(false);
    }
  };

  const saveModels = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!modelDraft || !modelSettings) return;
    setSavingModels(true);
    try {
      const payload: DatasetModelSettingsPut = {
        embedding: {
          mode: modelDraft.embedding.mode,
          provider: modelDraft.embedding.provider,
          base_url: modelDraft.embedding.base_url.trim(),
          model: modelDraft.embedding.model.trim(),
          api_key: modelDraft.embedding.api_key_touched
            ? modelDraft.embedding.api_key
            : modelSettings.embedding.has_api_key
              ? "***"
              : "",
        },
        rerank: {
          mode: modelDraft.rerank.mode,
          base_url: modelDraft.rerank.base_url.trim(),
          model: modelDraft.rerank.model.trim(),
          api_key: modelDraft.rerank.api_key_touched
            ? modelDraft.rerank.api_key
            : modelSettings.rerank.has_api_key
              ? "***"
              : "",
        },
        ocr: {
          mode: modelDraft.ocr.mode,
          base_url: modelDraft.ocr.base_url.trim(),
          model: modelDraft.ocr.model.trim(),
          api_key: modelDraft.ocr.api_key_touched
            ? modelDraft.ocr.api_key
            : modelSettings.ocr.has_api_key
              ? "***"
              : "",
        },
      };
      const res = await apiFetch(`${base}/model-settings`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!res.ok) throw await readApiError(res);
      const data = (await res.json()) as DatasetModelSettingsUpdateResponse;
      setModelSettings(data);
      setModelDraft(draftFromModelSettings(data));
      if (data.reindex_error) {
        const errorText =
          data.reindex_error === "reindex_in_progress"
            ? t("admin_datasets.errors.reindex_in_progress")
            : data.reindex_error;
        show(t(`${k}.models_saved_reindex_error`, { error: errorText }), "warning");
      } else if (data.reindex_started) {
        show(t(`${k}.models_saved_reindex`, { gen: data.reindex_generation ?? "—" }), "success");
      } else {
        show(t(`${k}.models_saved`), "success");
      }
      onChanged();
    } catch (err) {
      show(apiErrorMessage(t, err), "error");
    } finally {
      setSavingModels(false);
    }
  };

  const startReindex = async () => {
    setReindexing(true);
    try {
      const res = await apiFetch(`${base}/reindex`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ activate_when_done: true }),
      });
      if (!res.ok) throw await readApiError(res);
      show(t(`${k}.reindex_started`), "success");
      onChanged();
    } catch (err) {
      show(apiErrorMessage(t, err), "error");
    } finally {
      setReindexing(false);
    }
  };

  const cancelGeneration = async (gen: DatasetGeneration) => {
    setBusyGen(gen.generation);
    try {
      const res = await apiFetch(`${base}/reindex/${gen.generation}/cancel`, { method: "POST" });
      if (!res.ok) throw await readApiError(res);
      show(t(`${k}.generation_cancelled`, { gen: gen.generation }), "success");
      setCancelGen(null);
      onChanged();
    } catch (err) {
      show(apiErrorMessage(t, err), "error");
    } finally {
      setBusyGen(null);
    }
  };

  const activateGeneration = async (gen: DatasetGeneration, force = false) => {
    setBusyGen(gen.generation);
    try {
      const res = await apiFetch(`${base}/reindex/${gen.generation}/activate`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ force }),
      });
      if (!res.ok) {
        const err = await readApiError(res);
        if (err.code === "generation_has_failures" && !force) {
          setForceGen({ gen, failed: err.failed ?? gen.documents_failed ?? 0 });
          return;
        }
        throw err;
      }
      show(t(`${k}.generation_activated`, { gen: gen.generation }), "success");
      setForceGen(null);
      onChanged();
    } catch (err) {
      show(apiErrorMessage(t, err), "error");
    } finally {
      setBusyGen(null);
    }
  };

  const removeDataset = async () => {
    setDeleting(true);
    try {
      const res = await apiFetch(base, { method: "DELETE" });
      if (!res.ok) throw await readApiError(res);
      show(t("admin_datasets.deleted", { name: dataset.name }), "success");
      setToDelete(false);
      onDeleted();
    } catch (err) {
      show(apiErrorMessage(t, err), "error");
    } finally {
      setDeleting(false);
    }
  };

  return (
    <div className="flex flex-col gap-5">
      {/* Metadata form */}
      <form onSubmit={(e) => void save(e)} className="flex flex-col gap-4 rounded-2xl border border-border/70 bg-card p-5">
        <div>
          <h2 className="text-base font-semibold">{t(`${k}.meta_title`)}</h2>
          <p className="mt-0.5 text-xs text-muted-foreground">{t(`${k}.meta_hint`)}</p>
        </div>
        <div className="grid gap-4 md:grid-cols-2">
          <label className="flex flex-col gap-1.5">
            <span className="text-sm font-medium">{t(`${k}.name`)}</span>
            <input
              required
              disabled={!canWrite}
              value={name}
              onChange={(e) => setName(e.target.value)}
              className={inputCls}
            />
          </label>
          <label className="flex flex-col gap-1.5">
            <span className="text-sm font-medium">{t(`${k}.language`)}</span>
            <Select
              value={language}
              onChange={setLanguage}
              disabled={!canWrite}
              options={LANGUAGES.map((l) => ({ value: l, label: LANG_LABEL[l] || l }))}
            />
          </label>
        </div>
        <label className="flex flex-col gap-1.5">
          <span className="text-sm font-medium">{t(`${k}.description`)}</span>
          <textarea
            rows={3}
            disabled={!canWrite}
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            className={cn(inputCls, "resize-none")}
          />
          <span className="text-xs text-muted-foreground">{t(`${k}.description_hint`)}</span>
        </label>
        <div className="grid gap-4 sm:grid-cols-2">
          <label className="flex flex-col gap-1.5">
            <span className="text-sm font-medium">{t(`${k}.chunk_size`)}</span>
            <input
              type="number"
              min={16}
              max={4000}
              disabled={!canWrite}
              value={chunkSize}
              onChange={(e) => setChunkSize(e.target.value)}
              placeholder={t(`${k}.chunk_auto`)}
              className={inputCls}
            />
          </label>
          <label className="flex flex-col gap-1.5">
            <span className="text-sm font-medium">{t(`${k}.chunk_overlap`)}</span>
            <input
              type="number"
              min={0}
              max={2000}
              disabled={!canWrite}
              value={chunkOverlap}
              onChange={(e) => setChunkOverlap(e.target.value)}
              placeholder={t(`${k}.chunk_auto`)}
              className={inputCls}
            />
          </label>
        </div>
        <p className="text-xs text-muted-foreground">{t(`${k}.chunk_hint`)}</p>
        <label className="flex items-start gap-2.5 text-sm">
          <input
            type="checkbox"
            disabled={!canWrite}
            checked={usersCanDownload}
            onChange={(e) => setUsersCanDownload(e.target.checked)}
            className="mt-0.5 h-4 w-4 accent-foreground"
          />
          <span>
            <span className="font-medium">{t(`${k}.users_download`)}</span>
            <span className="block text-xs text-muted-foreground">{t(`${k}.users_download_hint`)}</span>
          </span>
        </label>
        <label className="flex items-start gap-2.5 text-sm">
          <input
            type="checkbox"
            disabled={!canWrite}
            checked={showOriginalDocuments}
            onChange={(e) => setShowOriginalDocuments(e.target.checked)}
            className="mt-0.5 h-4 w-4 accent-foreground"
          />
          <span>
            <span className="font-medium">{t(`${k}.show_original`)}</span>
            <span className="block text-xs text-muted-foreground">{t(`${k}.show_original_hint`)}</span>
          </span>
        </label>
        {canWrite && (
          <div className="flex justify-end">
            <button type="submit" className={solidBtn} disabled={saving || !name.trim()}>
              {saving ? <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden /> : <Save className="h-3.5 w-3.5" aria-hidden />}
              {saving ? t(`${k}.saving`) : t(`${k}.save`)}
            </button>
          </div>
        )}
      </form>

      {/* Per-dataset model overrides */}
      <section className="flex flex-col gap-4 rounded-2xl border border-border/70 bg-card p-5">
        <div>
          <h2 className="text-base font-semibold">{t(`${k}.models_title`)}</h2>
          <p className="mt-0.5 text-xs text-muted-foreground">{t(`${k}.models_hint`)}</p>
        </div>

        {modelError && !modelDraft && (
          <div
            className="flex flex-wrap items-center gap-3 rounded-xl border border-destructive/30 bg-destructive/10 px-3.5 py-3 text-sm text-destructive"
            role="alert"
          >
            <p className="min-w-0 flex-1">{t(`${k}.models_load_error`, { error: modelError })}</p>
            <button type="button" className={outlineBtn} onClick={() => void retryModelSettings()}>
              <RotateCcw className="h-3.5 w-3.5" aria-hidden />
              {t("admin_datasets.retry")}
            </button>
          </div>
        )}

        {modelLoading && !modelDraft && (
          <div className="flex items-center justify-center gap-2 py-8 text-sm text-muted-foreground" role="status">
            <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
            {t("admin_datasets.loading")}
          </div>
        )}

        {modelSettings && modelDraft && (
          <form onSubmit={(e) => void saveModels(e)} className="flex flex-col gap-4">
            <div className="grid gap-4 xl:grid-cols-3">
              {/* Embedding */}
              <div className="flex flex-col gap-3 rounded-xl border border-border/70 p-4">
                <div>
                  <h3 className="text-sm font-semibold">Embedding</h3>
                  <p className="mt-0.5 text-xs text-muted-foreground">{t(`${k}.embedding_card_hint`)}</p>
                </div>
                <ModeToggle
                  value={modelDraft.embedding.mode}
                  onChange={(mode) => patchEmbedding({ mode })}
                  disabled={!canWrite}
                  ariaLabel={t(`${k}.mode_aria`)}
                  defaultLabel={t(`${k}.mode_default`)}
                  customLabel={t(`${k}.mode_custom`)}
                />
                {modelDraft.embedding.mode === "custom" && (
                  <div className="flex flex-col gap-3">
                    <label className="flex flex-col gap-1.5">
                      <span className="text-sm font-medium">{t(`${k}.provider`)}</span>
                      <Select
                        value={modelDraft.embedding.provider}
                        onChange={(provider) => {
                          patchEmbedding({ provider });
                          resetProbeFor("embedding");
                        }}
                        disabled={!canWrite}
                        options={EMBEDDING_PROVIDERS.map((p) => ({ value: p, label: PROVIDER_LABEL[p] }))}
                      />
                    </label>
                    <label className="flex flex-col gap-1.5">
                      <span className="text-sm font-medium">{t(`${k}.base_url`)}</span>
                      <input
                        value={modelDraft.embedding.base_url}
                        onChange={(e) => {
                          patchEmbedding({ base_url: e.target.value });
                          resetProbeFor("embedding");
                        }}
                        disabled={!canWrite}
                        placeholder="https://…/v1/embeddings"
                        className={inputCls}
                      />
                    </label>
                    <label className="flex flex-col gap-1.5">
                      <span className="text-sm font-medium">{t(`${k}.api_key`)}</span>
                      <input
                        type="password"
                        autoComplete="new-password"
                        value={modelDraft.embedding.api_key}
                        onChange={(e) => {
                          patchEmbedding({ api_key: e.target.value, api_key_touched: true });
                          resetProbeFor("embedding");
                        }}
                        disabled={!canWrite}
                        placeholder={modelSettings.embedding.has_api_key ? "***" : t(`${k}.api_key_optional`)}
                        className={inputCls}
                      />
                    </label>
                    <p className="text-xs text-muted-foreground">{t(`${k}.api_key_hint`)}</p>
                    <div className="flex flex-col gap-2">
                      <div className="flex flex-wrap items-center gap-2">
                        <button
                          type="button"
                          className={outlineBtn}
                          disabled={!canWrite || probes.embedding.probing}
                          onClick={() => void probeSection("embedding")}
                        >
                          {probes.embedding.probing ? (
                            <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />
                          ) : (
                            <Zap className="h-3.5 w-3.5" aria-hidden />
                          )}
                          {probes.embedding.probing ? t(`${k}.probe_testing`) : t(`${k}.probe_test`)}
                        </button>
                        {probes.embedding.tested && probes.embedding.latency != null && (
                          <span className="text-xs text-success">
                            {t(probes.embedding.ids.length > 0 ? `${k}.probe_ok` : `${k}.probe_ok_manual`, {
                              ms: probes.embedding.latency ?? 0,
                              count: probes.embedding.ids.length,
                            })}
                          </span>
                        )}
                      </div>
                      {probes.embedding.error && (
                        <p className="text-xs text-destructive" role="alert">
                          {probes.embedding.error}
                        </p>
                      )}
                    </div>
                    {!probes.embedding.tested ? (
                      <p className="text-xs text-muted-foreground">{t(`${k}.probe_before`)}</p>
                    ) : probes.embedding.manual ? (
                      <label className="flex flex-col gap-1.5">
                        <span className="text-sm font-medium">{t(`${k}.model`)}</span>
                        <input
                          value={modelDraft.embedding.model}
                          onChange={(e) => patchEmbedding({ model: e.target.value })}
                          disabled={!canWrite}
                          placeholder="text-embedding-3-small"
                          className={inputCls}
                        />
                        <span className="text-xs text-muted-foreground">{t(`${k}.probe_manual_hint`)}</span>
                      </label>
                    ) : (
                      <label className="flex flex-col gap-1.5">
                        <span className="text-sm font-medium">{t(`${k}.model`)}</span>
                        <Select
                          value={modelDraft.embedding.model}
                          onChange={(model) => patchEmbedding({ model })}
                          disabled={!canWrite}
                          options={probes.embedding.ids.map((id) => ({ value: id, label: id }))}
                          aria-label={t(`${k}.model`)}
                        />
                      </label>
                    )}
                  </div>
                )}
                <div className="rounded-lg bg-secondary/40 px-3 py-2.5 text-xs">
                  <p className="font-medium uppercase tracking-wide text-muted-foreground">
                    {t(`${k}.effective_label`)}
                  </p>
                  <p className="mt-1 font-medium">
                    {modelSettings.effective_embedding.source === "custom"
                      ? t(`${k}.effective_source_custom`)
                      : t(`${k}.effective_source_default`)}
                  </p>
                  <p className="mt-1 break-all text-foreground">
                    {modelSettings.effective_embedding.builtin
                      ? t(`${k}.model_builtin_tag`)
                      : modelSettings.effective_embedding.provider}
                    {" · "}
                    {modelSettings.effective_embedding.model}
                  </p>
                  {modelSettings.effective_embedding.base_url && (
                    <p className="mt-0.5 break-all text-muted-foreground">
                      {modelSettings.effective_embedding.base_url}
                    </p>
                  )}
                </div>
                <p className="text-xs text-muted-foreground">{t(`${k}.embedding_reindex_hint`)}</p>
              </div>

              {/* Reranking */}
              <div className="flex flex-col gap-3 rounded-xl border border-border/70 p-4">
                <div>
                  <h3 className="text-sm font-semibold">Reranking</h3>
                  <p className="mt-0.5 text-xs text-muted-foreground">{t(`${k}.rerank_card_hint`)}</p>
                </div>
                <ModeToggle
                  value={modelDraft.rerank.mode}
                  onChange={(mode) => patchRerank({ mode })}
                  disabled={!canWrite}
                  ariaLabel={t(`${k}.mode_aria`)}
                  defaultLabel={t(`${k}.mode_default`)}
                  customLabel={t(`${k}.mode_custom`)}
                />
                {modelDraft.rerank.mode === "custom" && (
                  <div className="flex flex-col gap-3">
                    <label className="flex flex-col gap-1.5">
                      <span className="text-sm font-medium">{t(`${k}.base_url`)}</span>
                      <input
                        value={modelDraft.rerank.base_url}
                        onChange={(e) => {
                          patchRerank({ base_url: e.target.value });
                          resetProbeFor("rerank");
                        }}
                        disabled={!canWrite}
                        placeholder="http://vllm.example.local:8000/reranker/v1/models"
                        className={inputCls}
                      />
                    </label>
                    <label className="flex flex-col gap-1.5">
                      <span className="text-sm font-medium">{t(`${k}.api_key`)}</span>
                      <input
                        type="password"
                        autoComplete="new-password"
                        value={modelDraft.rerank.api_key}
                        onChange={(e) => {
                          patchRerank({ api_key: e.target.value, api_key_touched: true });
                          resetProbeFor("rerank");
                        }}
                        disabled={!canWrite}
                        placeholder={modelSettings.rerank.has_api_key ? "***" : t(`${k}.api_key_optional`)}
                        className={inputCls}
                      />
                    </label>
                    <p className="text-xs text-muted-foreground">{t(`${k}.api_key_hint`)}</p>
                    <div className="flex flex-col gap-2">
                      <div className="flex flex-wrap items-center gap-2">
                        <button
                          type="button"
                          className={outlineBtn}
                          disabled={!canWrite || probes.rerank.probing}
                          onClick={() => void probeSection("rerank")}
                        >
                          {probes.rerank.probing ? (
                            <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />
                          ) : (
                            <Zap className="h-3.5 w-3.5" aria-hidden />
                          )}
                          {probes.rerank.probing ? t(`${k}.probe_testing`) : t(`${k}.probe_test`)}
                        </button>
                        {probes.rerank.tested && probes.rerank.latency != null && (
                          <span className="text-xs text-success">
                            {t(probes.rerank.ids.length > 0 ? `${k}.probe_ok` : `${k}.probe_ok_manual`, {
                              ms: probes.rerank.latency ?? 0,
                              count: probes.rerank.ids.length,
                            })}
                          </span>
                        )}
                      </div>
                      {probes.rerank.error && (
                        <p className="text-xs text-destructive" role="alert">
                          {probes.rerank.error}
                        </p>
                      )}
                    </div>
                    {!probes.rerank.tested ? (
                      <p className="text-xs text-muted-foreground">{t(`${k}.probe_before`)}</p>
                    ) : probes.rerank.manual ? (
                      <label className="flex flex-col gap-1.5">
                        <span className="text-sm font-medium">{t(`${k}.model`)}</span>
                        <input
                          value={modelDraft.rerank.model}
                          onChange={(e) => patchRerank({ model: e.target.value })}
                          disabled={!canWrite}
                          placeholder="qwen3-reranker"
                          className={inputCls}
                        />
                        <span className="text-xs text-muted-foreground">{t(`${k}.probe_manual_hint`)}</span>
                      </label>
                    ) : (
                      <label className="flex flex-col gap-1.5">
                        <span className="text-sm font-medium">{t(`${k}.model`)}</span>
                        <Select
                          value={modelDraft.rerank.model}
                          onChange={(model) => patchRerank({ model })}
                          disabled={!canWrite}
                          options={probes.rerank.ids.map((id) => ({ value: id, label: id }))}
                          aria-label={t(`${k}.model`)}
                        />
                      </label>
                    )}
                  </div>
                )}
                <div className="rounded-lg bg-secondary/40 px-3 py-2.5 text-xs">
                  <p className="font-medium uppercase tracking-wide text-muted-foreground">
                    {t(`${k}.effective_label`)}
                  </p>
                  <p className="mt-1 font-medium">
                    {modelSettings.effective_rerank.source === "custom"
                      ? t(`${k}.effective_source_custom`)
                      : t(`${k}.effective_source_default`)}
                  </p>
                  {modelSettings.effective_rerank.configured ? (
                    <>
                      <p className="mt-1 break-all text-foreground">{modelSettings.effective_rerank.model}</p>
                      {modelSettings.effective_rerank.base_url && (
                        <p className="mt-0.5 break-all text-muted-foreground">
                          {modelSettings.effective_rerank.base_url}
                        </p>
                      )}
                    </>
                  ) : (
                    <p className="mt-1 text-muted-foreground">{t(`${k}.effective_rrf`)}</p>
                  )}
                </div>
                <p className="text-xs text-muted-foreground">{t(`${k}.rerank_default_hint`)}</p>
                <p className="text-xs text-muted-foreground">{t(`${k}.rerank_immediate_hint`)}</p>
              </div>

              {/* OCR */}
              <div className="flex flex-col gap-3 rounded-xl border border-border/70 p-4">
                <div>
                  <h3 className="text-sm font-semibold">OCR</h3>
                  <p className="mt-0.5 text-xs text-muted-foreground">{t(`${k}.ocr_card_hint`)}</p>
                </div>
                <ModeToggle
                  value={modelDraft.ocr.mode}
                  onChange={(mode) => patchOcr({ mode })}
                  disabled={!canWrite}
                  ariaLabel={t(`${k}.mode_aria`)}
                  defaultLabel={t(`${k}.mode_default`)}
                  customLabel={t(`${k}.mode_custom`)}
                />
                {modelDraft.ocr.mode === "custom" && (
                  <div className="flex flex-col gap-3">
                    <label className="flex flex-col gap-1.5">
                      <span className="text-sm font-medium">{t(`${k}.base_url`)}</span>
                      <input
                        value={modelDraft.ocr.base_url}
                        onChange={(e) => {
                          patchOcr({ base_url: e.target.value });
                          resetProbeFor("ocr");
                        }}
                        disabled={!canWrite}
                        placeholder="https://…/v1"
                        className={inputCls}
                      />
                    </label>
                    <label className="flex flex-col gap-1.5">
                      <span className="text-sm font-medium">{t(`${k}.api_key`)}</span>
                      <input
                        type="password"
                        autoComplete="new-password"
                        value={modelDraft.ocr.api_key}
                        onChange={(e) => {
                          patchOcr({ api_key: e.target.value, api_key_touched: true });
                          resetProbeFor("ocr");
                        }}
                        disabled={!canWrite}
                        placeholder={modelSettings.ocr.has_api_key ? "***" : t(`${k}.api_key_optional`)}
                        className={inputCls}
                      />
                    </label>
                    <p className="text-xs text-muted-foreground">{t(`${k}.api_key_hint`)}</p>
                    <div className="flex flex-col gap-2">
                      <div className="flex flex-wrap items-center gap-2">
                        <button
                          type="button"
                          className={outlineBtn}
                          disabled={!canWrite || probes.ocr.probing}
                          onClick={() => void probeSection("ocr")}
                        >
                          {probes.ocr.probing ? (
                            <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />
                          ) : (
                            <Zap className="h-3.5 w-3.5" aria-hidden />
                          )}
                          {probes.ocr.probing ? t(`${k}.probe_testing`) : t(`${k}.probe_test`)}
                        </button>
                        {probes.ocr.tested && probes.ocr.latency != null && (
                          <span className="text-xs text-success">
                            {t(probes.ocr.ids.length > 0 ? `${k}.probe_ok` : `${k}.probe_ok_manual`, {
                              ms: probes.ocr.latency ?? 0,
                              count: probes.ocr.ids.length,
                            })}
                          </span>
                        )}
                      </div>
                      {probes.ocr.error && (
                        <p className="text-xs text-destructive" role="alert">
                          {probes.ocr.error}
                        </p>
                      )}
                    </div>
                    {!probes.ocr.tested ? (
                      <p className="text-xs text-muted-foreground">{t(`${k}.probe_before`)}</p>
                    ) : probes.ocr.manual ? (
                      <label className="flex flex-col gap-1.5">
                        <span className="text-sm font-medium">{t(`${k}.model`)}</span>
                        <input
                          value={modelDraft.ocr.model}
                          onChange={(e) => patchOcr({ model: e.target.value })}
                          disabled={!canWrite}
                          placeholder="glm-ocr"
                          className={inputCls}
                        />
                        <span className="text-xs text-muted-foreground">{t(`${k}.probe_manual_hint`)}</span>
                      </label>
                    ) : (
                      <label className="flex flex-col gap-1.5">
                        <span className="text-sm font-medium">{t(`${k}.model`)}</span>
                        <Select
                          value={modelDraft.ocr.model}
                          onChange={(model) => patchOcr({ model })}
                          disabled={!canWrite}
                          options={probes.ocr.ids.map((id) => ({ value: id, label: id }))}
                          aria-label={t(`${k}.model`)}
                        />
                      </label>
                    )}
                  </div>
                )}
                <div className="rounded-lg bg-secondary/40 px-3 py-2.5 text-xs">
                  <p className="font-medium uppercase tracking-wide text-muted-foreground">
                    {t(`${k}.effective_label`)}
                  </p>
                  <p className="mt-1 font-medium">
                    {modelSettings.effective_ocr.source === "custom"
                      ? t(`${k}.effective_source_custom`)
                      : t(`${k}.effective_source_default`)}
                  </p>
                  {modelSettings.effective_ocr.configured ? (
                    <>
                      <p className="mt-1 break-all text-foreground">{modelSettings.effective_ocr.model}</p>
                      {modelSettings.effective_ocr.base_url && (
                        <p className="mt-0.5 break-all text-muted-foreground">
                          {modelSettings.effective_ocr.base_url}
                        </p>
                      )}
                      <p className="mt-0.5 text-muted-foreground">
                        {modelSettings.effective_ocr.api_key_set
                          ? t(`${k}.effective_key_set`)
                          : t(`${k}.effective_key_missing`)}
                      </p>
                    </>
                  ) : (
                    <p className="mt-1 text-muted-foreground">{t(`${k}.effective_not_configured`)}</p>
                  )}
                </div>
                <p className="text-xs text-muted-foreground">{t(`${k}.ocr_default_hint`)}</p>
                <p className="text-xs text-muted-foreground">{t(`${k}.ocr_behavior_hint`)}</p>
              </div>
            </div>

            {canWrite && (
              <div className="flex justify-end">
                <button type="submit" className={solidBtn} disabled={savingModels}>
                  {savingModels ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />
                  ) : (
                    <Save className="h-3.5 w-3.5" aria-hidden />
                  )}
                  {savingModels ? t(`${k}.saving`) : t(`${k}.models_save`)}
                </button>
              </div>
            )}
          </form>
        )}
      </section>

      {/* Model / active generation */}
      <section className="flex flex-col gap-4 rounded-2xl border border-border/70 bg-card p-5">
        <div className="flex flex-wrap items-start gap-3">
          <div className="min-w-0 flex-1">
            <h2 className="text-base font-semibold">{t(`${k}.model_title`)}</h2>
            <p className="mt-0.5 text-xs text-muted-foreground">{t(`${k}.model_hint`)}</p>
          </div>
          {canWrite && (
            <button
              type="button"
              className={outlineBtn}
              disabled={reindexing || building}
              onClick={() => void startReindex()}
            >
              {reindexing ? <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden /> : <RotateCcw className="h-3.5 w-3.5" aria-hidden />}
              {building ? t(`${k}.reindex_building`) : t(`${k}.reindex`)}
            </button>
          )}
        </div>

        <div className="grid gap-3 sm:grid-cols-2">
          <div className="rounded-xl border border-border/70 p-3.5 text-sm">
            <p className="text-xs font-medium uppercase tracking-wide text-muted-foreground">{t(`${k}.configured_model`)}</p>
            {configured ? (
              <>
                <p className="mt-1 font-medium">{configured.model}</p>
                <p className="mt-0.5 text-xs text-muted-foreground">
                  {configured.provider === "builtin" || configured.builtin
                    ? t(`${k}.model_builtin_tag`)
                    : t(`${k}.model_external_tag`, { provider: configured.provider })}
                </p>
              </>
            ) : (
              <p className="mt-1 text-xs text-muted-foreground">{t("admin_datasets.loading")}</p>
            )}
          </div>
          <div className="rounded-xl border border-border/70 p-3.5 text-sm">
            <p className="text-xs font-medium uppercase tracking-wide text-muted-foreground">{t(`${k}.active_generation`)}</p>
            {activeGen ? (
              <>
                <p className="mt-1 font-medium">
                  {t(`${k}.gen_n`, { gen: activeGen.generation })} · {activeGen.provider} · {activeGen.model}
                </p>
                <p className="mt-0.5 break-all text-xs text-muted-foreground">
                  {t(`${k}.generation_details`, {
                    dimension: activeGen.dimension,
                    collection: activeGen.collection,
                    done: activeGen.documents_done ?? 0,
                    total: activeGen.documents_total ?? 0,
                    failed: activeGen.documents_failed ?? 0,
                  })}
                </p>
              </>
            ) : (
              <p className="mt-1 text-xs text-muted-foreground">{t(`${k}.no_active`)}</p>
            )}
          </div>
        </div>

        {outdated && activeGen && configured && (
          <div className="flex items-start gap-2.5 rounded-xl border border-warning/30 bg-warning/[0.08] px-3.5 py-3 text-sm" role="alert">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-warning" aria-hidden />
            <div className="min-w-0 flex-1">
              <p className="font-medium">{t(`${k}.outdated_title`)}</p>
              <p className="mt-0.5 text-muted-foreground">
                {t(`${k}.outdated_body`, {
                  oldProvider: activeGen.provider,
                  oldModel: activeGen.model,
                  newProvider: configured.provider,
                  newModel: configured.model,
                })}
              </p>
            </div>
          </div>
        )}
      </section>

      {/* Generations */}
      <section className="rounded-2xl border border-border/70 bg-card">
        <div className="border-b border-border/60 px-5 py-3.5">
          <h2 className="text-base font-semibold">{t(`${k}.generations_title`)}</h2>
          <p className="mt-0.5 text-xs text-muted-foreground">{t(`${k}.generations_hint`)}</p>
        </div>
        {gens.length === 0 ? (
          <p className="px-4 py-6 text-center text-sm text-muted-foreground">{t(`${k}.no_generations`)}</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead>
                <tr className="border-b border-border/60 text-xs font-medium uppercase tracking-wider text-muted-foreground">
                  <th className="px-4 py-2.5" scope="col">{t(`${k}.col_gen`)}</th>
                  <th className="px-3 py-2.5" scope="col">{t(`${k}.col_status`)}</th>
                  <th className="px-3 py-2.5" scope="col">{t(`${k}.col_model`)}</th>
                  <th className="px-3 py-2.5" scope="col">{t(`${k}.col_documents`)}</th>
                  <th className="px-3 py-2.5" scope="col">{t(`${k}.col_created`)}</th>
                  <th className="px-3 py-2.5 text-right" scope="col">
                    <span className="sr-only">{t(`${k}.col_actions`)}</span>
                  </th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border/40">
                {gens.map((g) => {
                  const isActive = g.generation === dataset.active_generation;
                  const canActivate = canWrite && g.status === "building";
                  const canCancel = canWrite && g.status === "building";
                  return (
                    <tr key={g.id || g.generation}>
                      <td className="px-4 py-3 font-mono text-xs">
                        #{g.generation}
                        {isActive && <span className="ml-1.5 rounded bg-success/12 px-1.5 py-0.5 text-[10px] font-sans font-medium text-success">{t(`${k}.current`)}</span>}
                      </td>
                      <td className="px-3 py-3">
                        <span className={cn("inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-medium ring-1 ring-inset", generationStatusTone(g.status))}>
                          {g.status === "building" && <Loader2 className="h-3 w-3 animate-spin" aria-hidden />}
                          {t(`admin_datasets.gen_status.${g.status}`)}
                        </span>
                      </td>
                      <td className="px-3 py-3 text-xs text-muted-foreground">
                        <span className="block text-foreground">{g.provider} · {g.model}</span>
                        <span>dim {g.dimension || "—"} · {g.collection}</span>
                      </td>
                      <td className="px-3 py-3 text-xs tabular-nums text-muted-foreground">
                        {g.documents_done ?? 0}/{g.documents_total ?? 0}
                        {(g.documents_failed ?? 0) > 0 && (
                          <span className="block text-warning">{t(`${k}.failed_count`, { count: g.documents_failed })}</span>
                        )}
                      </td>
                      <td className="px-3 py-3 text-xs text-muted-foreground">
                        <span className="block">{formatDate(g.created_at)}</span>
                        {g.activated_at && <span className="block">{t(`${k}.activated_at`, { when: formatDate(g.activated_at) })}</span>}
                      </td>
                      <td className="px-3 py-3">
                        <div className="flex justify-end gap-1">
                          {canActivate && (
                            <button
                              type="button"
                              className={ghostBtn}
                              disabled={busyGen === g.generation || reindexing}
                              onClick={() => void activateGeneration(g, false)}
                              title={t(`${k}.activate`)}
                              aria-label={t(`${k}.activate`)}
                            >
                              {busyGen === g.generation ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden /> : <CheckCircle2 className="h-4 w-4" aria-hidden />}
                            </button>
                          )}
                          {canCancel && (
                            <button
                              type="button"
                              className={cn(ghostBtn, "hover:text-destructive")}
                              disabled={busyGen === g.generation}
                              onClick={() => setCancelGen(g)}
                              title={t(`${k}.cancel_reindex`)}
                              aria-label={t(`${k}.cancel_reindex`)}
                            >
                              <Ban className="h-4 w-4" aria-hidden />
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
      </section>

      {/* Danger zone */}
      {canWrite && (
        <section className="flex flex-wrap items-center gap-3 rounded-2xl border border-destructive/25 bg-destructive/[0.04] p-5">
          <div className="min-w-0 flex-1">
            <h2 className="text-base font-semibold">{t(`${k}.danger_title`)}</h2>
            <p className="mt-0.5 text-xs text-muted-foreground">{t(`${k}.danger_hint`)}</p>
          </div>
          <button type="button" className={dangerBtn} onClick={() => setToDelete(true)}>
            <Trash2 className="h-3.5 w-3.5" aria-hidden />
            {t("admin_datasets.delete.action")}
          </button>
        </section>
      )}

      {/* Cancel generation confirmation */}
      {cancelGen && (
        <Dialog
          title={t(`${k}.cancel_title`)}
          closeLabel={t(`${k}.close`)}
          onClose={() => setCancelGen(null)}
        >
          <div className="flex flex-col gap-4">
            <p className="text-sm text-muted-foreground">{t(`${k}.cancel_body`, { gen: cancelGen.generation })}</p>
            <div className="flex justify-end gap-2">
              <button type="button" className={ghostBtn} onClick={() => setCancelGen(null)}>
                {t(`${k}.close`)}
              </button>
              <button
                type="button"
                className={dangerBtn}
                disabled={busyGen === cancelGen.generation}
                onClick={() => void cancelGeneration(cancelGen)}
              >
                {busyGen === cancelGen.generation ? <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden /> : <Ban className="h-3.5 w-3.5" aria-hidden />}
                {t(`${k}.cancel_reindex`)}
              </button>
            </div>
          </div>
        </Dialog>
      )}

      {/* Force activate confirmation (409 generation_has_failures) */}
      {forceGen && (
        <Dialog
          title={t(`${k}.force_title`)}
          closeLabel={t(`${k}.close`)}
          onClose={() => setForceGen(null)}
        >
          <div className="flex flex-col gap-4">
            <p className="text-sm text-muted-foreground">
              {t(`${k}.force_body`, { gen: forceGen.gen.generation, failed: forceGen.failed })}
            </p>
            <div className="flex justify-end gap-2">
              <button type="button" className={ghostBtn} onClick={() => setForceGen(null)}>
                {t(`${k}.close`)}
              </button>
              <button
                type="button"
                className={dangerBtn}
                disabled={busyGen === forceGen.gen.generation}
                onClick={() => void activateGeneration(forceGen.gen, true)}
              >
                {busyGen === forceGen.gen.generation ? <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden /> : <CheckCircle2 className="h-3.5 w-3.5" aria-hidden />}
                {t(`${k}.force_activate`)}
              </button>
            </div>
          </div>
        </Dialog>
      )}

      {canWrite && toDelete && (
        <DeleteDialog
          name={dataset.name}
          busy={deleting}
          ns="admin_datasets.delete"
          t={(key, vars) => t(key, { ...vars, name: nameSlot })}
          onConfirm={() => void removeDataset()}
          onClose={() => setToDelete(false)}
        />
      )}
    </div>
  );
}
