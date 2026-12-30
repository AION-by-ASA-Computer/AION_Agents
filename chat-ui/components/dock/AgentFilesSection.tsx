"use client";

/**
 * "File dell'agente" section of the chat's right panel ("File" tab,
 * `ArtifactsPanel`): read-only files of the datasets linked to the chat's
 * agent (`/v1/agents/{slug}/datasets*`, `src/api/v1/agent_datasets.py`).
 *
 * Users can search by file name, read the processing state and download the
 * original only when the dataset allows it (`users_can_download`). Upload,
 * retry, delete and dataset links stay in admin-ui. The panel hides itself
 * when the agent has no linked files or the API answers 404.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import {
  BookOpen,
  ChevronDown,
  ChevronRight,
  DownloadIcon,
  Loader2,
  Search,
} from "lucide-react";

import { getFileIconConfig } from "@/components/dock/ArtifactsPanel";
import { docMeta, errorText, hasActiveDocuments, POLL_MS } from "@/components/projects/document-utils";
import { fetchDocumentPages } from "@/lib/datasetPagination";
import {
  downloadAgentDocument,
  listAgentDatasets,
  listAgentDocuments,
  type AgentDataset,
  type AgentDocument,
} from "@/lib/api/datasets";
import { useStoredToken, useStoredUserId } from "@/lib/auth/use-stored-auth";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";

export function AgentFilesSection({
  agentSlug,
  agentName,
}: {
  /** Slug of the chat's current agent (profile). */
  agentSlug: string;
  /** Display name of the agent, shown on the folder box. */
  agentName: string;
}) {
  const t = useT();
  const userId = useStoredUserId();
  const token = useStoredToken();

  const [datasets, setDatasets] = useState<AgentDataset[] | null>(null);
  const [docs, setDocs] = useState<AgentDocument[]>([]);
  const [total, setTotal] = useState(0);
  const [query, setQuery] = useState("");
  const [expanded, setExpanded] = useState(true);
  const [loading, setLoading] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const seqRef = useRef(0);
  const docsRef = useRef<AgentDocument[]>([]);
  const loadedQueryRef = useRef("");

  // Linked datasets: used to hide the section when the agent has none.
  useEffect(() => {
    if (!userId || !agentSlug) return;
    let alive = true;
    listAgentDatasets(userId, agentSlug, token)
      .then((list) => {
        if (alive) setDatasets(list);
      })
      .catch(() => {
        // 404 = agent unknown / not usable / personal: hide the section.
        if (alive) setDatasets([]);
      });
    return () => {
      alive = false;
    };
  }, [userId, token, agentSlug]);

  const PAGE_SIZE = 200;
  const load = useCallback(async () => {
    if (!userId || !agentSlug) return;
    const seq = ++seqRef.current;
    const queryKey = query.trim();
    // Preserve pages loaded with "Carica altri" on refresh; a new search
    // starts again from the first page.
    const minItems =
      loadedQueryRef.current === queryKey ? docsRef.current.length : 0;
    loadedQueryRef.current = queryKey;
    setLoading(true);
    try {
      const { items, total: newTotal } = await fetchDocumentPages(
        async (offset, limit) => {
          const res = await listAgentDocuments(
            userId,
            agentSlug,
            { q: queryKey || undefined, offset, limit },
            token,
          );
          return { items: res.documents, total: res.total };
        },
        { pageSize: PAGE_SIZE, maxPageSize: 500, minItems },
      );
      if (seq !== seqRef.current) return;
      docsRef.current = items;
      setDocs(items);
      setTotal(newTotal);
      setError(null);
    } catch (err) {
      if (seq !== seqRef.current) return;
      // 404 = no files to show for this agent (or not usable): hide.
      if (queryKey) setError(errorText(t, err));
      docsRef.current = [];
      setDocs([]);
      setTotal(0);
    } finally {
      if (seq === seqRef.current) setLoading(false);
    }
  }, [userId, token, agentSlug, query, t]);

  const loadMore = useCallback(async () => {
    if (!userId || !agentSlug || loadingMore || docs.length >= total) return;
    setLoadingMore(true);
    try {
      const res = await listAgentDocuments(
        userId,
        agentSlug,
        { q: query.trim() || undefined, offset: docs.length, limit: PAGE_SIZE },
        token,
      );
      setDocs((prev) => {
        const seen = new Set(prev.map((d) => d.id));
        const merged = [...prev, ...res.documents.filter((d) => !seen.has(d.id))];
        docsRef.current = merged;
        return merged;
      });
      setTotal(res.total);
      setError(null);
    } catch (err) {
      setError(errorText(t, err));
    } finally {
      setLoadingMore(false);
    }
  }, [userId, token, agentSlug, query, docs.length, total, loadingMore, t]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- fetch on mount / agent change
    void load();
  }, [load]);

  // Debounce the name search a little so typing does not fire a request per key.
  useEffect(() => {
    if (!query.trim()) return;
    const id = window.setTimeout(() => void load(), 250);
    return () => window.clearTimeout(id);
  }, [query, load]);

  const processing = hasActiveDocuments(docs);
  useEffect(() => {
    if (!processing) return;
    const id = window.setInterval(() => void load(), POLL_MS);
    return () => window.clearInterval(id);
  }, [processing, load]);

  const download = async (d: AgentDocument) => {
    try {
      const blob = await downloadAgentDocument(
        userId,
        agentSlug,
        d.id,
        d.dataset_id,
        token,
      );
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = d.original_name || d.name;
      a.click();
      // Let the browser start the download before freeing the object URL.
      window.setTimeout(() => URL.revokeObjectURL(url), 10_000);
    } catch (err) {
      setError(errorText(t, err, d.original_name || d.name));
    }
  };

  const hasDatasets = (datasets?.length ?? 0) > 0;
  if (datasets === null) return null;
  if (!hasDatasets) return null;
  if (!query.trim() && docs.length === 0 && total === 0) return null;

  return (
    <div className="mt-6 space-y-2">
      {/* Section header: same style as "File di sessione" / "File di progetto". */}
      <div className="mb-3 flex items-center border-b border-border/15 px-1 py-1 pb-2">
        <h3 className="flex min-w-0 select-none items-center gap-1.5 text-[0.786em] font-bold uppercase tracking-wider text-muted-foreground/60">
          <BookOpen size={12} className="shrink-0" aria-hidden />
          <span className="truncate">{t("artifacts.agent_files")}</span>
        </h3>
      </div>

      <div className="overflow-hidden rounded-xl border border-border/50 bg-card/40 shadow-2xs dark:border-white/10 dark:bg-zinc-900/40">
        <button
          type="button"
          onClick={() => setExpanded((v) => !v)}
          className="flex w-full cursor-pointer select-none items-center justify-between px-3 py-2 text-xs font-semibold text-foreground transition-colors hover:bg-muted/40"
          title={t("artifacts.agent_files_hint")}
        >
          <div className="flex min-w-0 items-center gap-2">
            {expanded ? (
              <ChevronDown size={14} className="shrink-0 text-muted-foreground/75" aria-hidden />
            ) : (
              <ChevronRight size={14} className="shrink-0 text-muted-foreground/75" aria-hidden />
            )}
            <div className="flex shrink-0 items-center justify-center rounded border border-violet-500/30 bg-violet-500/10 p-1 dark:bg-violet-500/20">
              <BookOpen size={13} className="text-violet-500 dark:text-violet-400" aria-hidden />
            </div>
            <span className="truncate">{agentName}</span>
          </div>
          <span className="rounded-full border border-border/30 bg-muted/65 px-1.5 py-0.5 text-[0.714em] text-muted-foreground">
            {docs.length < total ? `${docs.length}/${total}` : total}
          </span>
        </button>

        {expanded ? (
          <div className="space-y-1 border-t border-border/35 bg-card/10 p-2">
            <label className="mb-1 flex items-center gap-1.5 rounded-md bg-muted/50 px-2 py-1 dark:bg-zinc-800/60">
              <Search size={12} className="shrink-0 text-muted-foreground" aria-hidden />
              <input
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder={t("artifacts.agent_files_search")}
                aria-label={t("artifacts.agent_files_search")}
                className="min-w-0 flex-1 bg-transparent text-[0.786em] outline-none placeholder:text-muted-foreground/70"
              />
              {loading ? <Loader2 size={11} className="shrink-0 animate-spin text-muted-foreground" aria-hidden /> : null}
            </label>

            {docs.length === 0 ? (
              <p className="select-none px-3 py-2 pl-4 text-[0.786em] italic text-muted-foreground/60">
                {query.trim() ? t("artifacts.agent_files_no_match") : t("artifacts.empty_folder")}
              </p>
            ) : (
              docs.map((d) => {
                const meta = docMeta(t, d);
                const active = d.status === "queued" || d.status === "parsing" || d.status === "indexing";
                const icon = getFileIconConfig({
                  title: d.original_name || d.name,
                  typeLabel: d.mime || "file",
                });
                const canDownload = d.users_can_download !== false && d.status !== "deleting";
                return (
                  <div
                    key={d.id}
                    className="group relative flex items-center justify-between rounded-md px-2.5 py-1.5 pl-8 text-xs text-muted-foreground transition-all duration-150 hover:bg-card/65 hover:text-foreground"
                  >
                    <div className="flex min-w-0 flex-1 items-center gap-2.5">
                      <div className={cn("flex shrink-0 items-center justify-center rounded p-1", icon.bgClass)}>
                        {active ? (
                          <Loader2 size={13} className={cn("animate-spin", icon.iconClass)} aria-hidden />
                        ) : (
                          <icon.icon size={13} className={icon.iconClass} aria-hidden />
                        )}
                      </div>
                      <div className="min-w-0 flex-1 pr-2">
                        <span
                          className="block truncate text-xs font-medium text-foreground/85 group-hover:text-foreground"
                          title={d.dataset_name ? `${d.dataset_name}/${d.original_name || d.name}` : d.original_name || d.name}
                        >
                          {d.original_name || d.name}
                        </span>
                        <span
                          className={cn(
                            "block truncate text-[0.714em]",
                            meta.warn
                              ? "text-amber-600 dark:text-amber-400"
                              : "text-muted-foreground/60",
                          )}
                          title={meta.text}
                        >
                          {meta.text}
                        </span>
                      </div>
                    </div>
                    <div className="flex shrink-0 items-center gap-0.5 opacity-0 transition-opacity group-hover:opacity-100 focus-within:opacity-100">
                      <button
                        type="button"
                        onClick={() => void download(d)}
                        disabled={!canDownload}
                        className="focus-ring rounded p-1 text-muted-foreground hover:bg-muted hover:text-foreground disabled:cursor-not-allowed disabled:opacity-40"
                        title={
                          canDownload
                            ? t("projects_ws.docs_download")
                            : t("artifacts.agent_files_download_disabled")
                        }
                        aria-label={
                          canDownload
                            ? t("projects_ws.docs_download")
                            : t("artifacts.agent_files_download_disabled")
                        }
                      >
                        <DownloadIcon size={13} aria-hidden />
                      </button>
                    </div>
                  </div>
                );
              })
            )}
            {docs.length < total ? (
              <div className="px-2 pt-1">
                <button
                  type="button"
                  onClick={() => void loadMore()}
                  disabled={loadingMore}
                  className="focus-ring w-full rounded-md border border-border/50 px-2 py-1.5 text-[0.786em] text-muted-foreground transition-colors hover:bg-muted hover:text-foreground disabled:opacity-50"
                >
                  {loadingMore ? (
                    <Loader2 size={12} className="mx-auto animate-spin" aria-hidden />
                  ) : (
                    t("artifacts.agent_files_load_more", {
                      shown: docs.length,
                      total,
                    })
                  )}
                </button>
              </div>
            ) : null}
          </div>
        ) : null}
      </div>

      {error ? <p className="px-1 text-[0.786em] text-destructive">{error}</p> : null}
    </div>
  );
}
