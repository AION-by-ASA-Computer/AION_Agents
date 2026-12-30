"use client";

/**
 * Structured cards for the native dataset tools (`dataset_search`,
 * `dataset_read_pages`, `dataset_list_documents`, `dataset_grep`,
 * `dataset_fetch_file`). Tool output JSON is parsed and only metadata plus
 * short excerpts are rendered: never the full raw payload.
 */

import { useMemo } from "react";
import { ChevronRight, FileText, FolderOpen, Hash, Loader2, Search } from "lucide-react";

import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";
import { useOpenDatasetCitation } from "@/components/chat/DatasetCitationContext";
import type { ToolStepStatus } from "@/lib/sse/types";
import {
  datasetToolInputPreview,
  datasetToolLabelKey,
  parseDatasetToolOutput,
  sanitizeDatasetExcerpt,
  type ParsedDatasetTool,
} from "@/lib/sse/datasetToolParse";

type T = ReturnType<typeof useT>;

/** Friendly display name: dataset tools get a translated label, others keep the raw name. */
export function toolDisplayName(t: T, name: string): string {
  const key = datasetToolLabelKey(name);
  return key ? t(key) : name;
}

function DatasetToolIcon({ name, className }: { name: string; className?: string }) {
  const base = (name || "").split("-").pop()?.toLowerCase() ?? "";
  if (base === "dataset_search") return <Search className={className} aria-hidden />;
  if (base === "dataset_list_documents") return <FolderOpen className={className} aria-hidden />;
  if (base === "dataset_grep") return <Hash className={className} aria-hidden />;
  return <FileText className={className} aria-hidden />;
}

function excerpt(text: string, max = 360): string {
  const clean = sanitizeDatasetExcerpt(text).replace(/\s+/g, " ").trim();
  if (clean.length <= max) return clean;
  return `${clean.slice(0, max - 1)}…`;
}

function formatCount(t: T, parsed: ParsedDatasetTool): string {
  if (!parsed.ok) return parsed.message || parsed.error || t("chat.tool.result_error");
  if (parsed.kind === "search") return t("chat.tool.hits", { count: parsed.passages.length });
  if (parsed.kind === "list") return t("chat.tool.documents", { count: parsed.total });
  if (parsed.kind === "grep") return t("chat.tool.matches", { count: parsed.matches.length });
  if (parsed.kind === "read_pages") return t("chat.tool.pages", { count: parsed.pages.length });
  if (parsed.kind === "fetch") return parsed.relative_path || parsed.file_name || "";
  return "";
}

function DatasetToolSummary({ parsed }: { parsed: ParsedDatasetTool | null }) {
  const t = useT();
  if (!parsed) return null;
  if (!parsed.ok) {
    return (
      <span className="text-[0.786em] font-medium text-destructive">
        {parsed.message || parsed.error || t("chat.tool.result_error")}
      </span>
    );
  }
  return (
    <span className="text-[0.786em] text-muted-foreground">
      {formatCount(t, parsed)}
      {parsed.kind === "search" && parsed.warnings.length > 0 ? (
        <span className="ml-1 text-amber-700 dark:text-amber-400">· {t("chat.tool.warnings")}</span>
      ) : null}
    </span>
  );
}

/** Detailed structured body shared by full cards and expanded compact rows. */
export function DatasetToolDetails({
  input,
  parsed,
  compact = false,
}: {
  input?: unknown;
  parsed: ParsedDatasetTool | null;
  compact?: boolean;
}) {
  const t = useT();
  const openCitation = useOpenDatasetCitation();
  const inputPreview = datasetToolInputPreview(input);
  if (!parsed) {
    return (
      <p className={cn("text-[0.786em] text-muted-foreground", compact && "text-[12px]")}>
        {inputPreview || t("chat.tool.waiting")}
      </p>
    );
  }
  if (!parsed.ok) {
    return (
      <p className={cn("text-[0.786em] font-medium text-destructive", compact && "text-[12px]")}>
        {parsed.error ? `${parsed.error}: ` : ""}
        {parsed.message || t("chat.tool.result_error")}
      </p>
    );
  }
  if (parsed.kind === "search") {
    if (parsed.passages.length === 0) {
      return (
        <p className="text-[0.786em] text-muted-foreground">{t("chat.tool.no_results")}</p>
      );
    }
    return (
      <ul className="space-y-1.5">
        {parsed.passages.slice(0, compact ? 5 : 8).map((p, idx) => {
          const from = p.page_start ?? 1;
          return (
            <li
              key={`${p.document_id ?? "p"}-${from}-${idx}`}
              className="rounded-lg border border-border/50 bg-background/50 px-2.5 py-2"
            >
              <div className="flex flex-wrap items-center gap-1.5 text-[0.786em]">
                <button
                  type="button"
                  disabled={!openCitation}
                  onClick={() =>
                    openCitation?.({
                      filename: p.file_name || p.citation || "document",
                      page: from,
                      documentId: p.document_id,
                      datasetId: p.dataset_id,
                      excerpt: sanitizeDatasetExcerpt(p.text),
                    })
                  }
                  className={cn(
                    "inline-flex items-center gap-1 rounded-md text-left font-medium",
                    openCitation
                      ? "text-primary hover:underline cursor-pointer"
                      : "text-foreground",
                  )}
                  title={openCitation ? t("chat.citation.open") : undefined}
                >
                  <FileText className="size-3 shrink-0" aria-hidden />
                  {p.citation || `[${p.file_name || "document"}, p. ${from}]`}
                </button>
                {p.folder_path ? (
                  <span className="truncate text-muted-foreground">· {p.folder_path}</span>
                ) : null}
                {typeof p.score === "number" ? (
                  <span className="ml-auto rounded bg-muted/60 px-1 tabular-nums text-muted-foreground">
                    {p.score.toFixed(2)}
                  </span>
                ) : null}
              </div>
              {p.text ? (
                <p className="mt-1 line-clamp-3 text-[0.786em] leading-relaxed text-muted-foreground">
                  {excerpt(p.text)}
                </p>
              ) : null}
            </li>
          );
        })}
        {parsed.passages.length > (compact ? 5 : 8) ? (
          <li className="text-[0.714em] text-muted-foreground">
            +{parsed.passages.length - (compact ? 5 : 8)}
          </li>
        ) : null}
        {parsed.warnings.length > 0 ? (
          <li className="text-[0.714em] text-amber-700 dark:text-amber-400">
            {t("chat.tool.warnings")}: {parsed.warnings.join(", ")}
          </li>
        ) : null}
        {parsed.notice ? (
          <li className="text-[0.714em] text-muted-foreground">{parsed.notice}</li>
        ) : null}
      </ul>
    );
  }
  if (parsed.kind === "list") {
    if (parsed.documents.length === 0) {
      return (
        <p className="text-[0.786em] text-muted-foreground">{t("chat.tool.no_results")}</p>
      );
    }
    return (
      <ul className="space-y-1">
        {parsed.documents.slice(0, compact ? 8 : 20).map((d, idx) => (
          <li
            key={d.id ?? `${d.name}-${idx}`}
            className="flex items-center gap-2 rounded-md px-1 py-1 text-[0.786em]"
          >
            <button
              type="button"
              disabled={!openCitation || !d.id}
              onClick={() =>
                openCitation?.({
                  filename: d.name || d.id || "document",
                  page: 1,
                  documentId: d.id,
                  datasetId: d.dataset_id,
                })
              }
              className={cn(
                "flex min-w-0 flex-1 items-center gap-2 truncate text-left font-medium",
                openCitation && d.id ? "text-primary hover:underline cursor-pointer" : "text-foreground",
              )}
              title={openCitation && d.id ? t("chat.citation.open") : undefined}
            >
              <FileText className="size-3 shrink-0 text-muted-foreground" aria-hidden />
              <span className="min-w-0 flex-1 truncate">
                {d.folder_path ? `${d.folder_path}/` : ""}
                {d.name || d.id}
              </span>
            </button>
            {typeof d.page_count === "number" ? (
              <span className="shrink-0 text-muted-foreground">
                {t("chat.tool.pages", { count: d.page_count })}
              </span>
            ) : null}
            {d.status ? (
              <span className="shrink-0 rounded bg-muted/60 px-1 text-[0.9em] text-muted-foreground">
                {d.status}
              </span>
            ) : null}
          </li>
        ))}
        {parsed.total > parsed.documents.length ? (
          <li className="text-[0.714em] text-muted-foreground">
            {t("chat.tool.documents", { count: parsed.total })}
          </li>
        ) : null}
      </ul>
    );
  }
  if (parsed.kind === "grep") {
    if (parsed.matches.length === 0) {
      return (
        <p className="text-[0.786em] text-muted-foreground">{t("chat.tool.no_results")}</p>
      );
    }
    return (
      <ul className="space-y-1">
        {parsed.matches.slice(0, compact ? 6 : 15).map((m, idx) => (
          <li key={`${m.document_id ?? "m"}-${m.page_no}-${m.line}-${idx}`} className="rounded-md px-1 py-1 text-[0.786em]">
            <div className="flex flex-wrap items-center gap-1.5 text-muted-foreground">
              <button
                type="button"
                disabled={!openCitation}
                onClick={() =>
                  openCitation?.({
                    filename: m.file_name || "document",
                    page: m.page_no ?? 1,
                    documentId: m.document_id,
                    datasetId: m.dataset_id,
                    excerpt: m.snippet,
                  })
                }
                className={cn(
                  "font-medium text-left",
                  openCitation ? "text-primary hover:underline cursor-pointer" : "text-foreground",
                )}
                title={openCitation ? t("chat.citation.open") : undefined}
              >
                {m.file_name || "document"}
              </button>
              {m.page_no != null ? (
                <span>
                  {t("chat.tool.page_short", { page: m.page_no })}
                  {m.line != null ? ` · ${t("chat.tool.line_short", { line: m.line })}` : ""}
                </span>
              ) : null}
            </div>
            {m.snippet ? (
              <p className="mt-0.5 truncate font-mono text-[0.95em] text-foreground/80">
                {m.snippet}
              </p>
            ) : null}
          </li>
        ))}
        {parsed.truncated ? (
          <li className="text-[0.714em] text-amber-700 dark:text-amber-400">
            {t("chat.tool.truncated")}
          </li>
        ) : null}
      </ul>
    );
  }
  if (parsed.kind === "read_pages") {
    if (parsed.pages.length === 0) {
      return (
        <p className="text-[0.786em] text-muted-foreground">{t("chat.tool.no_results")}</p>
      );
    }
    return (
      <div className="space-y-1.5">
        <div className="flex flex-wrap items-center gap-1.5 text-[0.786em]">
          <button
            type="button"
            disabled={!openCitation}
            onClick={() =>
              openCitation?.({
                filename: parsed.file_name || parsed.document_id || "document",
                page: parsed.pages[0]?.page_no ?? 1,
                documentId: parsed.document_id,
                datasetId: parsed.dataset_id,
                excerpt: sanitizeDatasetExcerpt(parsed.pages[0]?.text),
              })
            }
            className={cn(
              "inline-flex items-center gap-1 rounded-md font-medium text-left",
              openCitation ? "text-primary hover:underline cursor-pointer" : "text-foreground",
            )}
            title={openCitation ? t("chat.citation.open") : undefined}
          >
            <FileText className="size-3 shrink-0" aria-hidden />
            {parsed.file_name || parsed.document_id}
          </button>
          {parsed.citation ? (
            <span className="text-muted-foreground">{parsed.citation}</span>
          ) : null}
        </div>
        {parsed.pages.slice(0, compact ? 3 : 6).map((p, idx) => (
          <div
            key={`${p.page_no}-${idx}`}
            className="rounded-lg border border-border/50 bg-background/50 px-2.5 py-2"
          >
            <div className="flex flex-wrap items-center gap-1.5 text-[0.786em] text-muted-foreground">
              <button
                type="button"
                disabled={!openCitation}
                onClick={() =>
                  openCitation?.({
                    filename: parsed.file_name || parsed.document_id || "document",
                    page: p.page_no,
                    documentId: parsed.document_id,
                    datasetId: parsed.dataset_id,
                    excerpt: sanitizeDatasetExcerpt(p.text),
                  })
                }
                className={cn(
                  "font-medium text-left",
                  openCitation ? "text-primary hover:underline cursor-pointer" : "text-foreground",
                )}
                title={openCitation ? t("chat.citation.open") : undefined}
              >
                {t("projects_ws.docs_page_n", { page: p.page_no })}
              </button>
              {p.section ? <span>· {p.section}</span> : null}
              {p.kind ? <span>· {p.kind}</span> : null}
              {p.truncated ? (
                <span className="ml-auto text-amber-700 dark:text-amber-400">
                  {t("chat.tool.truncated")}
                </span>
              ) : null}
            </div>
            {p.text ? (
              <p className="mt-1 line-clamp-4 whitespace-pre-wrap text-[0.786em] leading-relaxed text-muted-foreground">
                {excerpt(p.text, 420)}
              </p>
            ) : (
              <p className="mt-1 text-[0.786em] text-muted-foreground">
                {t("projects_ws.docs_page_empty")}
              </p>
            )}
          </div>
        ))}
        {parsed.pages.length > (compact ? 3 : 6) ? (
          <p className="text-[0.714em] text-muted-foreground">
            +{parsed.pages.length - (compact ? 3 : 6)}
          </p>
        ) : null}
        {parsed.truncated || parsed.next_hint ? (
          <p className="text-[0.714em] text-amber-700 dark:text-amber-400">
            {t("chat.tool.truncated")}
          </p>
        ) : null}
      </div>
    );
  }
  if (parsed.kind === "fetch") {
    return (
      <div className="space-y-1 text-[0.786em]">
        <div className="flex flex-wrap items-center gap-1.5">
          <button
            type="button"
            disabled={!openCitation}
            onClick={() =>
              openCitation?.({
                filename: parsed.file_name || parsed.document_id || "document",
                page: 1,
                documentId: parsed.document_id,
                datasetId: parsed.dataset_id,
              })
            }
            className={cn(
              "inline-flex items-center gap-1 rounded-md font-medium text-left",
              openCitation ? "text-primary hover:underline cursor-pointer" : "text-foreground",
            )}
            title={openCitation ? t("chat.citation.open") : undefined}
          >
            <FileText className="size-3 shrink-0" aria-hidden />
            {parsed.file_name || parsed.document_id}
          </button>
        </div>
        {parsed.relative_path ? (
          <p className="truncate font-mono text-[0.95em] text-muted-foreground">
            {parsed.relative_path}
          </p>
        ) : null}
        {typeof parsed.size_bytes === "number" ? (
          <p className="text-muted-foreground">
            {Math.max(1, Math.round(parsed.size_bytes / 1024))} KB
          </p>
        ) : null}
      </div>
    );
  }
  return null;
}

function StatusDot({ running, isError }: { running: boolean; isError?: boolean }) {
  return (
    <span
      className={cn(
        "relative flex h-2 w-2 shrink-0 rounded-full",
        running ? "bg-amber-500" : isError ? "bg-destructive" : "bg-emerald-500",
      )}
    >
      {running ? (
        <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-amber-400 opacity-75" />
      ) : null}
    </span>
  );
}

/** Full / partial tool card body for `dataset_*` tools. */
export function DatasetToolCard({
  name,
  input,
  output,
  isError,
  status = "done",
  toolsView,
  tokens_in,
  tokens_out,
}: {
  name: string;
  input?: unknown;
  output?: string | null;
  isError?: boolean;
  status?: ToolStepStatus;
  toolsView: "full" | "partial" | "compact" | "hidden";
  tokens_in?: number;
  tokens_out?: number;
}) {
  const t = useT();
  const running = status === "running";
  const parsed = useMemo(() => parseDatasetToolOutput(name, output), [name, output]);
  const label = toolDisplayName(t, name);
  const inputPreview = datasetToolInputPreview(input);
  const failed = Boolean(isError) || parsed?.ok === false;

  if (toolsView === "partial") {
    return (
      <div
        className={cn(
          "rounded-xl border border-border/60 bg-muted/20 px-3 py-2 text-[0.857em] shadow-sm",
          failed && "border-destructive/35 bg-destructive/5",
        )}
      >
        <div className="flex items-center gap-2">
          <StatusDot running={running} isError={failed} />
          <DatasetToolIcon name={name} className="size-3.5 shrink-0 text-muted-foreground" />
          <span className="text-xs font-medium text-foreground">{label}</span>
          <span className="min-w-0 flex-1 truncate text-[0.786em] text-muted-foreground">
            {inputPreview}
          </span>
          {tokens_in !== undefined && tokens_out !== undefined ? (
            <span className="ml-auto shrink-0 rounded border border-border/50 bg-background/50 px-1.5 py-0.5 text-[0.643em] font-medium text-muted-foreground">
              {tokens_in} in / {tokens_out} out
            </span>
          ) : null}
        </div>
        <div className="mt-1.5">
          {running && !parsed ? (
            <span className="inline-flex items-center gap-1.5 text-[0.786em] text-muted-foreground">
              <Loader2 className="size-3 animate-spin" aria-hidden />
              {t("chat.tool.running", { name: label })}
            </span>
          ) : (
            <DatasetToolSummary parsed={parsed} />
          )}
        </div>
      </div>
    );
  }

  return (
    <div
      className={cn(
        "rounded-xl border border-border/60 bg-muted/20 px-3 py-2.5 text-[0.857em] shadow-sm",
        failed && "border-destructive/35 bg-destructive/5",
      )}
    >
      <div className="flex items-center gap-2 border-b border-border/40 pb-2">
        <StatusDot running={running} isError={failed} />
        <span className="flex size-7 shrink-0 items-center justify-center rounded-md border border-border/60 bg-background text-muted-foreground" aria-hidden>
          <DatasetToolIcon name={name} className="size-4" />
        </span>
        <div className="min-w-0 flex-1">
          <div className="text-[0.714em] font-semibold uppercase tracking-wide text-muted-foreground">
            {label}
          </div>
          {inputPreview ? (
            <div className="mt-0.5 truncate text-[0.857em] font-medium text-foreground" title={inputPreview}>
              {inputPreview}
            </div>
          ) : null}
        </div>
        {tokens_in !== undefined && tokens_out !== undefined ? (
          <span className="shrink-0 rounded border border-border/50 bg-background/50 px-1.5 py-0.5 text-[0.643em] font-medium text-muted-foreground">
            {tokens_in} in / {tokens_out} out
          </span>
        ) : null}
      </div>
      <div className="pt-2">
        {running && !parsed ? (
          <span className="inline-flex items-center gap-1.5 text-[0.786em] text-muted-foreground">
            <Loader2 className="size-3 animate-spin" aria-hidden />
            {t("chat.tool.running", { name: label })}
          </span>
        ) : (
          <DatasetToolDetails input={input} parsed={parsed} />
        )}
      </div>
    </div>
  );
}

/** Compact activity row for a `dataset_*` tool. */
export function CompactDatasetToolItem({
  tool,
  open,
  onToggle,
}: {
  tool: {
    name: string;
    input: unknown;
    output?: string;
    error?: string;
    isError?: boolean;
    status: ToolStepStatus;
  };
  open: boolean;
  onToggle: () => void;
}) {
  const t = useT();
  const running = tool.status === "running";
  const parsed = useMemo(() => parseDatasetToolOutput(tool.name, tool.output), [tool.name, tool.output]);
  const preview = datasetToolInputPreview(tool.input);
  const label = toolDisplayName(t, tool.name);

  return (
    <div className="min-w-0">
      <button
        type="button"
        onClick={onToggle}
        className={cn(
          "focus-ring group inline-flex max-w-full items-center gap-2 text-left text-[13px] transition-colors",
          tool.isError || parsed?.ok === false
            ? "text-destructive"
            : "text-muted-foreground hover:text-foreground",
        )}
        aria-expanded={open}
      >
        {running ? (
          <Loader2 size={13} className="shrink-0 animate-spin text-muted-foreground/85" aria-hidden />
        ) : (
          <DatasetToolIcon name={tool.name} className="size-3.5 shrink-0 text-muted-foreground/85" />
        )}
        <span className="min-w-0 truncate">
          {running ? (
            t("chat.tool.running", { name: label })
          ) : (
            <>
              {label}
              {preview ? (
                <span className="font-normal text-muted-foreground/80"> {preview}</span>
              ) : null}
            </>
          )}
        </span>
        <ChevronRight
          size={13}
          className={cn("shrink-0 opacity-50 transition-transform duration-200", open && "rotate-90")}
          aria-hidden
        />
      </button>
      {open ? (
        <div className="mt-1.5 rounded-lg border border-border/50 bg-muted/30 p-2.5 pl-3 text-[12px]">
          {tool.error ? (
            <p className="text-destructive">{tool.error}</p>
          ) : (
            <DatasetToolDetails input={tool.input} parsed={parsed} compact />
          )}
        </div>
      ) : null}
    </div>
  );
}
