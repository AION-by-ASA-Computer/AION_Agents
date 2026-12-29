"use client";

/**
 * Per-project model overrides dialog (embedding, rerank, OCR) for the project
 * files section. The values apply only to this project's hidden store; global
 * settings are unchanged. The UI never shows the word "dataset".
 *
 * API keys are masked by the backend as "***": leaving the field untouched
 * keeps the stored secret, clearing it removes the secret, any other value
 * replaces it. Saving an embedding change may start a background reindex.
 */

import { useCallback, useEffect, useState, type ReactNode } from "react";
import { AlertTriangle, Check, Loader2, Save, Settings2, Zap } from "lucide-react";

import { ModalShell } from "@/components/my-profiles/ModalShell";
import { fieldCls, primaryBtn, secondaryBtn } from "@/components/projects/project-ui";
import { cn } from "@/lib/cn";
import { useStoredToken, useStoredUserId } from "@/lib/auth/use-stored-auth";
import {
  getProjectModelSettings,
  probeProjectModelSettings,
  ProjectsError,
  updateProjectModelSettings,
  type ProjectModelMode,
  type ProjectModelSettings,
  type ProjectModelSettingsPut,
} from "@/lib/api/projects";
import { useT } from "@/lib/i18n/use-t";
import { errorText, type Translate } from "./document-utils";

type SectionForm = {
  mode: ProjectModelMode;
  base_url: string;
  model: string;
  api_key: string;
  api_key_touched: boolean;
  has_api_key: boolean;
};

type EmbeddingForm = SectionForm & { provider: string };

type Forms = {
  embedding: EmbeddingForm;
  rerank: SectionForm;
  ocr: SectionForm;
};

type SaveNotice = {
  reindexStarted: boolean;
  reindexError: string | null;
};

function normMode(mode: string | undefined): ProjectModelMode {
  return mode === "custom" ? "custom" : "default";
}

function formsFrom(settings: ProjectModelSettings): Forms {
  return {
    embedding: {
      mode: normMode(settings.embedding?.mode),
      provider: settings.embedding?.provider || "openai",
      base_url: settings.embedding?.base_url || "",
      model: settings.embedding?.model || "",
      api_key: "",
      api_key_touched: false,
      has_api_key: Boolean(settings.embedding?.has_api_key),
    },
    rerank: {
      mode: normMode(settings.rerank?.mode),
      base_url: settings.rerank?.base_url || "",
      model: settings.rerank?.model || "",
      api_key: "",
      api_key_touched: false,
      has_api_key: Boolean(settings.rerank?.has_api_key),
    },
    ocr: {
      mode: normMode(settings.ocr?.mode),
      base_url: settings.ocr?.base_url || "",
      model: settings.ocr?.model || "",
      api_key: "",
      api_key_touched: false,
      has_api_key: Boolean(settings.ocr?.has_api_key),
    },
  };
}

const PROVIDERS: { value: string; label: string }[] = [
  { value: "openai", label: "OpenAI" },
  { value: "vllm", label: "vLLM" },
  { value: "ollama", label: "Ollama" },
  { value: "google", label: "Google" },
];

type ModelSection = "embedding" | "rerank" | "ocr";

type ProbeState = {
  probing: boolean;
  tested: boolean;
  manual: boolean;
  ids: string[];
  latency: number | null;
  error: string | null;
  warning: string | null;
};

const EMPTY_PROBE: ProbeState = {
  probing: false,
  tested: false,
  manual: false,
  ids: [],
  latency: null,
  error: null,
  warning: null,
};

const EMBEDDING_MODEL_RE = /embed/i;
const RERANK_MODEL_RE = /rerank|cross[-_]?encoder|bge[-_]?reranker|jina.*rerank|qwen.*rerank/i;
const OCR_MODEL_RE = /ocr|glm-ocr|vision|pixtral|qwen.*vl|llava/i;

function filterModels(section: ModelSection, ids: string[]): string[] {
  if (section === "embedding") {
    const filtered = ids.filter((id) => EMBEDDING_MODEL_RE.test(id));
    return filtered.length ? filtered : ids;
  }
  if (section === "rerank") {
    const filtered = ids.filter((id) => RERANK_MODEL_RE.test(id));
    return filtered.length ? filtered : ids;
  }
  const filtered = ids.filter((id) => OCR_MODEL_RE.test(id));
  return filtered.length ? filtered : ids;
}

/** Normalize a pasted service URL to the base used for GET /models. */
function probeBaseUrl(section: ModelSection, raw: string): string {
  let base = (raw || "").trim().replace(/\/$/, "");
  if (!base) return "";
  if (section === "embedding") base = base.replace(/\/embeddings$/i, "");
  if (section === "rerank") base = base.replace(/\/(rerank|models)$/i, "");
  if (section === "ocr") base = base.replace(/\/chat\/completions$/i, "");
  return base.replace(/\/$/, "");
}

/** Normalize the probed base back to the endpoint stored in settings. */
function serviceUrl(section: ModelSection, base: string): string {
  let url = (base || "").trim().replace(/\/$/, "");
  if (!url) return "";
  if (section === "embedding") {
    return /\/embeddings$/i.test(url) ? url : `${url}/embeddings`;
  }
  if (section === "rerank") {
    url = url.replace(/\/models$/i, "");
    return /\/rerank$/i.test(url) ? url : `${url}/rerank`;
  }
  return url.replace(/\/chat\/completions$/i, "");
}

function initialProbes(forms: Forms): Record<ModelSection, ProbeState> {
  const seed = (section: ModelSection): ProbeState =>
    forms[section].mode === "custom" && forms[section].model.trim()
      ? {
          probing: false,
          tested: true,
          manual: true,
          ids: [forms[section].model.trim()],
          latency: null,
          error: null,
          warning: null,
        }
      : { ...EMPTY_PROBE };
  return { embedding: seed("embedding"), rerank: seed("rerank"), ocr: seed("ocr") };
}

const BASE_URL_PLACEHOLDER: Record<string, string> = {
  openai: "https://api.openai.com/v1/embeddings",
  vllm: "http://localhost:8000/v1/embeddings",
  ollama: "http://localhost:11434/v1/embeddings",
  google: "https://generativelanguage.googleapis.com/v1beta/models",
};

function sectionLabel(t: Translate, section: string): string {
  if (section === "embedding") return t("projects_ws.docs_models_embedding");
  if (section === "rerank") return t("projects_ws.docs_models_rerank");
  if (section === "ocr") return t("projects_ws.docs_models_ocr");
  return section;
}

function fieldLabel(t: Translate, field: string): string {
  const [section, name] = field.split(".");
  if (!name) return sectionLabel(t, field);
  const nameKey =
    name === "base_url"
      ? "projects_ws.docs_models_base_url"
      : name === "model"
        ? "projects_ws.docs_models_model"
        : name === "provider"
          ? "projects_ws.docs_models_provider"
          : name === "mode"
            ? "projects_ws.docs_models_mode"
            : name === "api_key"
              ? "projects_ws.docs_models_api_key"
              : "";
  const part = nameKey ? t(nameKey) : name;
  return `${sectionLabel(t, section)} · ${part}`;
}

function modelSettingsErrorText(t: Translate, err: unknown): string {
  if (err instanceof ProjectsError && err.code === "invalid_model_settings") {
    const field = String(err.details?.field ?? "").trim();
    return field
      ? t("projects_ws.docs_models_err_invalid", { field: fieldLabel(t, field) })
      : t("projects_ws.docs_models_err_invalid_generic");
  }
  return errorText(t, err);
}

function joinParts(parts: Array<string | null | undefined>): string {
  return parts
    .map((p) => (p ?? "").trim())
    .filter(Boolean)
    .join(" · ");
}

function sourceText(t: Translate, source?: string): string {
  return source === "custom"
    ? t("projects_ws.docs_models_source_custom")
    : t("projects_ws.docs_models_source_default");
}

function ModeToggle({
  label,
  mode,
  onChange,
}: {
  label: string;
  mode: ProjectModelMode;
  onChange: (mode: ProjectModelMode) => void;
}) {
  const t = useT();
  return (
    <div
      role="group"
      aria-label={label}
      className="inline-flex shrink-0 rounded-xl border border-border/70 bg-muted/30 p-0.5"
    >
      {(["default", "custom"] as const).map((m) => (
        <button
          key={m}
          type="button"
          aria-pressed={mode === m}
          onClick={() => onChange(m)}
          className={cn(
            "focus-ring cursor-pointer rounded-lg px-2.5 py-1 text-[11px] font-semibold transition",
            mode === m
              ? "bg-background text-foreground shadow-xs"
              : "text-muted-foreground hover:text-foreground",
          )}
        >
          {m === "default" ? t("projects_ws.docs_models_default") : t("projects_ws.docs_models_custom")}
        </button>
      ))}
    </div>
  );
}

function SectionCard({
  title,
  description,
  hint,
  mode,
  onModeChange,
  effective,
  children,
}: {
  title: string;
  description: string;
  hint: string;
  mode: ProjectModelMode;
  onModeChange: (mode: ProjectModelMode) => void;
  effective: string;
  children: ReactNode;
}) {
  const t = useT();
  return (
    <section className="space-y-3 rounded-2xl border border-border/70 bg-background/40 p-4">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0 flex-1 space-y-1">
          <h3 className="text-sm font-semibold text-foreground">{title}</h3>
          <p className="text-xs text-muted-foreground">{description}</p>
        </div>
        <ModeToggle label={`${title} ${t("projects_ws.docs_models_mode")}`} mode={mode} onChange={onModeChange} />
      </div>

      <div className="rounded-xl border border-border/60 bg-muted/20 px-3 py-2 text-[11px] text-muted-foreground">
        <span className="font-semibold text-foreground">{t("projects_ws.docs_models_effective")}: </span>
        {effective}
      </div>

      {mode === "custom" ? <div className="grid gap-3 sm:grid-cols-2">{children}</div> : null}

      <p className="text-[11px] text-muted-foreground">{hint}</p>
    </section>
  );
}

function LabeledField({
  label,
  wide = false,
  children,
}: {
  label: string;
  wide?: boolean;
  children: ReactNode;
}) {
  return (
    <label className={cn("block space-y-1.5", wide && "sm:col-span-2")}>
      <span className="text-xs font-medium text-muted-foreground">{label}</span>
      {children}
    </label>
  );
}

function ApiKeyField({
  label,
  hint,
  value,
  hasStoredKey,
  touched,
  onClear,
  onChange,
}: {
  label: string;
  hint: string;
  value: string;
  hasStoredKey: boolean;
  touched: boolean;
  onClear: () => void;
  onChange: (value: string) => void;
}) {
  const t = useT();
  const showClear = hasStoredKey && (!touched || value !== "");
  return (
    <div className="space-y-1.5 sm:col-span-2">
      <div className="flex items-end gap-2">
        <label className="block min-w-0 flex-1 space-y-1.5">
          <span className="text-xs font-medium text-muted-foreground">{label}</span>
          <input
            type="password"
            autoComplete="new-password"
            value={value}
            onChange={(e) => onChange(e.target.value)}
            placeholder={hasStoredKey ? "***" : ""}
            className={fieldCls}
          />
        </label>
        {showClear ? (
          <button
            type="button"
            className={cn(secondaryBtn, "shrink-0 px-2.5 py-2 text-[11px]")}
            onClick={onClear}
          >
            {t("projects_ws.docs_models_api_key_clear")}
          </button>
        ) : null}
      </div>
      <p className="text-[11px] text-muted-foreground">{hint}</p>
    </div>
  );
}

function ModelProbeBox({
  probe,
  onProbe,
  value,
  onChange,
  placeholder,
  label,
}: {
  probe: ProbeState;
  onProbe: () => void;
  value: string;
  onChange: (value: string) => void;
  placeholder: string;
  label: string;
}) {
  const t = useT();
  return (
    <div className="space-y-3 sm:col-span-2">
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          className={cn(secondaryBtn, "px-3 py-2 text-xs")}
          disabled={probe.probing}
          onClick={onProbe}
        >
          {probe.probing ? (
            <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />
          ) : (
            <Zap className="h-3.5 w-3.5" aria-hidden />
          )}
          {t(probe.probing ? "projects_ws.docs_models_probe_testing" : "projects_ws.docs_models_probe_test")}
        </button>
        {probe.tested && probe.latency != null ? (
          <span className="text-[11px] text-emerald-700 dark:text-emerald-300">
            {t(
              probe.ids.length > 0
                ? "projects_ws.docs_models_probe_ok"
                : "projects_ws.docs_models_probe_ok_manual",
              { ms: probe.latency, count: probe.ids.length },
            )}
          </span>
        ) : null}
      </div>
      {probe.error ? (
        <p role="alert" className="text-[11px] text-destructive">
          {probe.error}
        </p>
      ) : null}
      {probe.warning ? (
        <p className="text-[11px] text-amber-700 dark:text-amber-300">{probe.warning}</p>
      ) : null}
      {!probe.tested ? (
        <p className="text-[11px] text-muted-foreground">
          {t("projects_ws.docs_models_probe_before")}
        </p>
      ) : probe.manual ? (
        <LabeledField label={t("projects_ws.docs_models_model_manual")} wide>
          <input
            type="text"
            value={value}
            onChange={(e) => onChange(e.target.value)}
            placeholder={placeholder}
            className={fieldCls}
          />
          <span className="block text-[11px] text-muted-foreground">
            {t("projects_ws.docs_models_probe_manual_hint")}
          </span>
        </LabeledField>
      ) : (
        <LabeledField label={label} wide>
          <select
            value={value}
            aria-label={label}
            onChange={(e) => onChange(e.target.value)}
            className={cn(fieldCls, "cursor-pointer")}
          >
            {probe.ids.map((id) => (
              <option key={id} value={id}>
                {id}
              </option>
            ))}
          </select>
        </LabeledField>
      )}
    </div>
  );
}

export function ProjectModelsDialog({
  slug,
  onClose,
  onSaved,
}: {
  slug: string;
  onClose: () => void;
  /** Called after a successful save so the files list can refresh. */
  onSaved: () => void | Promise<void>;
}) {
  const t = useT();
  const userId = useStoredUserId();
  const token = useStoredToken();

  const [settings, setSettings] = useState<ProjectModelSettings | null>(null);
  const [forms, setForms] = useState<Forms | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [notice, setNotice] = useState<SaveNotice | null>(null);
  const [probes, setProbes] = useState<Record<ModelSection, ProbeState>>({
    embedding: { ...EMPTY_PROBE },
    rerank: { ...EMPTY_PROBE },
    ocr: { ...EMPTY_PROBE },
  });

  const load = useCallback(async () => {
    if (!userId) {
      setLoading(false);
      return;
    }
    setLoading(true);
    setLoadError(null);
    try {
      const res = await getProjectModelSettings(userId, slug, token);
      setSettings(res);
      const loaded = formsFrom(res);
      setForms(loaded);
      setProbes(initialProbes(loaded));
    } catch (err) {
      setLoadError(modelSettingsErrorText(t, err));
    } finally {
      setLoading(false);
    }
  }, [userId, slug, token, t]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- load settings on mount / slug change
    void load();
  }, [load]);

  const patchForm = <K extends keyof Forms>(section: K, patch: Partial<Forms[K]>) => {
    setNotice(null);
    setSaveError(null);
    setForms((prev) => (prev ? { ...prev, [section]: { ...prev[section], ...patch } } : prev));
  };

  const patchProbe = (section: ModelSection, patch: Partial<ProbeState>) => {
    setProbes((prev) => ({ ...prev, [section]: { ...prev[section], ...patch } }));
  };

  /** Endpoint/key edits invalidate discovery and clear the picked model. */
  const resetProbeFor = (section: ModelSection) => {
    setProbes((prev) => ({ ...prev, [section]: { ...EMPTY_PROBE } }));
    setForms((prev) => (prev ? { ...prev, [section]: { ...prev[section], model: "" } } : prev));
  };

  const probeSection = async (section: ModelSection) => {
    if (!forms || !userId) return;
    const sectionForm = forms[section];
    const base = probeBaseUrl(section, sectionForm.base_url);
    if (!base) {
      patchProbe(section, { error: t("projects_ws.docs_models_probe_err_url") });
      return;
    }
    if (!/^https?:\/\//i.test(base)) {
      patchProbe(section, { error: t("projects_ws.docs_models_probe_err_url_invalid") });
      return;
    }
    patchProbe(section, { probing: true, error: null, warning: null, latency: null });
    try {
      const res = await probeProjectModelSettings(
        userId,
        slug,
        {
          section,
          base_url: base,
          provider: section === "embedding" ? forms.embedding.provider : undefined,
          api_key: sectionForm.api_key_touched
            ? sectionForm.api_key
            : sectionForm.has_api_key
              ? "***"
              : "",
        },
        token,
      );
      const allIds = (res.models?.data ?? []).map((m) => m.id).filter(Boolean);
      const ids = filterModels(section, allIds);
      const picked = ids[0] ?? "";
      const normalized = serviceUrl(section, res.base_url || base);
      setForms((prev) =>
        prev
          ? {
              ...prev,
              [section]: { ...prev[section], base_url: normalized, model: picked },
            }
          : prev,
      );
      patchProbe(section, {
        probing: false,
        tested: true,
        manual: ids.length === 0,
        ids,
        latency: res.latency_ms ?? null,
        error: null,
        warning: res.warning ?? null,
      });
    } catch (err) {
      patchProbe(section, {
        ...EMPTY_PROBE,
        error: modelSettingsErrorText(t, err),
      });
    }
  };

  const save = async () => {
    if (!forms || !userId) return;
    setSaving(true);
    setSaveError(null);
    setNotice(null);
    const body: ProjectModelSettingsPut = {
      embedding: {
        mode: forms.embedding.mode,
        provider: forms.embedding.provider,
        base_url: forms.embedding.base_url.trim(),
        model: forms.embedding.model.trim(),
        api_key: forms.embedding.api_key_touched
          ? forms.embedding.api_key
          : forms.embedding.has_api_key
            ? "***"
            : "",
      },
      rerank: {
        mode: forms.rerank.mode,
        base_url: forms.rerank.base_url.trim(),
        model: forms.rerank.model.trim(),
        api_key: forms.rerank.api_key_touched
          ? forms.rerank.api_key
          : forms.rerank.has_api_key
            ? "***"
            : "",
      },
      ocr: {
        mode: forms.ocr.mode,
        base_url: forms.ocr.base_url.trim(),
        model: forms.ocr.model.trim(),
        api_key: forms.ocr.api_key_touched
          ? forms.ocr.api_key
          : forms.ocr.has_api_key
            ? "***"
            : "",
      },
    };
    try {
      const res = await updateProjectModelSettings(userId, slug, body, token);
      setSettings(res);
      setForms(formsFrom(res));
      setNotice({
        reindexStarted: Boolean(res.reindex_started),
        reindexError: res.reindex_error ?? null,
      });
      try {
        await onSaved();
      } catch {
        /* refresh failure does not undo the saved settings */
      }
    } catch (err) {
      setSaveError(modelSettingsErrorText(t, err));
    } finally {
      setSaving(false);
    }
  };

  const effEmb = settings?.effective_embedding ?? {};
  const effRerank = settings?.effective_rerank ?? {};
  const effOcr = settings?.effective_ocr ?? {};

  const embEffective =
    joinParts([
      sourceText(t, effEmb.source),
      effEmb.provider,
      effEmb.model,
      effEmb.base_url,
      effEmb.builtin ? t("projects_ws.docs_models_builtin") : "",
    ]) || t("projects_ws.docs_models_not_configured");

  const rerankEffective =
    joinParts([
      sourceText(t, effRerank.source),
      effRerank.model,
      effRerank.base_url,
      effRerank.configured ? "" : t("projects_ws.docs_models_not_configured"),
    ]) || t("projects_ws.docs_models_not_configured");

  const ocrEffective =
    joinParts([
      sourceText(t, effOcr.source),
      effOcr.model,
      effOcr.base_url,
      effOcr.configured ? "" : t("projects_ws.docs_models_not_configured"),
      effOcr.api_key_set ? t("projects_ws.docs_models_api_key_set") : "",
    ]) || t("projects_ws.docs_models_not_configured");

  return (
    <ModalShell
      wide
      icon={<Settings2 className="h-5 w-5" aria-hidden />}
      title={t("projects_ws.docs_models_title")}
      subtitle={t("projects_ws.docs_models_subtitle")}
      closeLabel={t("btn.close")}
      onClose={onClose}
      footer={
        <>
          <button type="button" className={secondaryBtn} onClick={onClose}>
            {t("btn.close")}
          </button>
          <button
            type="button"
            className={primaryBtn}
            disabled={saving || loading || !forms}
            onClick={() => void save()}
          >
            {saving ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />
            ) : (
              <Save className="h-3.5 w-3.5" aria-hidden />
            )}
            {t("btn.save")}
          </button>
        </>
      }
    >
      <div className="space-y-4">
        <div className="flex flex-wrap items-center gap-2">
          <span className="rounded-full border border-primary/25 bg-primary/10 px-2.5 py-0.5 text-[11px] font-semibold text-primary">
            {t("projects_ws.docs_models_scope")}
          </span>
        </div>

        {loading ? (
          <div className="flex items-center gap-2 py-8 text-xs text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
            {t("projects_ws.docs_models_loading")}
          </div>
        ) : loadError ? (
          <div className="space-y-3">
            <p className="rounded-xl border border-destructive/30 bg-destructive/5 px-3 py-2 text-xs text-destructive">
              {loadError}
            </p>
            <button type="button" className={secondaryBtn} onClick={() => void load()}>
              {t("projects_ws.docs_models_retry")}
            </button>
          </div>
        ) : forms && settings ? (
          <>
            {settings.embedding_outdated ? (
              <p className="flex items-start gap-2 rounded-xl border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-900 dark:text-amber-100">
                <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
                <span className="min-w-0 flex-1">{t("projects_ws.docs_models_embedding_outdated")}</span>
              </p>
            ) : null}

            {saveError ? (
              <p
                role="alert"
                className="rounded-xl border border-destructive/30 bg-destructive/5 px-3 py-2 text-xs text-destructive"
              >
                {saveError}
              </p>
            ) : null}

            {notice ? (
              <div className="space-y-2 text-xs">
                <p className="flex items-start gap-2 rounded-xl border border-emerald-500/30 bg-emerald-500/10 px-3 py-2 text-emerald-900 dark:text-emerald-100">
                  <Check className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
                  <span className="min-w-0 flex-1">{t("projects_ws.docs_models_saved")}</span>
                </p>
                {notice.reindexStarted ? (
                  <p className="rounded-xl border border-sky-500/30 bg-sky-500/10 px-3 py-2 text-sky-900 dark:text-sky-100">
                    {t("projects_ws.docs_models_reindex_started")}
                  </p>
                ) : null}
                {notice.reindexError ? (
                  <p className="rounded-xl border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-amber-900 dark:text-amber-100">
                    {t("projects_ws.docs_models_reindex_error", { code: notice.reindexError })}
                  </p>
                ) : null}
              </div>
            ) : null}

            <SectionCard
              title={t("projects_ws.docs_models_embedding")}
              description={t("projects_ws.docs_models_embedding_desc")}
              hint={t("projects_ws.docs_models_embedding_hint")}
              mode={forms.embedding.mode}
              onModeChange={(mode) => patchForm("embedding", { mode })}
              effective={embEffective}
            >
              <LabeledField label={t("projects_ws.docs_models_provider")}>
                <select
                  value={forms.embedding.provider}
                  aria-label={t("projects_ws.docs_models_provider")}
                  onChange={(e) => {
                    patchForm("embedding", { provider: e.target.value });
                    resetProbeFor("embedding");
                  }}
                  className={cn(fieldCls, "cursor-pointer")}
                >
                  {PROVIDERS.map((p) => (
                    <option key={p.value} value={p.value}>
                      {p.label}
                    </option>
                  ))}
                </select>
              </LabeledField>
              <LabeledField label={t("projects_ws.docs_models_base_url")}>
                <input
                  type="url"
                  value={forms.embedding.base_url}
                  onChange={(e) => {
                    patchForm("embedding", { base_url: e.target.value });
                    resetProbeFor("embedding");
                  }}
                  placeholder={BASE_URL_PLACEHOLDER[forms.embedding.provider] ?? BASE_URL_PLACEHOLDER.openai}
                  className={fieldCls}
                />
              </LabeledField>
              <ApiKeyField
                label={t("projects_ws.docs_models_api_key")}
                hint={t("projects_ws.docs_models_api_key_hint")}
                value={forms.embedding.api_key}
                hasStoredKey={forms.embedding.has_api_key}
                touched={forms.embedding.api_key_touched}
                onClear={() => patchForm("embedding", { api_key: "", api_key_touched: true })}
                onChange={(api_key) => {
                  patchForm("embedding", { api_key, api_key_touched: true });
                  resetProbeFor("embedding");
                }}
              />
              <ModelProbeBox
                probe={probes.embedding}
                onProbe={() => void probeSection("embedding")}
                value={forms.embedding.model}
                onChange={(model) => patchForm("embedding", { model })}
                placeholder="text-embedding-3-small"
                label={t("projects_ws.docs_models_model")}
              />
            </SectionCard>

            <SectionCard
              title={t("projects_ws.docs_models_rerank")}
              description={t("projects_ws.docs_models_rerank_desc")}
              hint={t("projects_ws.docs_models_rerank_hint")}
              mode={forms.rerank.mode}
              onModeChange={(mode) => patchForm("rerank", { mode })}
              effective={rerankEffective}
            >
              <LabeledField label={t("projects_ws.docs_models_base_url")} wide>
                <input
                  type="url"
                  value={forms.rerank.base_url}
                  onChange={(e) => {
                    patchForm("rerank", { base_url: e.target.value });
                    resetProbeFor("rerank");
                  }}
                  placeholder="http://vllm.example.local:8000/reranker/v1/models"
                  className={fieldCls}
                />
              </LabeledField>
              <ApiKeyField
                label={t("projects_ws.docs_models_api_key")}
                hint={t("projects_ws.docs_models_api_key_hint")}
                value={forms.rerank.api_key}
                hasStoredKey={forms.rerank.has_api_key}
                touched={forms.rerank.api_key_touched}
                onClear={() => patchForm("rerank", { api_key: "", api_key_touched: true })}
                onChange={(api_key) => {
                  patchForm("rerank", { api_key, api_key_touched: true });
                  resetProbeFor("rerank");
                }}
              />
              <ModelProbeBox
                probe={probes.rerank}
                onProbe={() => void probeSection("rerank")}
                value={forms.rerank.model}
                onChange={(model) => patchForm("rerank", { model })}
                placeholder="qwen3-reranker"
                label={t("projects_ws.docs_models_model")}
              />
            </SectionCard>

            <SectionCard
              title={t("projects_ws.docs_models_ocr")}
              description={t("projects_ws.docs_models_ocr_desc")}
              hint={t("projects_ws.docs_models_ocr_hint")}
              mode={forms.ocr.mode}
              onModeChange={(mode) => patchForm("ocr", { mode })}
              effective={ocrEffective}
            >
              <LabeledField label={t("projects_ws.docs_models_base_url")} wide>
                <input
                  type="url"
                  value={forms.ocr.base_url}
                  onChange={(e) => {
                    patchForm("ocr", { base_url: e.target.value });
                    resetProbeFor("ocr");
                  }}
                  placeholder="http://localhost:8080/ocr"
                  className={fieldCls}
                />
              </LabeledField>
              <ApiKeyField
                label={t("projects_ws.docs_models_api_key")}
                hint={t("projects_ws.docs_models_api_key_hint")}
                value={forms.ocr.api_key}
                hasStoredKey={forms.ocr.has_api_key}
                touched={forms.ocr.api_key_touched}
                onClear={() => patchForm("ocr", { api_key: "", api_key_touched: true })}
                onChange={(api_key) => {
                  patchForm("ocr", { api_key, api_key_touched: true });
                  resetProbeFor("ocr");
                }}
              />
              <ModelProbeBox
                probe={probes.ocr}
                onProbe={() => void probeSection("ocr")}
                value={forms.ocr.model}
                onChange={(model) => patchForm("ocr", { model })}
                placeholder="glm-ocr"
                label={t("projects_ws.docs_models_model")}
              />
            </SectionCard>
          </>
        ) : null}
      </div>
    </ModalShell>
  );
}
