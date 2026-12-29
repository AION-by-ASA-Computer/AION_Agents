"use client";

import { useState } from "react";
import { AlertTriangle, FileText, Loader2, Search } from "lucide-react";
import { apiBase } from "@/lib/api";
import { apiFetch } from "@/lib/api/headers";
import { useT } from "@/lib/i18n/use-t";
import { cn } from "@/lib/cn";
import { inputCls, solidBtn } from "@/components/ui/classes";
import { apiErrorMessage, readApiError, type SearchResponse } from "./types";

const k = "admin_datasets.search";

/** Stable warning / notice codes returned by retrieval (translated when known). */
const WARNINGS: Record<string, string> = {
  no_datasets: "no_datasets",
  empty_query: "empty_query",
  embedding_unavailable: "embedding_unavailable",
  reranker_unavailable: "reranker_unavailable",
  reranker_incompatible: "reranker_incompatible",
  reranker_not_configured: "reranker_not_configured",
  embedding_model_changed: "embedding_model_changed",
  below_score_threshold: "below_score_threshold",
  no_results: "no_results",
  no_results_bm25: "no_results_bm25",
};

/**
 * "Search test" tab: queries one dataset through the admin endpoint
 * (`POST /admin/datasets/{id}/search`) and shows passages with file/page
 * citation and every score stage (rerank or RRF) plus retrieval warnings, so
 * an admin can verify a dataset works before attaching it to an agent.
 */
export function DatasetSearchTab({ datasetId, canWrite }: { datasetId: string; canWrite: boolean }) {
  const t = useT();
  const [question, setQuestion] = useState("");
  const [topK, setTopK] = useState("");
  const [folder, setFolder] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<SearchResponse | null>(null);

  const run = async (e: React.FormEvent) => {
    e.preventDefault();
    const q = question.trim();
    if (!q) return;
    setLoading(true);
    setError(null);
    try {
      const body: Record<string, unknown> = { question: q };
      if (topK.trim()) {
        const n = Number(topK);
        if (!Number.isInteger(n) || n < 1 || n > 50) {
          setError(t(`${k}.invalid_top_k`));
          setLoading(false);
          return;
        }
        body.top_k = n;
      }
      if (folder.trim()) body.folder = folder.trim();
      const res = await apiFetch(`${apiBase()}/admin/datasets/${encodeURIComponent(datasetId)}/search`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      if (!res.ok) throw await readApiError(res);
      setResult((await res.json()) as SearchResponse);
    } catch (err) {
      setError(apiErrorMessage(t, err));
      setResult(null);
    } finally {
      setLoading(false);
    }
  };

  const warningText = (code: string) => {
    const key = WARNINGS[code];
    return key ? t(`${k}.warnings.${key}`) : code;
  };

  const noticeText = (code: string) => {
    const key = WARNINGS[code];
    return key ? t(`${k}.notices.${key}`) : code;
  };

  const citationOf = (r: SearchResponse["results"][number]) => {
    if (r.citation) return r.citation;
    const file = r.folder_path ? `${r.folder_path}/${r.file_name}` : r.file_name;
    if (!r.page_start) return file;
    if (r.page_end && r.page_end !== r.page_start) return `${file} · p. ${r.page_start}–${r.page_end}`;
    return `${file} · p. ${r.page_start}`;
  };

  return (
    <div className="flex flex-col gap-4">
      <p className="text-sm text-muted-foreground">{t(`${k}.hint`)}</p>
      <form onSubmit={(e) => void run(e)} className="flex flex-col gap-3 rounded-2xl border border-border/70 bg-card p-4">
        <label className="flex flex-col gap-1.5">
          <span className="text-sm font-medium">{t(`${k}.query_label`)}</span>
          <textarea
            required
            rows={2}
            value={question}
            onChange={(e) => setQuestion(e.target.value)}
            placeholder={t(`${k}.query_ph`)}
            className={cn(inputCls, "resize-none")}
          />
        </label>
        <div className="grid gap-3 sm:grid-cols-2">
          <label className="flex flex-col gap-1.5">
            <span className="text-sm font-medium">{t(`${k}.top_k_label`)}</span>
            <input
              type="number"
              min={1}
              max={50}
              value={topK}
              onChange={(e) => setTopK(e.target.value)}
              placeholder={t(`${k}.top_k_ph`)}
              className={inputCls}
            />
          </label>
          <label className="flex flex-col gap-1.5">
            <span className="text-sm font-medium">{t(`${k}.folder_label`)}</span>
            <input
              type="text"
              value={folder}
              onChange={(e) => setFolder(e.target.value)}
              placeholder={t(`${k}.folder_ph`)}
              className={inputCls}
            />
          </label>
        </div>
        <div className="flex items-center justify-end gap-3">
          {!canWrite && <span className="mr-auto text-xs text-muted-foreground">{t(`${k}.read_only`)}</span>}
          <button type="submit" className={solidBtn} disabled={loading || !question.trim() || !canWrite}>
            {loading ? <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden /> : <Search className="h-3.5 w-3.5" aria-hidden />}
            {loading ? t(`${k}.searching`) : t(`${k}.submit`)}
          </button>
        </div>
      </form>

      {error && (
        <div className="flex items-start gap-2 rounded-xl border border-destructive/30 bg-destructive/10 px-3.5 py-3 text-sm text-destructive" role="alert">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
          <span>{error}</span>
        </div>
      )}

      {result && (
        <div className="flex flex-col gap-3">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
            <span className="text-sm font-medium text-foreground">
              {t(`${k}.summary`, {
                count: result.results.length,
                ms: result.elapsed_ms ?? 0,
                candidates: result.candidate_count ?? 0,
              })}
            </span>
            <span>{t(result.reranked ? `${k}.reranked_yes` : `${k}.reranked_no`)}</span>
          </div>

          {result.warnings.length > 0 && (
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-xs font-medium text-warning">{t(`${k}.warnings_title`)}</span>
              {result.warnings.map((w) => (
                <span
                  key={w}
                  title={w}
                  className="inline-flex items-center gap-1 rounded-full bg-warning/12 px-2 py-0.5 text-[11px] font-medium text-warning ring-1 ring-inset ring-warning/30"
                >
                  <AlertTriangle className="h-3 w-3" aria-hidden />
                  {warningText(w)}
                </span>
              ))}
            </div>
          )}

          {result.notice && (
            <div className="flex items-start gap-2 rounded-xl bg-secondary/60 px-3.5 py-2.5 text-sm text-muted-foreground" role="status">
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
              <span>{noticeText(result.notice)}</span>
            </div>
          )}

          {result.results.length === 0 ? (
            <p className="rounded-2xl border border-dashed border-border px-6 py-10 text-center text-sm text-muted-foreground">
              {t(`${k}.no_results`)}
            </p>
          ) : (
            <ul className="flex flex-col gap-3">
              {result.results.map((r, i) => (
                <li key={`${r.document_id}-${r.page_start}-${i}`} className="rounded-2xl border border-border/70 bg-card p-4">
                  <div className="flex flex-wrap items-start gap-x-3 gap-y-1">
                    <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-lg bg-secondary text-xs font-medium tabular-nums text-muted-foreground">
                      {i + 1}
                    </span>
                    <div className="min-w-0 flex-1">
                      <p className="flex items-center gap-1.5 text-sm font-medium">
                        <FileText className="h-3.5 w-3.5 shrink-0 text-muted-foreground" aria-hidden />
                        <span className="break-words">{r.file_name}</span>
                      </p>
                      <p className="mt-0.5 break-words text-xs text-muted-foreground">
                        {citationOf(r)}
                        {r.section ? ` · ${r.section}` : ""}
                      </p>
                    </div>
                    <div className="flex shrink-0 flex-wrap items-center gap-1.5 text-[11px]">
                      <span className="rounded-md bg-secondary px-1.5 py-0.5 font-mono tabular-nums text-foreground">
                        {t(`${k}.score`)} {r.score.toFixed(4)}
                      </span>
                      <span className="rounded-md bg-secondary px-1.5 py-0.5 text-muted-foreground">
                        {t(`${k}.stage`)}: {r.score_stage}
                      </span>
                      {typeof r.rrf_score === "number" && (
                        <span className="rounded-md bg-secondary px-1.5 py-0.5 font-mono tabular-nums text-muted-foreground">
                          RRF {r.rrf_score.toFixed(4)}
                        </span>
                      )}
                    </div>
                  </div>
                  <p className="mt-3 whitespace-pre-wrap break-words rounded-xl bg-secondary/30 p-3 text-sm leading-relaxed text-foreground/90">
                    {r.text}
                  </p>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}
