"use client";

/**
 * "Documenti" of the project page (PLAN_projects.md phase 3): first tab of
 * the project side panel (`ProjectSidePanel`, `variant="panel"`).
 *
 * Context documents are shared by every chat of the project: the agent reads
 * their extracted text with the sandbox tools under `project/`.
 * - Everyone sees the list (name, size, extraction state, pages) and can
 *   download the original.
 * - The owner (`project.can_manage`) uploads by drag & drop or file picker
 *   (several files, sent one after the other), retries a failed extraction
 *   and deletes (with confirmation).
 * - While a document is `processing` the list is polled every few seconds and
 *   the row shows the extraction progress ("45 / 200").
 *
 * Limits come from the backend list (`limits`); every write is re-checked by
 * the backend, whose error codes are shown as translated messages.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  Download,
  FileText,
  Loader2,
  RotateCcw,
  Trash2,
  Upload,
} from "lucide-react";

import { ModalShell } from "@/components/my-profiles/ModalShell";
import { getFileIconConfig } from "@/components/dock/ArtifactsPanel";
import {
  deleteProjectDocument,
  downloadProjectDocument,
  listProjectDocuments,
  ProjectsError,
  retryProjectDocument,
  uploadProjectDocument,
  type Project,
  type ProjectDocument,
  type ProjectDocumentsList,
} from "@/lib/api/projects";
import { useStoredToken, useStoredUserId } from "@/lib/auth/use-stored-auth";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";
import { iconBtn, secondaryBtn, SectionHeading, sectionCls } from "./project-ui";

/** Poll interval while at least one document is being extracted. */
export const POLL_MS = 3000;

/** "1,2 MB" / "820 KB" in the UI language. */
function formatSize(bytes: number): string {
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toLocaleString(undefined, { maximumFractionDigits: 1 })} MB`;
  return `${Math.max(1, Math.round(bytes / 1024))} KB`;
}

type T = ReturnType<typeof useT>;

/** Translated text of an upload / action error (backend `detail.code`). */
export function errorText(t: T, err: unknown, fileName?: string): string {
  const prefix = fileName ? `${fileName}: ` : "";
  if (err instanceof ProjectsError) {
    const known: Record<string, string> = {
      project_document_type_not_allowed: "projects_ws.docs_err_type",
      project_document_too_large: "projects_ws.docs_err_size",
      project_documents_limit: "projects_ws.docs_err_count",
      project_storage_limit: "projects_ws.docs_err_storage",
      project_document_duplicate: "projects_ws.docs_err_duplicate",
      project_document_empty: "projects_ws.docs_err_empty",
      project_owner_only: "projects_ws.docs_err_owner",
    };
    const key = known[err.code];
    if (key)
      return prefix + t(key, { limit: err.limit ?? "", name: String(err.details?.name ?? "") });
  }
  return prefix + (err instanceof Error ? err.message : String(err));
}

/**
 * Second line of a document row: size plus extraction state. Backend notes
 * are short codes (`page_limit: …`, `no_text: …`, `ocr_not_configured`,
 * `conversion_unavailable: …`) mapped to translated hints.
 */
export function docMeta(t: T, d: ProjectDocument): { text: string; warn: boolean } {
  const size = formatSize(d.size_bytes);
  if (d.status === "processing") {
    // "pagina 45 di 200" once the extraction reports progress.
    const progress =
      d.pages_done && d.pages_total
        ? t("projects_ws.docs_progress", { done: d.pages_done, total: d.pages_total })
        : t("projects_ws.docs_processing");
    return { text: `${size} · ${progress}`, warn: false };
  }
  const msg = d.message ?? "";
  if (d.status === "failed") {
    let reason = t("projects_ws.docs_failed");
    if (msg.startsWith("ocr_not_configured") || msg.includes("OCR not configured"))
      reason = t("projects_ws.docs_failed_ocr");
    else if (msg.startsWith("conversion_")) reason = t("projects_ws.docs_failed_conversion");
    else if (msg.startsWith("no_text")) reason = t("projects_ws.docs_failed_no_text");
    return { text: `${size} · ${reason}`, warn: true };
  }
  const isPdf = d.name.toLowerCase().endsWith(".pdf");
  const units = t(isPdf ? "projects_ws.docs_pages" : "projects_ws.docs_parts", {
    count: d.page_count ?? 0,
  });
  if (msg.startsWith("page_limit"))
    return {
      text: `${size} · ${t("projects_ws.docs_note_limit", { count: d.page_count ?? 0, total: d.pages_total ?? 0 })}`,
      warn: true,
    };
  if (msg.startsWith("no_text") || msg.startsWith("ocr_failed"))
    return { text: `${size} · ${units} · ${t("projects_ws.docs_note_no_text")}`, warn: true };
  return { text: `${size} · ${units}`, warn: false };
}

export function DocumentsSection({
  project,
  variant = "card",
}: {
  project: Project;
  /**
   * `"panel"`: "Documenti" tab of the project side panel (`ProjectSidePanel`):
   * no card frame, a large centered drop zone, then the uploaded documents
   * under their own heading.
   */
  variant?: "card" | "panel";
}) {
  const panel = variant === "panel";
  const t = useT();
  const userId = useStoredUserId();
  const token = useStoredToken();
  const canManage = project.can_manage;

  const [data, setData] = useState<ProjectDocumentsList | null>(null);
  const [errors, setErrors] = useState<string[]>([]);
  const [uploading, setUploading] = useState<string | null>(null);
  const [dragging, setDragging] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState<ProjectDocument | null>(null);
  const [busy, setBusy] = useState(false);
  const inputRef = useRef<HTMLInputElement | null>(null);

  const load = useCallback(async () => {
    try {
      setData(await listProjectDocuments(userId, project.slug, token));
    } catch (err) {
      setErrors([errorText(t, err)]);
      setData((d) => d ?? { documents: [], usage: { documents: 0, bytes: 0 }, limits: { max_document_mb: 0, max_documents: 0, max_storage_mb: 0, max_pages: 0, allowed_types: [] } });
    }
  }, [userId, token, project.slug, t]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- fetch on mount / project change
    void load();
  }, [load]);

  // Poll while extractions run, so "In elaborazione" turns into pages / errors.
  const processing = data?.documents.some((d) => d.status === "processing") ?? false;
  useEffect(() => {
    if (!processing) return;
    const id = window.setInterval(() => void load(), POLL_MS);
    return () => window.clearInterval(id);
  }, [processing, load]);

  /** Upload files one after the other; each failure is reported, the rest go on. */
  const uploadFiles = async (files: File[]) => {
    if (!canManage || files.length === 0) return;
    const failed: string[] = [];
    for (const file of files) {
      setUploading(file.name);
      try {
        await uploadProjectDocument(userId, project.slug, file, token);
      } catch (err) {
        failed.push(errorText(t, err, file.name));
      }
    }
    setUploading(null);
    setErrors(failed);
    await load();
  };

  const download = async (d: ProjectDocument) => {
    try {
      const blob = await downloadProjectDocument(userId, project.slug, d.id, token);
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = d.name;
      a.click();
      // Let the browser start the download before freeing the object URL.
      window.setTimeout(() => URL.revokeObjectURL(url), 10_000);
    } catch (err) {
      setErrors([errorText(t, err, d.name)]);
    }
  };

  const retry = async (d: ProjectDocument) => {
    try {
      await retryProjectDocument(userId, project.slug, d.id, token);
      await load();
    } catch (err) {
      setErrors([errorText(t, err, d.name)]);
    }
  };

  const remove = async () => {
    if (!confirmDelete) return;
    setBusy(true);
    try {
      await deleteProjectDocument(userId, project.slug, confirmDelete.id, token);
      setConfirmDelete(null);
      await load();
    } catch (err) {
      setErrors([errorText(t, err, confirmDelete.name)]);
      setConfirmDelete(null);
    } finally {
      setBusy(false);
    }
  };

  const docs = data?.documents ?? [];
  const limits = data?.limits;
  const accept = limits?.allowed_types.map((x) => `.${x}`).join(",");

  return (
    <section className={panel ? "pt-4" : sectionCls}>
      {panel ? null : (
        <SectionHeading
          icon={<FileText className="h-4 w-4" aria-hidden />}
          title={t("projects_ws.docs")}
          count={data ? docs.length : undefined}
        />
      )}

      {canManage ? (
        <div className={panel ? "px-4 pb-4" : "px-4 pb-3"}>
          {/* Drop zone (owner only): click or drop several files. */}
          <button
            type="button"
            disabled={uploading !== null}
            onClick={() => inputRef.current?.click()}
            onDragOver={(e) => {
              e.preventDefault();
              setDragging(true);
            }}
            onDragLeave={() => setDragging(false)}
            onDrop={(e) => {
              e.preventDefault();
              setDragging(false);
              void uploadFiles(Array.from(e.dataTransfer.files));
            }}
            className={cn(
              "focus-ring flex w-full cursor-pointer flex-col items-center gap-1 rounded-2xl border border-dashed px-3 text-center transition disabled:cursor-wait",
              // Panel: the drop zone is the main element of the tab.
              panel ? "min-h-44 justify-center gap-2 py-10" : "py-4",
              dragging
                ? "border-primary bg-primary/5"
                : "border-border hover:bg-muted/50 dark:border-white/15 dark:hover:bg-zinc-800/40",
            )}
          >
            {uploading ? (
              <Loader2
                className={cn(panel ? "h-6 w-6" : "h-4 w-4", "animate-spin text-muted-foreground")}
                aria-hidden
              />
            ) : (
              <Upload className={cn(panel ? "h-6 w-6" : "h-4 w-4", "text-muted-foreground")} aria-hidden />
            )}
            <span className="text-xs font-medium text-foreground">
              {uploading ? t("projects_ws.docs_uploading", { name: uploading }) : t("projects_ws.docs_drop")}
            </span>
            {limits ? (
              <span className="text-[11px] text-muted-foreground">
                {t("projects_ws.docs_drop_hint", {
                  types: limits.allowed_types.join(", "),
                  mb: limits.max_document_mb,
                })}
              </span>
            ) : null}
          </button>
          <input
            ref={inputRef}
            type="file"
            multiple
            accept={accept}
            className="hidden"
            onChange={(e) => {
              const files = Array.from(e.target.files ?? []);
              e.target.value = "";
              void uploadFiles(files);
            }}
          />
        </div>
      ) : null}

      {panel ? (
        <SectionHeading
          icon={<FileText className="h-4 w-4" aria-hidden />}
          title={t("projects_ws.docs_uploaded")}
          count={data ? docs.length : undefined}
        />
      ) : null}

      {data === null ? (
        <p className="px-5 pb-5 text-xs text-muted-foreground">{t("projects_ws.loading")}</p>
      ) : docs.length === 0 ? (
        <p className="px-5 pb-5 text-xs text-muted-foreground">
          {canManage ? t("projects_ws.docs_empty_owner") : t("projects_ws.docs_empty")}
        </p>
      ) : (
        <ul className="px-2 pb-2">
          {docs.map((d) => {
            const meta = docMeta(t, d);
            // Icon and colour by file type (PDF red, Word blue, Excel green, …),
            // the same palette as the chat's file panel.
            const icon = getFileIconConfig({ title: d.name, typeLabel: d.mime || "file" });
            return (
              <li
                key={d.id}
                className="group flex items-center gap-3 rounded-xl px-3 py-2 hover:bg-muted/40 dark:hover:bg-zinc-800/30"
              >
                <span
                  className={cn(
                    "flex h-8 w-8 shrink-0 items-center justify-center rounded-lg",
                    d.status === "failed" ? "bg-muted text-muted-foreground dark:bg-zinc-800" : icon.bgClass,
                  )}
                >
                  {d.status === "processing" ? (
                    <Loader2 className={cn("h-4 w-4 animate-spin", icon.iconClass)} aria-hidden />
                  ) : d.status === "failed" ? (
                    <AlertTriangle className="h-4 w-4 text-amber-600 dark:text-amber-400" aria-hidden />
                  ) : (
                    <icon.icon className={cn("h-4 w-4", icon.iconClass)} aria-hidden />
                  )}
                </span>
                <div className="min-w-0 flex-1">
                  <p className="truncate text-sm font-medium text-foreground" title={d.name}>
                    {d.name}
                  </p>
                  <p
                    className={cn(
                      "truncate text-[11px]",
                      meta.warn ? "text-amber-700 dark:text-amber-400" : "text-muted-foreground",
                    )}
                    title={d.message ?? undefined}
                  >
                    {meta.text}
                  </p>
                </div>
                <div className="flex shrink-0 items-center opacity-100 sm:opacity-0 sm:group-hover:opacity-100 sm:group-focus-within:opacity-100">
                  <button
                    type="button"
                    className={cn(iconBtn, "h-8 w-8")}
                    title={t("projects_ws.docs_download")}
                    aria-label={`${t("projects_ws.docs_download")}: ${d.name}`}
                    onClick={() => void download(d)}
                  >
                    <Download className="h-4 w-4" aria-hidden />
                  </button>
                  {canManage && d.status !== "processing" && (d.status === "failed" || d.message) ? (
                    <button
                      type="button"
                      className={cn(iconBtn, "h-8 w-8")}
                      title={t("projects_ws.docs_retry")}
                      aria-label={`${t("projects_ws.docs_retry")}: ${d.name}`}
                      onClick={() => void retry(d)}
                    >
                      <RotateCcw className="h-4 w-4" aria-hidden />
                    </button>
                  ) : null}
                  {canManage ? (
                    <button
                      type="button"
                      className={cn(iconBtn, "h-8 w-8 hover:text-destructive")}
                      title={t("projects_ws.docs_delete")}
                      aria-label={`${t("projects_ws.docs_delete")}: ${d.name}`}
                      onClick={() => setConfirmDelete(d)}
                    >
                      <Trash2 className="h-4 w-4" aria-hidden />
                    </button>
                  ) : null}
                </div>
              </li>
            );
          })}
        </ul>
      )}

      {errors.length > 0 ? (
        <div className="space-y-1 px-5 pb-3">
          {errors.map((e, i) => (
            <p key={i} className="text-xs text-destructive">
              {e}
            </p>
          ))}
        </div>
      ) : null}

      {data && limits && limits.max_documents > 0 ? (
        <p className="border-t border-border/60 px-5 py-3 text-[11px] text-muted-foreground dark:border-white/10">
          {t("projects_ws.docs_usage", {
            count: data.usage.documents,
            max: limits.max_documents,
            used: formatSize(data.usage.bytes),
            total: `${limits.max_storage_mb} MB`,
          })}
        </p>
      ) : null}

      {confirmDelete ? (
        <ModalShell
          danger
          icon={<Trash2 className="h-5 w-5" aria-hidden />}
          title={t("projects_ws.docs_delete_title")}
          subtitle={confirmDelete.name}
          closeLabel={t("btn.cancel")}
          onClose={() => setConfirmDelete(null)}
          footer={
            <>
              <button type="button" className={secondaryBtn} onClick={() => setConfirmDelete(null)}>
                {t("btn.cancel")}
              </button>
              <button
                type="button"
                disabled={busy}
                className="focus-ring inline-flex cursor-pointer items-center gap-1.5 rounded-xl bg-destructive px-4 py-2 text-xs font-semibold text-white transition hover:brightness-110 disabled:opacity-50 sm:text-sm"
                onClick={() => void remove()}
              >
                <Trash2 className="h-3.5 w-3.5" aria-hidden />
                {t("projects_ws.docs_delete")}
              </button>
            </>
          }
        >
          <p className="text-sm text-muted-foreground">{t("projects_ws.docs_delete_body")}</p>
        </ModalShell>
      ) : null}
    </section>
  );
}
