"use client";

/**
 * Right-dock document viewer opened by dataset citations.
 *
 * Resolves the cited file from the conversation context:
 * - project chat → `/v1/projects/{slug}/files*`;
 * - agent chat → `/v1/agents/{slug}/documents*`.
 *
 * Exactly like Knowledge Hub (`khub_file` dock), the original PDF — or the
 * `normalized.pdf` produced by the parser for Office/RTF files — is rendered
 * at the cited page with `KhubPdfViewer`; the most relevant words of the
 * retrieved passage are highlighted in the page text layer. When no PDF
 * preview is available (plain text/CSV, downloads disabled, processing not
 * finished) the extracted page text is shown at the same page with the same
 * highlight.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import dynamic from "next/dynamic";
import {
  AlertTriangle,
  ArrowLeft,
  ArrowRight,
  Download,
  ExternalLink,
  FileText,
  Loader2,
  Maximize2,
  Minimize2,
} from "lucide-react";

import { errorText, formatSize } from "@/components/projects/document-utils";
import {
  downloadAgentDocument,
  getAgentDocument,
  getAgentDocumentPage,
  getAgentDocumentPreviewBlob,
  listAgentDocumentPages,
  listAgentDocuments,
  type AgentDocument,
  type DatasetDocumentPage,
} from "@/lib/api/datasets";
import {
  downloadProjectFile,
  getProjectFile,
  getProjectFilePage,
  getProjectFilePreviewBlob,
  listProjectFilePages,
  listProjectFiles,
  type ProjectFile,
} from "@/lib/api/projects";
import { findCitationToolContext, type CitationMessageLike } from "@/lib/sse/datasetToolParse";
import {
  buildHighlightRegex,
  extractHighlightTerms,
  sanitizeHighlightSource,
  splitHighlightParts,
} from "@/lib/datasetHighlights";
import { useT } from "@/lib/i18n/use-t";

const KhubViewerLoader = () => {
  const t = useT();
  return (
    <div className="flex h-full items-center justify-center gap-2 text-xs text-muted-foreground">
      <Loader2 className="animate-spin text-primary" size={20} aria-hidden />
      <span>{t("dataset_viewer.loading")}</span>
    </div>
  );
};

const KhubPdfViewer = dynamic(
  () => import("@/components/chat/KhubPdfViewer").then((m) => ({ default: m.KhubPdfViewer })),
  { ssr: false, loading: () => <KhubViewerLoader /> },
);

export type DatasetDocumentTarget = {
  filename: string;
  /** Virtual folder of the document (`""` = dataset root); undefined = unknown/legacy. */
  folderPath?: string;
  page: number;
  messageId?: string;
  documentId?: string;
  datasetId?: string;
  /** Most relevant passage returned by the dataset tool call. */
  excerpt?: string;
};

type Resolved =
  | { kind: "project"; doc: ProjectFile }
  | {
      kind: "agent";
      doc: AgentDocument;
      usersCanDownload: boolean;
      showOriginalDocuments: boolean;
      datasetName?: string;
    };

function saveBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 10_000);
}

/** Render plain text with highlighted words as React nodes. */
function HighlightedText({ text, regex }: { text: string; regex: RegExp | null }) {
  const parts = useMemo(() => splitHighlightParts(text, regex), [text, regex]);
  return (
    <>
      {parts.map((part, idx) =>
        part.match ? (
          <mark
            key={idx}
            className="rounded-[2px] bg-amber-300/70 px-0.5 text-inherit dark:bg-amber-400/35"
          >
            {part.text}
          </mark>
        ) : (
          <span key={idx}>{part.text}</span>
        ),
      )}
    </>
  );
}

export function DatasetDocumentViewer({
  target,
  navigationToken = 0,
  userId,
  token,
  projectSlug,
  agentSlug,
  messages,
}: {
  target: DatasetDocumentTarget;
  /** Changes on every citation click to jump back even if the doc is open. */
  navigationToken?: number;
  userId: string;
  token?: string | null;
  projectSlug?: string | null;
  agentSlug?: string | null;
  messages?: CitationMessageLike[];
}) {
  const t = useT();
  const [loading, setLoading] = useState(true);
  const [resolved, setResolved] = useState<Resolved | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [currentPage, setCurrentPage] = useState(Math.max(1, target.page));
  const [maxPage, setMaxPage] = useState(Math.max(1, target.page));
  const [pages, setPages] = useState<DatasetDocumentPage[] | null>(null);
  const [pdfUrl, setPdfUrl] = useState<string | null>(null);
  const [pdfLoading, setPdfLoading] = useState(false);
  const [pageText, setPageText] = useState("");
  const [pageStatus, setPageStatus] = useState<string | null>(null);
  const [textLoading, setTextLoading] = useState(false);
  const [textError, setTextError] = useState<string | null>(null);
  const [downloadError, setDownloadError] = useState<string | null>(null);
  const [downloading, setDownloading] = useState(false);
  const [isFullscreen, setIsFullscreen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);
  const pdfUrlRef = useRef<string | null>(null);

  useEffect(() => {
    const onChange = () => setIsFullscreen(Boolean(document.fullscreenElement));
    document.addEventListener("fullscreenchange", onChange);
    return () => document.removeEventListener("fullscreenchange", onChange);
  }, []);

  const toggleFullscreen = useCallback(async () => {
    try {
      if (document.fullscreenElement) {
        await document.exitFullscreen();
      } else {
        await rootRef.current?.requestFullscreen?.();
      }
    } catch {
      /* fullscreen not available */
    }
  }, []);

  const openInNewPage = useCallback(() => {
    let url = pdfUrl;
    let temporary = false;
    if (!url) {
      if (!pageText.trim()) return;
      url = URL.createObjectURL(
        new Blob([pageText], { type: "text/plain;charset=utf-8" }),
      );
      temporary = true;
    }
    window.open(url, "_blank", "noopener,noreferrer");
    if (temporary) {
      window.setTimeout(() => URL.revokeObjectURL(url as string), 60_000);
    }
  }, [pdfUrl, pageText]);

  const toolContext = useMemo(
    () =>
      findCitationToolContext(
        messages,
        target.filename,
        target.page,
        target.messageId,
        target.folderPath,
      ),
    [messages, target.filename, target.page, target.messageId, target.folderPath],
  );
  const targetDocId = target.documentId || toolContext.documentId;
  const targetDatasetId = target.datasetId || toolContext.datasetId;
  const highlightSource = sanitizeHighlightSource(
    target.excerpt || toolContext.excerpts[0] || "",
  );
  const highlightRegex = useMemo(
    () => buildHighlightRegex(extractHighlightTerms(highlightSource)),
    [highlightSource],
  );
  const [highlightVisible, setHighlightVisible] = useState(true);
  useEffect(() => {
    if (!highlightRegex) {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- no citation passage to highlight
      setHighlightVisible(false);
      return;
    }
    setHighlightVisible(true);
    const id = window.setTimeout(() => setHighlightVisible(false), 3000);
    return () => window.clearTimeout(id);
  }, [highlightRegex]);
  const activeHighlightRegex = highlightVisible ? highlightRegex : null;

  // Re-clicking the same citation while the document is already open must
  // jump back to the cited page (both PDF and extracted-text fallback).
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- citation click explicitly requests this page
    setCurrentPage(Math.max(1, target.page));
  }, [navigationToken, target.page]);

  // Resolve the document, trying the current project first and the agent's
  // linked datasets next (a project chat may cite both kinds of files).
  useEffect(() => {
    let alive = true;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- start loading on target change
    setLoading(true);
    setResolved(null);
    setError(null);
    setPdfUrl(null);
    setPages(null);
    setPageText("");
    setPageStatus(null);
    setTextError(null);
    setCurrentPage(Math.max(1, target.page));
    setMaxPage(Math.max(1, target.page));

    (async () => {
      const wanted = target.filename.trim().toLowerCase();
      const normFolder = (value?: string | null) =>
        String(value || "")
          .replace(/\\/g, "/")
          .replace(/^\/+|\/+$/g, "")
          .toLowerCase();
      const hasFolder = target.folderPath !== undefined;
      const wantedFolder = normFolder(target.folderPath);
      const sameFolder = (folder?: string | null) =>
        !hasFolder || normFolder(folder) === wantedFolder;
      const nameMatches = (name: string, id?: string, folder?: string | null) => {
        if (!sameFolder(folder)) return false;
        if (targetDocId && id && id === targetDocId) return true;
        const clean = (name || "").toLowerCase();
        return clean === wanted || clean.includes(wanted);
      };
      if (projectSlug) {
        let doc: ProjectFile | null = null;
        if (targetDocId) {
          try {
            doc = await getProjectFile(userId, projectSlug, targetDocId, token);
          } catch {
            doc = null;
          }
        }
        if (!doc) {
          const list = await listProjectFiles(
            userId,
            projectSlug,
            { q: target.filename, limit: 100 },
            token,
          ).catch(() => null);
          const files = (list?.files ?? []).filter((f) => sameFolder(f.folder_path));
          doc =
            files.find((f) => f.id === targetDocId) ??
            files.find((f) => f.original_name.toLowerCase() === wanted) ??
            files.find((f) => f.original_name.toLowerCase().includes(wanted)) ??
            null;
        }
        // If the tool call already told us the document belongs to a linked
        // library dataset, do not let a same-named project file shadow it.
        if (doc && targetDatasetId && doc.dataset_id !== targetDatasetId) {
          doc = null;
        }
        if (doc) {
          if (!alive) return;
          setResolved({ kind: "project", doc });
          setMaxPage(Math.max(1, target.page, doc.page_count ?? 1));
          setLoading(false);
          return;
        }
      }
      if (agentSlug) {
        let match: AgentDocument | null = null;
        if (targetDocId) {
          try {
            match = await getAgentDocument(userId, agentSlug, targetDocId, token);
          } catch {
            match = null;
          }
        }
        if (!match) {
          const list = await listAgentDocuments(
            userId,
            agentSlug,
            { q: target.filename, limit: 100 },
            token,
          ).catch(() => null);
          const docs = (list?.documents ?? []).filter((d) => sameFolder(d.folder_path));
          match =
            docs.find(
              (d) =>
                nameMatches(d.original_name || d.name, d.id, d.folder_path) &&
                (!targetDatasetId || d.dataset_id === targetDatasetId),
            ) ??
            docs.find((d) =>
              nameMatches(d.original_name || d.name, d.id, d.folder_path),
            ) ??
            docs.find((d) =>
              (d.original_name || d.name).toLowerCase().includes(wanted),
            ) ??
            null;
        }
        if (match) {
          if (!alive) return;
          setResolved({
            kind: "agent",
            doc: match,
            usersCanDownload: match.users_can_download !== false,
            showOriginalDocuments: match.show_original_documents !== false,
            datasetName: match.dataset_name,
          });
          setMaxPage(Math.max(1, target.page, match.page_count ?? 1));
          setLoading(false);
          return;
        }
      }
      if (alive) setLoading(false);
    })().catch((err) => {
      if (!alive) return;
      setError(errorText(t, err));
      setLoading(false);
    });
    return () => {
      alive = false;
    };
  }, [projectSlug, agentSlug, target.filename, target.folderPath, target.page, targetDocId, targetDatasetId, userId, token, t]);

  // Page metadata for text fallback navigation / max page.
  useEffect(() => {
    if (!resolved) return;
    let alive = true;
    const load = async () => {
      if (resolved.kind === "project" && projectSlug) {
        return listProjectFilePages(userId, projectSlug, resolved.doc.id, token);
      }
      if (resolved.kind === "agent" && agentSlug) {
        return listAgentDocumentPages(userId, agentSlug, resolved.doc.id, token);
      }
      return null;
    };
    void load()
      .then((res) => {
        if (!alive || !res) return;
        const list = [...(res.pages ?? [])].sort((a, b) => a.page_no - b.page_no);
        setPages(list);
        if (list.length > 0) {
          setMaxPage(Math.max(...list.map((p) => p.page_no), target.page));
        }
      })
      .catch(() => {
        /* page navigation falls back to page_count */
      });
    return () => {
      alive = false;
    };
  }, [resolved, projectSlug, agentSlug, userId, token, target.page]);

  // Load the PDF preview (original PDF or normalized Office PDF) as a Blob.
  useEffect(() => {
    if (!resolved) return;
    let alive = true;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- load PDF for the resolved document
    setPdfLoading(true);
    setPdfUrl(null);
    const load = async (): Promise<Blob> => {
      if (resolved.kind === "project" && projectSlug) {
        return getProjectFilePreviewBlob(userId, projectSlug, resolved.doc.id, token);
      }
      if (
        resolved.kind === "agent" &&
        agentSlug &&
        resolved.showOriginalDocuments
      ) {
        return getAgentDocumentPreviewBlob(userId, agentSlug, resolved.doc.id, token);
      }
      throw new Error("preview_unavailable");
    };
    void load()
      .then((blob) => {
        if (!alive) return;
        if (pdfUrlRef.current) URL.revokeObjectURL(pdfUrlRef.current);
        const url = URL.createObjectURL(blob);
        pdfUrlRef.current = url;
        setPdfUrl(url);
      })
      .catch(() => {
        /* fallback to extracted page text below */
      })
      .finally(() => {
        if (alive) setPdfLoading(false);
      });
    return () => {
      alive = false;
      if (pdfUrlRef.current) {
        URL.revokeObjectURL(pdfUrlRef.current);
        pdfUrlRef.current = null;
      }
    };
  }, [resolved, projectSlug, agentSlug, userId, token]);

  // Text fallback: load the cited page text when no PDF preview is available.
  const useTextViewer = !pdfLoading && !pdfUrl;
  useEffect(() => {
    if (!resolved || !useTextViewer) return;
    let alive = true;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- load cited page text
    setTextLoading(true);
    setTextError(null);
    setPageText("");
    setPageStatus(null);
    const load = async () => {
      if (resolved.kind === "project" && projectSlug) {
        return getProjectFilePage(userId, projectSlug, resolved.doc.id, currentPage, token);
      }
      if (resolved.kind === "agent" && agentSlug) {
        return getAgentDocumentPage(userId, agentSlug, resolved.doc.id, currentPage, token);
      }
      throw new Error("preview_unavailable");
    };
    void load()
      .then((res) => {
        if (!alive) return;
        setPageText(res.text || "");
        setPageStatus(res.page?.status ?? null);
      })
      .catch((err) => {
        if (alive) setTextError(errorText(t, err));
      })
      .finally(() => {
        if (alive) setTextLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [resolved, useTextViewer, projectSlug, agentSlug, userId, currentPage, token, t]);

  const currentDoc = resolved?.doc;
  const canDownload =
    resolved?.kind === "project" ||
    (resolved?.kind === "agent" && resolved.usersCanDownload);
  const title = currentDoc?.original_name || currentDoc?.name || target.filename;

  const download = useCallback(async () => {
    if (!resolved) return;
    setDownloading(true);
    setDownloadError(null);
    try {
      if (resolved.kind === "project" && projectSlug) {
        const blob = await downloadProjectFile(userId, projectSlug, resolved.doc.id, token);
        saveBlob(blob, resolved.doc.original_name);
      } else if (resolved.kind === "agent" && agentSlug && resolved.usersCanDownload) {
        const blob = await downloadAgentDocument(
          userId,
          agentSlug,
          resolved.doc.id,
          resolved.doc.dataset_id,
          token,
        );
        saveBlob(blob, resolved.doc.original_name || resolved.doc.name);
      }
    } catch (err) {
      setDownloadError(errorText(t, err, target.filename));
    } finally {
      setDownloading(false);
    }
  }, [resolved, projectSlug, agentSlug, userId, token, target.filename, t]);

  const onPdfPageChange = useCallback((page: number, total: number) => {
    setCurrentPage(page);
    if (Number.isFinite(total) && total > 0) setMaxPage(total);
  }, []);

  const pageLabel = maxPage > 0
    ? t("dataset_viewer.page_of", { page: currentPage, total: maxPage })
    : t("chat.citation.page", { page: currentPage });

  return (
    <div
      ref={rootRef}
      className="flex h-full min-h-0 w-full flex-col bg-card text-foreground"
    >
      {/* Header (same layout as the Knowledge Hub file viewer). */}
      <div className="flex shrink-0 items-center justify-between gap-2 border-b border-border bg-muted/20 p-3">
        <div className="flex min-w-0 items-center gap-2">
          <FileText size={15} className="shrink-0 text-primary" aria-hidden />
          <span className="truncate text-xs font-semibold" title={title}>
            {title}
          </span>
          <span className="shrink-0 rounded-full border border-border/60 bg-background/70 px-2 py-0.5 text-[10px] font-medium text-muted-foreground">
            {pageLabel}
          </span>
        </div>
        <div className="flex shrink-0 items-center gap-1">
          <button
            type="button"
            onClick={openInNewPage}
            disabled={!pdfUrl && !pageText.trim()}
            className="flex items-center justify-center rounded-lg p-1.5 text-muted-foreground transition hover:bg-muted hover:text-foreground disabled:cursor-not-allowed disabled:opacity-40"
            title={t("dataset_viewer.open_new_page")}
            aria-label={t("dataset_viewer.open_new_page")}
          >
            <ExternalLink size={15} aria-hidden />
          </button>
          <button
            type="button"
            onClick={() => void toggleFullscreen()}
            className="flex items-center justify-center rounded-lg p-1.5 text-muted-foreground transition hover:bg-muted hover:text-foreground"
            title={
              isFullscreen
                ? t("dataset_viewer.exit_fullscreen")
                : t("dataset_viewer.fullscreen")
            }
            aria-label={
              isFullscreen
                ? t("dataset_viewer.exit_fullscreen")
                : t("dataset_viewer.fullscreen")
            }
          >
            {isFullscreen ? (
              <Minimize2 size={15} aria-hidden />
            ) : (
              <Maximize2 size={15} aria-hidden />
            )}
          </button>
          {canDownload ? (
            <button
              type="button"
              onClick={() => void download()}
              disabled={downloading}
              className="flex items-center justify-center rounded-lg p-1.5 text-muted-foreground transition hover:bg-muted hover:text-foreground disabled:opacity-50"
              title={t("dataset_viewer.download")}
              aria-label={t("dataset_viewer.download")}
            >
              {downloading ? (
                <Loader2 size={15} className="animate-spin" aria-hidden />
              ) : (
                <Download size={15} aria-hidden />
              )}
            </button>
          ) : null}
        </div>
      </div>

      {downloadError ? (
        <p className="shrink-0 border-b border-destructive/30 bg-destructive/5 px-3 py-2 text-[11px] text-destructive" role="alert">
          {downloadError}
        </p>
      ) : null}

      <div className="relative min-h-0 flex-1 bg-muted/5">
        {loading ? (
          <div className="absolute inset-0 flex items-center justify-center gap-2 text-xs text-muted-foreground">
            <Loader2 className="animate-spin text-primary" size={22} aria-hidden />
            <span>{t("dataset_viewer.loading")}</span>
          </div>
        ) : error ? (
          <div className="absolute inset-0 flex flex-col items-center justify-center gap-2 p-6 text-center">
            <AlertTriangle className="text-destructive" size={24} aria-hidden />
            <span className="text-sm font-semibold text-destructive">{t("dataset_viewer.error")}</span>
            <span className="max-w-xs text-xs text-muted-foreground">{error}</span>
          </div>
        ) : !resolved ? (
          <div className="flex h-full flex-col items-center justify-center gap-2 p-6 text-center text-muted-foreground">
            <AlertTriangle size={22} className="text-amber-600" aria-hidden />
            <span className="max-w-xs text-xs leading-relaxed">{t("chat.citation.not_accessible")}</span>
          </div>
        ) : pdfLoading ? (
          <div className="absolute inset-0 flex items-center justify-center gap-2 text-xs text-muted-foreground">
            <Loader2 className="animate-spin text-primary" size={22} aria-hidden />
            <span>{t("dataset_viewer.loading")}</span>
          </div>
        ) : pdfUrl ? (
          <div className="absolute inset-0 flex flex-col">
            <div className="min-h-0 flex-1">
              <KhubPdfViewer
                src={pdfUrl}
                initialPage={Math.max(1, target.page)}
                jumpPage={Math.max(1, target.page)}
                jumpToken={navigationToken}
                highlightText={highlightSource}
                onPageChange={onPdfPageChange}
              />
            </div>
          </div>
        ) : (
          <div className="flex h-full min-h-0 flex-col">
            {/* Text fallback: extracted page with the passage highlighted. */}
            <div className="flex shrink-0 items-center justify-between gap-2 border-b border-border/50 bg-card/60 px-3 py-2">
              <button
                type="button"
                className="inline-flex items-center gap-1 rounded-lg border border-border/70 bg-background px-2 py-1 text-[11px] font-medium text-muted-foreground transition hover:text-foreground disabled:cursor-not-allowed disabled:opacity-40"
                disabled={currentPage <= 1}
                onClick={() => setCurrentPage((p) => Math.max(1, p - 1))}
                title={t("projects_ws.docs_prev_page")}
              >
                <ArrowLeft className="h-3.5 w-3.5" aria-hidden />
                {t("projects_ws.docs_prev_page")}
              </button>
              <span className="text-[11px] text-muted-foreground">
                {pages?.length
                  ? t("projects_ws.docs_page_of", { page: currentPage, total: pages.length })
                  : pageLabel}
              </span>
              <button
                type="button"
                className="inline-flex items-center gap-1 rounded-lg border border-border/70 bg-background px-2 py-1 text-[11px] font-medium text-muted-foreground transition hover:text-foreground disabled:cursor-not-allowed disabled:opacity-40"
                disabled={currentPage >= maxPage}
                onClick={() => setCurrentPage((p) => Math.min(maxPage, p + 1))}
                title={t("projects_ws.docs_next_page")}
              >
                {t("projects_ws.docs_next_page")}
                <ArrowRight className="h-3.5 w-3.5" aria-hidden />
              </button>
            </div>
            <div className="min-h-0 flex-1 overflow-auto p-3">
              {textLoading ? (
                <div className="flex items-center justify-center gap-2 py-8 text-xs text-muted-foreground">
                  <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
                  {t("projects_ws.docs_preview_loading")}
                </div>
              ) : textError ? (
                <p className="rounded-xl border border-destructive/30 bg-destructive/5 px-3 py-2 text-xs text-destructive">
                  {textError}
                </p>
              ) : pageText.trim() ? (
                <pre className="whitespace-pre-wrap break-words rounded-xl border border-border/60 bg-background/70 p-4 font-sans text-sm leading-relaxed text-foreground">
                  <HighlightedText text={pageText} regex={activeHighlightRegex} />
                </pre>
              ) : (
                <p className="py-6 text-center text-xs text-muted-foreground">
                  {pageStatus && pageStatus !== "ok"
                    ? t("projects_ws.docs_page_failed")
                    : t("projects_ws.docs_page_empty")}
                </p>
              )}
            </div>
            {resolved.kind === "agent" && !resolved.showOriginalDocuments ? (
              <p className="shrink-0 border-t border-border/50 bg-amber-500/10 px-3 py-2 text-[11px] text-amber-800 dark:text-amber-200">
                {t("dataset_viewer.original_hidden")}
              </p>
            ) : null}
            {resolved.kind === "agent" && !resolved.usersCanDownload ? (
              <p className="shrink-0 border-t border-border/50 bg-muted/20 px-3 py-2 text-[11px] text-muted-foreground">
                {t("dataset_viewer.download_disabled")}
              </p>
            ) : null}
          </div>
        )}
      </div>
      {currentDoc ? (
        <div className="flex shrink-0 flex-wrap items-center gap-2 border-t border-border/50 bg-muted/10 px-3 py-1.5 text-[10px] text-muted-foreground">
          <span>{formatSize(currentDoc.size_bytes ?? 0)}</span>
          {currentDoc.folder_path ? <span>· {currentDoc.folder_path}</span> : null}
          {resolved?.kind === "agent" && resolved.datasetName ? (
            <span>· {resolved.datasetName}</span>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
