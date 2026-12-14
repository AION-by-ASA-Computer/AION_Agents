"use client";

/**
 * "Documenti" tab of the admin Agents (profiles) editor.
 *
 * Knowledge documents of a global agent: company documents (procedures, how
 * data is laid out…) that every chat of the agent can read, whoever the user,
 * as long as they may use the agent. Backend `src/agent_documents.py`, API
 * `/admin/profiles/{slug}/documents*` (`src/api/admin_agent_documents.py`).
 *
 * The admin uploads files (button or drop on the box), sees each document's
 * extraction state (the text is split into pages in the background, the same
 * pipeline as project documents; the list is polled while one runs),
 * downloads the original, retries a failed extraction and deletes a document.
 * Limits (types, size, count, space) are the project ones and come with the
 * list. Read-only without write rights; a draft agent must be saved first,
 * because documents live in its folder (`config/profiles/<slug>/docs`).
 */

import { useCallback, useEffect, useRef, useState } from "react";
import {
  DownloadIcon,
  FileArchive,
  FileCode,
  FileImage,
  FileSpreadsheet,
  FileText,
  Loader2,
  Presentation,
  RotateCcw,
  Trash2,
  Upload,
  type LucideIcon,
} from "lucide-react";

import { Dialog } from "@/components/profiles/Dialog";
import { dangerBtn, ghostBtn, outlineBtn } from "@/components/ui/classes";
import { apiBase } from "@/lib/api";
import { apiFetch } from "@/lib/api/headers";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";

/** Extraction state: text being extracted, readable, or not. */
type DocStatus = "processing" | "ready" | "failed";

type AgentDocument = {
  id: number;
  name: string;
  mime?: string | null;
  size_bytes: number;
  status: DocStatus;
  page_count?: number | null;
  pages_total?: number | null;
  pages_done?: number | null;
  /** Failure reason, or a caveat when ready. */
  message?: string | null;
  /** Path the agent reads (`agent/docs/<file>`). */
  path: string;
  uploaded_at?: string | null;
};

type DocumentsList = {
  documents: AgentDocument[];
  usage: { documents: number; bytes: number };
  limits: {
    max_document_mb: number;
    max_documents: number;
    max_storage_mb: number;
    max_pages: number;
    allowed_types: string[];
  };
};

/** How often the list is refreshed while an extraction runs. */
const POLL_MS = 3000;
const k = "admin_profiles.documents";

/** "1.2 MB" / "820 KB" in the UI language. */
function formatSize(bytes: number): string {
  if (bytes >= 1024 * 1024)
    return `${(bytes / (1024 * 1024)).toLocaleString(undefined, { maximumFractionDigits: 1 })} MB`;
  return `${Math.max(1, Math.round(bytes / 1024))} KB`;
}

/** Backend `detail.code` (+ `limit`) of a failed response, as an Error. */
async function failure(res: Response): Promise<Error & { code?: string; limit?: number }> {
  let code = `http_${res.status}`;
  let limit: number | undefined;
  try {
    const body = (await res.json()) as { detail?: { code?: string; limit?: number } | string };
    if (body.detail && typeof body.detail === "object") {
      code = body.detail.code ?? code;
      limit = body.detail.limit;
    } else if (typeof body.detail === "string") code = body.detail;
  } catch {
    /* non-JSON body */
  }
  return Object.assign(new Error(code), { code, limit });
}

/**
 * Icon and colours of a document by file type, the palette of chat-ui's file
 * panel (`getFileIconConfig`): PDF red, Word blue, spreadsheets green, slides
 * orange, images violet, text / data grey-blue.
 */
function docIcon(name: string): { icon: LucideIcon; box: string; fg: string } {
  const ext = name.toLowerCase().split(".").pop() ?? "";
  if (ext === "pdf") return { icon: FileText, box: "bg-rose-500/10 border-rose-500/20", fg: "text-rose-500 dark:text-rose-400" };
  if (["doc", "docx", "odt", "rtf"].includes(ext))
    return { icon: FileText, box: "bg-blue-500/10 border-blue-500/20", fg: "text-blue-500 dark:text-blue-400" };
  if (["xls", "xlsx", "csv", "ods", "tsv"].includes(ext))
    return { icon: FileSpreadsheet, box: "bg-emerald-500/10 border-emerald-500/20", fg: "text-emerald-600 dark:text-emerald-400" };
  if (["ppt", "pptx", "odp"].includes(ext))
    return { icon: Presentation, box: "bg-orange-500/10 border-orange-500/20", fg: "text-orange-500 dark:text-orange-400" };
  if (["png", "jpg", "jpeg", "gif", "webp", "bmp", "tif", "tiff"].includes(ext))
    return { icon: FileImage, box: "bg-violet-500/10 border-violet-500/20", fg: "text-violet-500 dark:text-violet-400" };
  if (["zip", "7z", "rar", "tar", "gz"].includes(ext))
    return { icon: FileArchive, box: "bg-amber-500/10 border-amber-500/20", fg: "text-amber-600 dark:text-amber-400" };
  if (["json", "md", "xml", "yaml", "yml"].includes(ext))
    return { icon: FileCode, box: "bg-sky-500/10 border-sky-500/20", fg: "text-sky-600 dark:text-sky-400" };
  return { icon: FileText, box: "bg-muted border-border", fg: "text-muted-foreground" };
}

type Props = {
  /** Slug of the agent being edited. */
  slug: string;
  /** False for a draft not saved yet: documents need the agent folder. */
  persisted: boolean;
  readOnly?: boolean;
  /** Called with the number of documents after every load (tab badge). */
  onCount?: (count: number) => void;
};

export function ProfileDocumentsSection({ slug, persisted, readOnly, onCount }: Props) {
  const t = useT();
  const [data, setData] = useState<DocumentsList | null>(null);
  const [uploading, setUploading] = useState<string | null>(null);
  const [dragging, setDragging] = useState(false);
  const [errors, setErrors] = useState<string[]>([]);
  const [confirmDelete, setConfirmDelete] = useState<AgentDocument | null>(null);
  const [deleting, setDeleting] = useState(false);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const url = `${apiBase()}/admin/profiles/${encodeURIComponent(slug)}/documents`;

  /** Translated message of an upload / action error, prefixed by the file name. */
  const errorText = useCallback(
    (err: unknown, name?: string) => {
      const e = err as { code?: string; limit?: number };
      const known: Record<string, string> = {
        agent_document_type_not_allowed: "err_type",
        agent_document_too_large: "err_size",
        agent_documents_limit: "err_count",
        agent_storage_limit: "err_storage",
        agent_document_duplicate: "err_duplicate",
        agent_document_empty: "err_empty",
        resource_not_manageable: "err_forbidden",
      };
      const key = e?.code ? known[e.code] : undefined;
      const msg = key ? t(`${k}.${key}`, { limit: e.limit ?? "" }) : err instanceof Error ? err.message : String(err);
      return name ? `${name}: ${msg}` : msg;
    },
    [t],
  );

  const load = useCallback(async () => {
    if (!persisted) return;
    try {
      const res = await apiFetch(url);
      if (!res.ok) throw await failure(res);
      const list = (await res.json()) as DocumentsList;
      setData(list);
      onCount?.(list.documents.length);
    } catch (err) {
      setErrors([errorText(err)]);
    }
  }, [url, persisted, errorText, onCount]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- fetch on mount / agent change
    void load();
  }, [load]);

  // Poll while extractions run, so the spinner turns into pages / errors.
  const processing = data?.documents.some((d) => d.status === "processing") ?? false;
  useEffect(() => {
    if (!processing) return;
    const id = window.setInterval(() => void load(), POLL_MS);
    return () => window.clearInterval(id);
  }, [processing, load]);

  /** Upload files one after the other; each failure is reported, the rest go on. */
  const uploadFiles = async (files: File[]) => {
    if (readOnly || files.length === 0) return;
    const failed: string[] = [];
    for (const file of files) {
      setUploading(file.name);
      const form = new FormData();
      form.append("file", file, file.name);
      try {
        // No Content-Type: the browser sets the multipart boundary.
        const res = await apiFetch(url, { method: "POST", body: form });
        if (!res.ok) throw await failure(res);
      } catch (err) {
        failed.push(errorText(err, file.name));
      }
    }
    setUploading(null);
    setErrors(failed);
    await load();
  };

  const download = async (d: AgentDocument) => {
    try {
      const res = await apiFetch(`${url}/${d.id}/download`);
      if (!res.ok) throw await failure(res);
      const href = URL.createObjectURL(await res.blob());
      const a = document.createElement("a");
      a.href = href;
      a.download = d.name;
      a.click();
      // Let the browser start the download before freeing the object URL.
      window.setTimeout(() => URL.revokeObjectURL(href), 10_000);
    } catch (err) {
      setErrors([errorText(err, d.name)]);
    }
  };

  const retry = async (d: AgentDocument) => {
    try {
      const res = await apiFetch(`${url}/${d.id}/retry`, { method: "POST" });
      if (!res.ok) throw await failure(res);
      await load();
    } catch (err) {
      setErrors([errorText(err, d.name)]);
    }
  };

  const remove = async () => {
    if (!confirmDelete) return;
    setDeleting(true);
    try {
      const res = await apiFetch(`${url}/${confirmDelete.id}`, { method: "DELETE" });
      if (!res.ok) throw await failure(res);
    } catch (err) {
      setErrors([errorText(err, confirmDelete.name)]);
    } finally {
      setDeleting(false);
      setConfirmDelete(null);
      await load();
    }
  };

  /** Second line of a row: size plus extraction state. */
  const meta = (d: AgentDocument): { text: string; warn: boolean } => {
    const size = formatSize(d.size_bytes);
    if (d.status === "processing") {
      const progress =
        d.pages_done && d.pages_total
          ? t(`${k}.progress`, { done: d.pages_done, total: d.pages_total })
          : t(`${k}.processing`);
      return { text: `${size} · ${progress}`, warn: false };
    }
    if (d.status === "failed") return { text: `${size} · ${t(`${k}.failed`)}`, warn: true };
    const units = t(d.name.toLowerCase().endsWith(".pdf") ? `${k}.pages` : `${k}.parts`, {
      count: d.page_count ?? 0,
    });
    return { text: `${size} · ${units}${d.message ? ` · ${d.message}` : ""}`, warn: Boolean(d.message) };
  };

  if (!persisted) {
    return <p className="py-10 text-center text-sm text-muted-foreground">{t(`${k}.save_first`)}</p>;
  }

  const docs = data?.documents ?? [];
  const limits = data?.limits;
  const accept = limits?.allowed_types.map((x) => `.${x}`).join(",");

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-start gap-3">
        <div className="min-w-0 flex-1">
          <p className="text-sm text-muted-foreground">{t(`${k}.intro`)}</p>
          {limits && data ? (
            <p className="mt-1 text-xs text-muted-foreground/80">
              {t(`${k}.limits`, {
                count: data.usage.documents,
                max: limits.max_documents,
                used: formatSize(data.usage.bytes),
                storage: limits.max_storage_mb,
                size: limits.max_document_mb,
                types: limits.allowed_types.join(", "),
              })}
            </p>
          ) : null}
        </div>
        {!readOnly ? (
          <button
            type="button"
            className={outlineBtn}
            disabled={uploading !== null}
            onClick={() => inputRef.current?.click()}
          >
            <Upload className="h-4 w-4" aria-hidden />
            {t(`${k}.upload`)}
          </button>
        ) : null}
        {!readOnly ? (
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
      </div>

      {/* Drop zone + list: the admin can drop files anywhere on the box. */}
      <div
        onDragOver={
          readOnly
            ? undefined
            : (e) => {
                if (!e.dataTransfer.types.includes("Files")) return;
                e.preventDefault();
                setDragging(true);
              }
        }
        onDragLeave={readOnly ? undefined : () => setDragging(false)}
        onDrop={
          readOnly
            ? undefined
            : (e) => {
                if (!e.dataTransfer.files.length) return;
                e.preventDefault();
                setDragging(false);
                void uploadFiles(Array.from(e.dataTransfer.files));
              }
        }
        className={cn(
          "rounded-xl border bg-card p-2 transition-colors",
          dragging ? "border-foreground/40 ring-2 ring-foreground/10" : "border-border",
        )}
      >
        {uploading ? (
          <div className="flex items-center gap-2 px-3 py-2 text-sm text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
            <span className="truncate">{t(`${k}.uploading`, { name: uploading })}</span>
          </div>
        ) : null}
        {data === null ? (
          <p className="px-3 py-8 text-center text-sm text-muted-foreground">{t(`${k}.loading`)}</p>
        ) : docs.length === 0 && !uploading ? (
          <p className="px-3 py-8 text-center text-sm text-muted-foreground">
            {readOnly ? t(`${k}.empty`) : t(`${k}.empty_drop`)}
          </p>
        ) : (
          <ul className="divide-y divide-border">
            {docs.map((d) => {
              const m = meta(d);
              const ic = docIcon(d.name);
              return (
                <li key={d.id} className="flex items-center gap-3 px-3 py-2.5">
                  <span className={cn("flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border", ic.box)}>
                    {d.status === "processing" ? (
                      <Loader2 className={cn("h-4 w-4 animate-spin", ic.fg)} aria-hidden />
                    ) : (
                      <ic.icon className={cn("h-4 w-4", ic.fg)} aria-hidden />
                    )}
                  </span>
                  <div className="min-w-0 flex-1">
                    <p className="truncate text-sm font-medium">{d.name}</p>
                    <p
                      className={cn("truncate text-xs", m.warn ? "text-amber-600 dark:text-amber-400" : "text-muted-foreground")}
                      title={m.text}
                    >
                      {m.text}
                    </p>
                  </div>
                  {!readOnly && d.status === "failed" ? (
                    <button
                      type="button"
                      className={ghostBtn}
                      onClick={() => void retry(d)}
                      title={t(`${k}.retry`)}
                      aria-label={t(`${k}.retry`)}
                    >
                      <RotateCcw className="h-4 w-4" aria-hidden />
                    </button>
                  ) : null}
                  <button
                    type="button"
                    className={ghostBtn}
                    onClick={() => void download(d)}
                    title={t(`${k}.download`)}
                    aria-label={t(`${k}.download`)}
                  >
                    <DownloadIcon className="h-4 w-4" aria-hidden />
                  </button>
                  {!readOnly ? (
                    <button
                      type="button"
                      className={cn(ghostBtn, "hover:text-destructive")}
                      onClick={() => setConfirmDelete(d)}
                      title={t(`${k}.delete`)}
                      aria-label={t(`${k}.delete`)}
                    >
                      <Trash2 className="h-4 w-4" aria-hidden />
                    </button>
                  ) : null}
                </li>
              );
            })}
          </ul>
        )}
      </div>

      {errors.length > 0 ? (
        <div className="space-y-1">
          {errors.map((e, i) => (
            <p key={i} className="text-sm text-destructive">
              {e}
            </p>
          ))}
        </div>
      ) : null}

      {confirmDelete ? (
        <Dialog title={t(`${k}.delete_title`)} closeLabel={t(`${k}.cancel`)} onClose={() => setConfirmDelete(null)}>
          <p className="text-sm text-muted-foreground">{t(`${k}.delete_body`, { name: confirmDelete.name })}</p>
          <div className="mt-4 flex justify-end gap-2">
            <button type="button" className={ghostBtn} onClick={() => setConfirmDelete(null)}>
              {t(`${k}.cancel`)}
            </button>
            <button type="button" className={dangerBtn} disabled={deleting} onClick={() => void remove()}>
              {deleting ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden /> : null}
              {t(`${k}.delete`)}
            </button>
          </div>
        </Dialog>
      ) : null}
    </div>
  );
}
