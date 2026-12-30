"use client";

import {
  embeddingProviderToProbeProvider,
  embeddingServiceUrlFromProbeBase,
  filterModelsForKind,
  modelIdsFromProbe,
  pickDefaultModel,
  probeBaseUrlFromRerankServiceUrl,
  probeBaseUrlFromServiceUrl,
  rerankServiceUrlFromProbeBase,
  runModelProbe,
  runRerankSettingsProbe,
} from "@/lib/llm-probe";
import { apiFetch } from "@/lib/api/headers";
import { apiBase } from "@/lib/api";
import { Select } from "@/components/ui/Select";
import { Field, FieldGrid, Group, ModelField, Mono, Note, ProbeBar, SecretInput, SectionHead, TextInput, useSettingsReadOnly } from "./ui";
import { useProbe } from "./useProbe";
import { K, type SectionCtx } from "./types";

const m = `${K}.memory`;
const s = `${K}.search`;
const LOCAL_HOSTS = ["localhost", "127.0.0.1", "host.docker.internal", "gateway.docker.internal"];

const URL_PLACEHOLDER: Record<string, string> = {
  google: "https://generativelanguage.googleapis.com/v1beta/models",
  ollama: "http://localhost:11434/v1/embeddings",
  vllm: "http://localhost:8000/v1/embeddings",
  openai: "https://api.openai.com/v1/embeddings",
};

/**
 * Settings section "Search models": the embedding model shared by long-term
 * memory and datasets, and the optional external reranker (connection probe discovers models).
 *
 * The embedding fields are the same runtime keys used before by the memory
 * section (`AION_EMBEDDING*`), now presented once with a note that changing
 * them requires reindexing datasets (blue/green generation in the Dataset page).
 * Without an embedding endpoint, or without a reranker endpoint, the backend
 * uses its built-in fallbacks.
 */
export function SearchModelsSection({ t, settings, set, setMany, notify }: SectionCtx) {
  const readOnly = useSettingsReadOnly();
  const provider = settings.AION_EMBEDDINGS_PROVIDER || "openai";
  const savedModel = (settings.AION_EMBEDDING_MODEL || "").trim();
  const savedUrl = (settings.AION_EMBEDDING_URL || "").trim();
  const probe = useProbe(savedModel && savedUrl ? savedModel : "");

  const rerankUrl = (settings.AION_RERANK_BASE_URL || "").trim();
  const rerankModel = (settings.AION_RERANK_MODEL || "").trim();
  const rerankConfigured = Boolean(rerankUrl && rerankModel);
  const rerankProbe = useProbe(rerankUrl && rerankModel ? rerankModel : "");

  const resetProbe = () => {
    probe.reset();
    set("AION_EMBEDDING_MODEL", "");
  };

  const changeProvider = (next: string) => {
    setMany({ AION_EMBEDDINGS_PROVIDER: next, AION_EMBEDDING_MODEL: "", AION_EMBEDDING_URL: "" });
    probe.reset();
  };

  const runProbe = async () => {
    const base = probeBaseUrlFromServiceUrl(settings.AION_EMBEDDING_URL || "");
    if (!base) return notify(t(`${m}.err_url`), "error");
    const selfHosted = provider === "vllm" || provider === "ollama";
    const key = (settings.AION_EMBEDDINGS_API_KEY || "").trim();
    if (provider !== "google" && !selfHosted && !key) {
      const host = base.replace(/^https?:\/\//i, "").split(/[/:]/)[0].toLowerCase();
      if (!LOCAL_HOSTS.includes(host) && !host.endsWith(".local") && !host.endsWith(".internal")) {
        return notify(t(`${m}.err_key`), "error");
      }
    }
    probe.setProbing(true);
    probe.setLatency(null);
    try {
      const result = await runModelProbe(apiFetch, apiBase(), {
        provider: embeddingProviderToProbeProvider(provider),
        api_base_url: base,
        api_key: key || null,
      });
      const all = modelIdsFromProbe(result);
      const ids = filterModelsForKind(all, "embedding");
      probe.setResult(result);
      probe.setIds(ids);
      probe.setTested(true);
      probe.setLatency(result.latency_ms);
      setMany({
        AION_EMBEDDING_URL: embeddingServiceUrlFromProbeBase(result.base_url || base),
        AION_EMBEDDING_MODEL: ids.length > 0 ? pickDefaultModel(all, "embedding") : settings.AION_EMBEDDING_MODEL || "",
      });
      probe.setManual(ids.length === 0);
      if (result.warning) notify(result.warning, "warning");
    } catch (err) {
      resetProbe();
      notify(err instanceof Error ? err.message : t(`${m}.err_test`), "error");
    } finally {
      probe.setProbing(false);
    }
  };

  const resetRerankProbe = () => {
    rerankProbe.reset();
    set("AION_RERANK_MODEL", "");
  };

  /**
   * Same flow as the embedding test: probe GET /models on the reranker
   * service (stripping /rerank or /models from the URL) and populate the
   * model picker with the discovered models. The API key is optional.
   */
  const runRerankProbe = async () => {
    const base = probeBaseUrlFromRerankServiceUrl(settings.AION_RERANK_BASE_URL || "");
    if (!base) return notify(t(`${m}.err_url`), "error");
    if (!/^https?:\/\//i.test(base)) return notify(t(`${m}.err_url`), "error");
    const rawKey = (settings.AION_RERANK_API_KEY || "").trim();
    rerankProbe.setProbing(true);
    rerankProbe.setLatency(null);
    try {
      // "***" tells the backend to reuse the saved AION_RERANK_API_KEY;
      // an empty value probes without auth (the API key is not required).
      const result = await runRerankSettingsProbe(apiFetch, apiBase(), {
        base_url: base,
        api_key: rawKey,
      });
      const all = modelIdsFromProbe(result);
      const ids = filterModelsForKind(all, "rerank");
      rerankProbe.setResult(result);
      rerankProbe.setIds(ids);
      rerankProbe.setTested(true);
      rerankProbe.setLatency(result.latency_ms);
      setMany({
        AION_RERANK_BASE_URL: rerankServiceUrlFromProbeBase(result.base_url || base),
        AION_RERANK_MODEL: ids.length > 0 ? pickDefaultModel(all, "rerank") : settings.AION_RERANK_MODEL || "",
      });
      rerankProbe.setManual(ids.length === 0);
      if (result.warning) notify(result.warning, "warning");
    } catch (err) {
      resetRerankProbe();
      notify(err instanceof Error ? err.message : t(`${m}.err_test`), "error");
    } finally {
      rerankProbe.setProbing(false);
    }
  };

  return (
    <div className="flex flex-col gap-5">
      <SectionHead title={t(`${s}.title`)} description={t(`${s}.description`)} />

      <Group title={t(`${m}.emb_title`)} description={t(`${m}.emb_description`)}>
        <div className="border-b border-border/60 px-5 pb-4 pt-4">
          <Note>
            {t(`${s}.emb_shared_note`)}{" "}
            {t(`${s}.emb_reindex_note`)}
          </Note>
        </div>
        {!(savedUrl && savedModel) && (
          <div className="border-b border-border/60 px-5 py-3">
            <Note tone="warn">{t(`${s}.emb_builtin_note`, { model: "paraphrase-multilingual-MiniLM-L12-v2" })}</Note>
          </div>
        )}
        <FieldGrid>
          <Field label={t(`${m}.provider`)} env="AION_EMBEDDINGS_PROVIDER">
            <Select
              value={provider}
              onChange={changeProvider}
              disabled={readOnly}
              aria-label={t(`${m}.provider`)}
              options={[
                { value: "openai", label: t(`${m}.p_openai`) },
                { value: "vllm", label: t(`${m}.p_vllm`) },
                { value: "ollama", label: "Ollama" },
                { value: "google", label: "Google" },
              ]}
            />
          </Field>

          <Field label={t(`${m}.url`)} env="AION_EMBEDDING_URL" hint={<>{t(`${m}.url_hint_a`)} <Mono>/v1/embeddings</Mono> {t(`${m}.url_hint_b`)}</>}>
            <TextInput
              value={settings.AION_EMBEDDING_URL || ""}
              mono
              onChange={(v) => {
                set("AION_EMBEDDING_URL", v);
                resetProbe();
              }}
              placeholder={URL_PLACEHOLDER[provider] ?? URL_PLACEHOLDER.openai}
            />
          </Field>

          {provider !== "google" && (
            <Field label={t(`${m}.api_key`)} env="AION_EMBEDDINGS_API_KEY" wide>
              <SecretInput
                value={settings.AION_EMBEDDINGS_API_KEY || ""}
                onChange={(v) => {
                  set("AION_EMBEDDINGS_API_KEY", v);
                  resetProbe();
                }}
                placeholder={provider === "vllm" || provider === "ollama" ? t(`${m}.api_key_optional`) : t(`${m}.api_key_ph`)}
                showLabel={t(`${K}.show_secret`)}
                hideLabel={t(`${K}.hide_secret`)}
              />
            </Field>
          )}

          <ProbeBar
            probing={probe.probing}
            onProbe={() => void runProbe()}
            label={t(`${m}.test`)}
            ok={probe.tested && probe.latency != null}
            okText={t(probe.ids.length > 0 ? `${m}.test_ok` : `${m}.test_ok_manual`, { ms: probe.latency ?? 0, count: probe.ids.length })}
          />

          <ModelField
            label={t(`${m}.model`)}
            manualLabel={t(`${m}.model_manual`)}
            tested={probe.tested}
            manual={probe.manual}
            ids={probe.ids}
            value={settings.AION_EMBEDDING_MODEL || ""}
            onChange={(v) => set("AION_EMBEDDING_MODEL", v)}
            hintBefore={t(`${m}.model_before`)}
            manualPlaceholder="text-embedding-3-small"
          />
        </FieldGrid>
      </Group>

      <Group title={t(`${s}.rerank_title`)} description={t(`${s}.rerank_description`)}>
        {!rerankConfigured && (
          <div className="border-b border-border/60 px-5 py-3">
            <Note>{t(`${s}.rerank_builtin_note`)}</Note>
          </div>
        )}
        <FieldGrid>
          <Field label={t(`${s}.rerank_url`)} env="AION_RERANK_BASE_URL" hint={t(`${s}.rerank_url_hint`)} wide>
            <TextInput
              value={settings.AION_RERANK_BASE_URL || ""}
              mono
              onChange={(v) => {
                set("AION_RERANK_BASE_URL", v);
                resetRerankProbe();
              }}
              placeholder="http://vllm.example.local:8000/reranker/v1/models"
            />
          </Field>
          <Field label={t(`${s}.rerank_api_key`)} env="AION_RERANK_API_KEY" wide hint={t(`${s}.rerank_api_key_hint`)}>
            <SecretInput
              value={settings.AION_RERANK_API_KEY || ""}
              onChange={(v) => {
                set("AION_RERANK_API_KEY", v);
                resetRerankProbe();
              }}
              placeholder={t(`${s}.rerank_api_key_ph`)}
              showLabel={t(`${K}.show_secret`)}
              hideLabel={t(`${K}.hide_secret`)}
            />
          </Field>

          <ProbeBar
            probing={rerankProbe.probing}
            onProbe={() => void runRerankProbe()}
            label={t(`${m}.test`)}
            ok={rerankProbe.tested && rerankProbe.latency != null}
            okText={t(rerankProbe.ids.length > 0 ? `${m}.test_ok` : `${m}.test_ok_manual`, { ms: rerankProbe.latency ?? 0, count: rerankProbe.ids.length })}
          />

          <ModelField
            label={t(`${s}.rerank_model`)}
            manualLabel={t(`${s}.rerank_model_manual`)}
            tested={rerankProbe.tested}
            manual={rerankProbe.manual}
            ids={rerankProbe.ids}
            value={settings.AION_RERANK_MODEL || ""}
            onChange={(v) => set("AION_RERANK_MODEL", v)}
            hintBefore={t(`${s}.rerank_model_before`)}
            manualPlaceholder="qwen3-reranker"
            hint={rerankProbe.manual ? t(`${s}.rerank_model_hint`) : undefined}
          />
        </FieldGrid>
      </Group>
    </div>
  );
}
