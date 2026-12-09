"use client";

/**
 * "File di progetto" section of the chat's right panel ("File" tab,
 * `ArtifactsPanel`), shown only inside a project chat.
 *
 * Lists the project's context documents (the same ones of the "Documenti" tab
 * on the project page, `DocumentsSection`), styled like the session-file
 * folders above it so the two blocks read as one panel:
 * - everyone sees name, size and extraction state, with a spinner while a
 *   document is being analysed (the list is polled meanwhile), and can
 *   download the original;
 * - the owner (`project.can_manage`) uploads from here too (drop on the box or
 *   click "Carica"), retries a failed extraction and deletes a document
 *   (same confirmation dialog and texts as the project page).
 *
 * Every write is re-checked by the backend (`403 project_owner_only`).
 */

import { useCallback, useEffect, useRef, useState } from "react";
import {
  ChevronDown,
  ChevronRight,
  DownloadIcon,
  FolderKanban,
  Loader2,
  RefreshCw,
  RotateCcw,
  Trash2,
  Upload,
} from "lucide-react";

import { ModalShell } from "@/components/my-profiles/ModalShell";
import { getFileIconConfig } from "@/components/dock/ArtifactsPanel";
import { docMeta, errorText, POLL_MS } from "@/components/projects/DocumentsSection";
import { secondaryBtn } from "@/components/projects/project-ui";
import {
  deleteProjectDocument,
  downloadProjectDocument,
  getProject,
  listProjectDocuments,
  retryProjectDocument,
  uploadProjectDocument,
  type ProjectDocument,
  type ProjectDocumentsList,
} from "@/lib/api/projects";
import { useStoredToken, useStoredUserId } from "@/lib/auth/use-stored-auth";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";

export function ProjectFilesSection({
  projectSlug,
  projectName,
}: {
  /** Project of the current chat (`conversations.project_id`). */
  projectSlug: string;
  projectName: string;
}) {
  const t = useT();
  const userId = useStoredUserId();
  const token = useStoredToken();

  const [data, setData] = useState<ProjectDocumentsList | null>(null);
  // Owner rights come from the project itself: the chat only knows slug/name.
  const [canManage, setCanManage] = useState(false);
  const [expanded, setExpanded] = useState(true);
  const [loading, setLoading] = useState(false);
  const [uploading, setUploading] = useState<string | null>(null);
  const [dragging, setDragging] = useState(false);
  const [errors, setErrors] = useState<string[]>([]);
  // Document waiting for the delete confirmation, and the request in flight.
  const [confirmDelete, setConfirmDelete] = useState<ProjectDocument | null>(null);
  const [deleting, setDeleting] = useState(false);
  const inputRef = useRef<HTMLInputElement | null>(null);

  const load = useCallback(async () => {
    if (!userId) return;
    setLoading(true);
    try {
      setData(await listProjectDocuments(userId, projectSlug, token));
    } catch (err) {
      setErrors([errorText(t, err)]);
    } finally {
      setLoading(false);
    }
  }, [userId, token, projectSlug, t]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- fetch on mount / project change
    void load();
  }, [load]);

  useEffect(() => {
    if (!userId) return;
    let alive = true;
    getProject(userId, projectSlug, token)
      .then((p) => alive && setCanManage(Boolean(p.can_manage)))
      .catch(() => alive && setCanManage(false));
    return () => {
      alive = false;
    };
  }, [userId, token, projectSlug]);

  // Poll while extractions run, so the spinner turns into pages / errors.
  const processing = data?.documents.some((d) => d.status === "processing") ?? false;
  useEffect(() => {
    if (!processing) return;
    const id = window.setInterval(() => void load(), POLL_MS);
    return () => window.clearInterval(id);
  }, [processing, load]);

  /** Upload files one after the other; each failure is reported, the rest go on. */
  const uploadFiles = async (files: File[]) => {
    if (!canManage || files.length === 0) return;
    setExpanded(true);
    const failed: string[] = [];
    for (const file of files) {
      setUploading(file.name);
      try {
        await uploadProjectDocument(userId, projectSlug, file, token);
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
      const blob = await downloadProjectDocument(userId, projectSlug, d.id, token);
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
      await retryProjectDocument(userId, projectSlug, d.id, token);
      await load();
    } catch (err) {
      setErrors([errorText(t, err, d.name)]);
    }
  };

  /** Delete the confirmed document (owner; re-checked by the backend). */
  const remove = async () => {
    if (!confirmDelete) return;
    setDeleting(true);
    try {
      await deleteProjectDocument(userId, projectSlug, confirmDelete.id, token);
      setConfirmDelete(null);
      await load();
    } catch (err) {
      setErrors([errorText(t, err, confirmDelete.name)]);
      setConfirmDelete(null);
    } finally {
      setDeleting(false);
    }
  };

  const docs = data?.documents ?? [];
  const accept = data?.limits.allowed_types.map((x) => `.${x}`).join(",");

  return (
    <div className="space-y-2">
      {/* Section header: same style as "File di sessione" above. */}
      <div className="mb-3 flex items-center justify-between border-b border-border/15 px-1 py-1 pb-2">
        <h3 className="flex min-w-0 select-none items-center gap-1.5 text-[0.786em] font-bold uppercase tracking-wider text-muted-foreground/60">
          <FolderKanban size={12} className="shrink-0" aria-hidden />
          <span className="truncate">{t("artifacts.project_files")}</span>
        </h3>
        <div className="flex shrink-0 items-center gap-1">
          {canManage ? (
            <button
              type="button"
              onClick={() => inputRef.current?.click()}
              disabled={uploading !== null}
              className="flex select-none items-center gap-1 rounded px-1.5 py-0.5 text-[0.714em] text-muted-foreground/60 transition-all hover:bg-muted/50 hover:text-foreground disabled:cursor-wait"
              title={t("artifacts.project_files_upload")}
            >
              <Upload size={10} aria-hidden />
              {t("artifacts.project_files_upload")}
            </button>
          ) : null}
          <button
            type="button"
            onClick={() => void load()}
            className="flex select-none items-center gap-1 rounded px-1.5 py-0.5 text-[0.714em] text-muted-foreground/60 transition-all hover:bg-muted/50 hover:text-foreground"
            title={t("artifacts.refresh")}
          >
            <RefreshCw size={10} className={cn(loading && "animate-spin")} aria-hidden />
            {t("artifacts.refresh")}
          </button>
        </div>
      </div>

      {canManage ? (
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
      ) : null}

      {/* Folder box, like the session-file folders; the owner can drop on it. */}
      <div
        onDragOver={
          canManage
            ? (e) => {
                if (!e.dataTransfer.types.includes("Files")) return;
                e.preventDefault();
                setDragging(true);
              }
            : undefined
        }
        onDragLeave={canManage ? () => setDragging(false) : undefined}
        onDrop={
          canManage
            ? (e) => {
                if (!e.dataTransfer.files.length) return;
                e.preventDefault();
                setDragging(false);
                void uploadFiles(Array.from(e.dataTransfer.files));
              }
            : undefined
        }
        className={cn(
          "overflow-hidden rounded-xl border bg-card/40 shadow-2xs transition-all duration-200 dark:bg-zinc-900/40",
          dragging ? "border-sky-500/60 ring-2 ring-sky-500/30" : "border-border/50 dark:border-white/10",
        )}
      >
        <button
          type="button"
          onClick={() => setExpanded((v) => !v)}
          className="flex w-full cursor-pointer select-none items-center justify-between px-3 py-2 text-xs font-semibold text-foreground transition-colors hover:bg-muted/40"
        >
          <div className="flex min-w-0 items-center gap-2">
            {expanded ? (
              <ChevronDown size={14} className="shrink-0 text-muted-foreground/75" aria-hidden />
            ) : (
              <ChevronRight size={14} className="shrink-0 text-muted-foreground/75" aria-hidden />
            )}
            <div className="flex shrink-0 items-center justify-center rounded border border-sky-500/30 bg-sky-500/10 p-1 dark:bg-sky-500/20">
              <FolderKanban size={13} className="text-sky-500 dark:text-sky-400" aria-hidden />
            </div>
            <span className="truncate">{projectName}</span>
          </div>
          <span className="rounded-full border border-border/30 bg-muted/65 px-1.5 py-0.5 text-[0.714em] text-muted-foreground">
            {docs.length}
          </span>
        </button>

        {expanded ? (
          <div className="space-y-1 border-t border-border/35 bg-card/10 p-2">
            {uploading ? (
              <div className="flex items-center gap-2.5 rounded-md px-2.5 py-1.5 pl-8 text-xs text-muted-foreground">
                <Loader2 size={13} className="shrink-0 animate-spin" aria-hidden />
                <span className="truncate">{t("projects_ws.docs_uploading", { name: uploading })}</span>
              </div>
            ) : null}

            {data === null ? (
              <p className="select-none px-3 py-2 pl-8 text-[0.786em] italic text-muted-foreground/50">
                {t("projects_ws.loading")}
              </p>
            ) : docs.length === 0 && !uploading ? (
              <p className="select-none px-3 py-2 pl-8 text-[0.786em] italic text-muted-foreground/50">
                {canManage ? t("artifacts.project_files_empty_owner") : t("projects_ws.docs_empty")}
              </p>
            ) : (
              docs.map((d) => {
                const meta = docMeta(t, d);
                const icon = getFileIconConfig({ title: d.name, typeLabel: d.mime || "file" });
                return (
                  <div
                    key={d.id}
                    className="group relative flex items-center justify-between rounded-md px-2.5 py-1.5 pl-8 text-xs text-muted-foreground transition-all duration-150 hover:bg-card/65 hover:text-foreground"
                  >
                    <div className="flex min-w-0 flex-1 items-center gap-2.5">
                      <div className={cn("flex shrink-0 items-center justify-center rounded p-1", icon.bgClass)}>
                        {d.status === "processing" ? (
                          <Loader2 size={13} className={cn("animate-spin", icon.iconClass)} aria-hidden />
                        ) : (
                          <icon.icon size={13} className={icon.iconClass} aria-hidden />
                        )}
                      </div>
                      <div className="min-w-0 flex-1 pr-2">
                        <span className="block truncate text-xs font-medium text-foreground/85 group-hover:text-foreground">
                          {d.name}
                        </span>
                        <span
                          className={cn(
                            "block truncate text-[0.714em]",
                            meta.warn ? "text-amber-600 dark:text-amber-400" : "text-muted-foreground/60",
                          )}
                          title={meta.text}
                        >
                          {meta.text}
                        </span>
                      </div>
                    </div>
                    <div className="flex shrink-0 items-center gap-0.5 opacity-0 transition-opacity group-hover:opacity-100 focus-within:opacity-100">
                      {canManage && d.status === "failed" ? (
                        <button
                          type="button"
                          onClick={() => void retry(d)}
                          className="focus-ring rounded p-1 text-muted-foreground hover:bg-muted hover:text-foreground"
                          title={t("projects_ws.docs_retry")}
                          aria-label={t("projects_ws.docs_retry")}
                        >
                          <RotateCcw size={13} aria-hidden />
                        </button>
                      ) : null}
                      <button
                        type="button"
                        onClick={() => void download(d)}
                        className="focus-ring rounded p-1 text-muted-foreground hover:bg-muted hover:text-foreground"
                        title={t("projects_ws.docs_download")}
                        aria-label={t("projects_ws.docs_download")}
                      >
                        <DownloadIcon size={13} aria-hidden />
                      </button>
                      {canManage ? (
                        <button
                          type="button"
                          onClick={() => setConfirmDelete(d)}
                          className="focus-ring rounded p-1 text-muted-foreground hover:bg-destructive/10 hover:text-destructive"
                          title={t("projects_ws.docs_delete")}
                          aria-label={t("projects_ws.docs_delete")}
                        >
                          <Trash2 size={13} aria-hidden />
                        </button>
                      ) : null}
                    </div>
                  </div>
                );
              })
            )}
          </div>
        ) : null}
      </div>

      {errors.length > 0 ? (
        <div className="space-y-1 px-1">
          {errors.map((e, i) => (
            <p key={i} className="text-[0.786em] text-destructive">
              {e}
            </p>
          ))}
        </div>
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
              <button
                type="button"
                className={secondaryBtn}
                onClick={() => setConfirmDelete(null)}
              >
                {t("btn.cancel")}
              </button>
              <button
                type="button"
                disabled={deleting}
                className="focus-ring inline-flex cursor-pointer items-center gap-1.5 rounded-xl bg-destructive px-4 py-2 text-xs font-semibold text-white transition hover:brightness-110 disabled:opacity-50 sm:text-sm"
                onClick={() => void remove()}
              >
                {deleting ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />
                ) : (
                  <Trash2 className="h-3.5 w-3.5" aria-hidden />
                )}
                {t("projects_ws.docs_delete")}
              </button>
            </>
          }
        >
          <p className="text-sm text-muted-foreground">{t("projects_ws.docs_delete_body")}</p>
        </ModalShell>
      ) : null}
    </div>
  );
}
