"use client";

/**
 * "Documenti" / "File" of a project (PLAN_datasets.md §15.2 / F4.2).
 *
 * Rendered in the project side panel (`variant="panel"`), in the card variant
 * and inside the chat's right dock (`variant="dock"`, through
 * `ProjectFilesSection`). The hidden project store is never named in the UI:
 * these are simply the project's files.
 *
 * - Every member lists, searches, downloads and previews the extracted pages.
 * - Owner, project admin and maintainer (`can_manage_files`) upload files and
 *   folders (drag & drop or picker), resolve name conflicts (replace / rename),
 *   retry, rename, move to another folder and delete.
 * - While a file is queued / parsing / indexing / deleting the list polls
 *   every 3 seconds.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  ArrowLeft,
  ArrowRight,
  ChevronDown,
  ChevronRight,
  Download,
  Eye,
  FileText,
  Folder,
  FolderOpen,
  FolderUp,
  Loader2,
  Pencil,
  RefreshCw,
  RotateCcw,
  Search,
  Settings2,
  Trash2,
  Upload,
} from "lucide-react";

import { ModalShell } from "@/components/my-profiles/ModalShell";
import { ProjectModelsDialog } from "./ProjectModelsDialog";
import { getFileIconConfig } from "@/components/dock/ArtifactsPanel";
import {
  deleteProjectFile,
  downloadProjectFile,
  getProjectFilePage,
  listProjectFilePages,
  listProjectFiles,
  notifyProjectsChanged,
  patchProjectFile,
  retryProjectFile,
  uploadProjectFile,
  type Project,
  type ProjectFile,
  type ProjectFilesList,
} from "@/lib/api/projects";
import { isActiveDocumentStatus, type DatasetDocumentPage } from "@/lib/api/datasets";
import { useStoredToken, useStoredUserId } from "@/lib/auth/use-stored-auth";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";
import { fetchDocumentPages } from "@/lib/datasetPagination";
import {
  docMeta,
  errorText,
  formatSize,
  hasActiveDocuments,
  POLL_MS,
} from "./document-utils";
import { iconBtn, primaryBtn, secondaryBtn, SectionHeading, sectionCls } from "./project-ui";

export { POLL_MS, docMeta, errorText } from "./document-utils";

type ExistingProject = Pick<Project, "slug" | "name"> &
  Partial<Pick<Project, "can_manage_files" | "can_manage" | "role">>;

type FolderEntry = { path: string; name: string; depth: number; count: number };
type ConflictChoice = "replace" | "rename" | "cancel";
type ConflictState = {
  fileName: string;
  folderPath: string;
  resolve: (choice: ConflictChoice) => void;
};

type UploadItem = { file: File; relativePath: string };

function joinFolder(base: string, sub: string): string {
  const b = (base || "").replace(/^\/+|\/+$/g, "");
  const s = (sub || "").replace(/^\/+|\/+$/g, "");
  if (!b) return s;
  if (!s) return b;
  return `${b}/${s}`;
}

function folderKey(folder: string, name: string): string {
  return `${(folder || "").toLowerCase()}/${name.toLowerCase()}`;
}

type FsDirectoryReader = {
  readEntries: (
    onBatch: (batch: FsEntry[]) => void,
    onError: (err: unknown) => void,
  ) => void;
};
type FsEntry = {
  isFile: boolean;
  isDirectory: boolean;
  name: string;
  file: (onFile: (f: File) => void, onError: (err: unknown) => void) => void;
  createReader: () => FsDirectoryReader;
};

/** Read every entry of a FileSystemDirectoryReader (it returns batches). */
function readAllEntries(reader: FsDirectoryReader): Promise<FsEntry[]> {
  return new Promise((resolve, reject) => {
    const all: FsEntry[] = [];
    const next = () =>
      reader.readEntries(
        (batch) => {
          if (!batch.length) resolve(all);
          else {
            all.push(...batch);
            next();
          }
        },
        (err) => reject(err),
      );
    next();
  });
}

async function collectEntry(entry: FsEntry, prefix: string, out: UploadItem[]): Promise<void> {
  if (entry.isFile) {
    const file = await new Promise<File>((resolve, reject) =>
      entry.file((f) => resolve(f), (err) => reject(err)),
    );
    out.push({ file, relativePath: `${prefix}${file.name}` });
    return;
  }
  if (entry.isDirectory) {
    const children = await readAllEntries(entry.createReader());
    for (const child of children) {
      await collectEntry(child, `${prefix}${entry.name}/`, out);
    }
  }
}

/** Drag & drop with folders: walk entries when available, fall back to files. */
async function collectDropped(dt: DataTransfer): Promise<UploadItem[]> {
  const out: UploadItem[] = [];
  const items = dt.items ? Array.from(dt.items) : [];
  const entries = items
    .map((it) => {
      const legacy = it as DataTransferItem & {
        webkitGetAsEntry?: () => FsEntry | null;
      };
      const raw =
        typeof legacy.webkitGetAsEntry === "function"
          ? legacy.webkitGetAsEntry()
          : null;
      return raw ? (raw as unknown as FsEntry) : null;
    })
    .filter((e): e is FsEntry => Boolean(e));
  if (entries.length > 0) {
    for (const entry of entries) {
      try {
        await collectEntry(entry, "", out);
      } catch {
        /* skip unreadable entry */
      }
    }
    if (out.length > 0) return out;
  }
  for (const file of Array.from(dt.files ?? [])) {
    const rel = (file as File & { webkitRelativePath?: string }).webkitRelativePath || "";
    out.push({ file, relativePath: rel || file.name });
  }
  return out;
}

function folderOf(relativePath: string, selectedFolder: string): string {
  const rel = relativePath.replace(/\\/g, "/").replace(/^\/+/, "");
  const idx = rel.lastIndexOf("/");
  const dir = idx >= 0 ? rel.slice(0, idx) : "";
  return joinFolder(selectedFolder, dir);
}

/** Folder tree derived from all files in the project. */
function buildFolders(files: ProjectFile[]): { folders: FolderEntry[]; counts: Map<string, number> } {
  const counts = new Map<string, number>();
  const paths = new Set<string>();
  for (const file of files) {
    const fp = (file.folder_path || "").replace(/^\/+|\/+$/g, "");
    const parts = fp ? fp.split("/").filter(Boolean) : [];
    for (let i = 1; i <= parts.length; i += 1) {
      const p = parts.slice(0, i).join("/");
      paths.add(p);
      counts.set(p, (counts.get(p) ?? 0) + 1);
    }
  }
  const folders: FolderEntry[] = Array.from(paths)
    .sort((a, b) => a.localeCompare(b))
    .map((path) => {
      const parts = path.split("/");
      return { path, name: parts[parts.length - 1], depth: parts.length - 1, count: counts.get(path) ?? 0 };
    });
  return { folders, counts };
}

/** Folder tree: root + indented collapsible folders. */
function FolderTree({
  projectName,
  files,
  selected,
  onSelect,
  compact = false,
}: {
  projectName: string;
  files: ProjectFile[];
  selected: string;
  onSelect: (folder: string) => void;
  compact?: boolean;
}) {
  const t = useT();
  const { folders } = useMemo(() => buildFolders(files), [files]);
  const [collapsed, setCollapsed] = useState<Set<string>>(() => new Set());
  const isHidden = (path: string) => {
    const parts = path.split("/");
    for (let i = 1; i < parts.length; i += 1) {
      if (collapsed.has(parts.slice(0, i).join("/"))) return true;
    }
    return false;
  };
  const toggle = (path: string) =>
    setCollapsed((prev) => {
      const next = new Set(prev);
      if (next.has(path)) next.delete(path);
      else next.add(path);
      return next;
    });

  const rowCls = (active: boolean) =>
    cn(
      "flex w-full items-center gap-1.5 rounded-lg px-2 py-1 text-left text-xs transition",
      active
        ? "bg-primary/10 font-semibold text-primary"
        : "text-muted-foreground hover:bg-muted/60 hover:text-foreground",
    );

  return (
    <div className={cn("space-y-0.5", compact ? "mt-1" : "")}>
      <button type="button" className={rowCls(selected === "")} onClick={() => onSelect("")}>
        <FolderOpen className="h-3.5 w-3.5 shrink-0" aria-hidden />
        <span className="min-w-0 flex-1 truncate">
          {compact ? projectName : t("projects_ws.docs_folder_root")}
        </span>
        <span className="shrink-0 text-[10px] tabular-nums opacity-70">{files.length}</span>
      </button>
      {folders.map((f) => {
        if (isHidden(f.path)) return null;
        const hasChildren = folders.some((x) => x.path.startsWith(`${f.path}/`));
        const isCollapsed = collapsed.has(f.path);
        return (
          <div key={f.path} className="flex items-center">
            <button
              type="button"
              onClick={() => toggle(f.path)}
              className={cn(
                "flex h-6 w-5 shrink-0 items-center justify-center rounded text-muted-foreground hover:text-foreground",
                !hasChildren && "invisible",
              )}
              aria-label={f.name}
              aria-expanded={!isCollapsed}
              tabIndex={hasChildren ? 0 : -1}
            >
              {isCollapsed ? <ChevronRight className="h-3 w-3" /> : <ChevronDown className="h-3 w-3" />}
            </button>
            <button
              type="button"
              className={cn(rowCls(selected === f.path), "min-w-0 flex-1")}
              style={{ paddingLeft: `${8 + f.depth * 10}px` }}
              onClick={() => onSelect(f.path)}
              title={f.path}
            >
              <Folder className="h-3.5 w-3.5 shrink-0" aria-hidden />
              <span className="min-w-0 flex-1 truncate">{f.name}</span>
              <span className="shrink-0 text-[10px] tabular-nums opacity-70">{f.count}</span>
            </button>
          </div>
        );
      })}
    </div>
  );
}

/** Extracted pages preview modal (pages list + page text, prev/next). */
function DocumentPreviewDialog({
  project,
  doc,
  token,
  userId,
  onClose,
  onDownload,
}: {
  project: ExistingProject;
  doc: ProjectFile;
  token: string | null | undefined;
  userId: string;
  onClose: () => void;
  onDownload: (file: ProjectFile) => void;
}) {
  const t = useT();
  const [pages, setPages] = useState<DatasetDocumentPage[] | null>(null);
  const [index, setIndex] = useState(0);
  const [pageText, setPageText] = useState<string>("");
  const [pageStatus, setPageStatus] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- load pages metadata on mount / file change
    setLoading(true);
    setError(null);
    listProjectFilePages(userId, project.slug, doc.id, token)
      .then((res) => {
        if (!alive) return;
        const list = [...(res.pages ?? [])].sort((a, b) => a.page_no - b.page_no);
        setPages(list);
        setIndex(list.length > 0 ? 0 : -1);
        if (list.length === 0) setLoading(false);
      })
      .catch((err) => {
        if (!alive) return;
        setPages([]);
        setLoading(false);
        setError(errorText(t, err));
      });
    return () => {
      alive = false;
    };
  }, [doc.id, project.slug, token, userId, t]);

  const current = pages && index >= 0 ? pages[index] : null;

  useEffect(() => {
    if (!current) return;
    let alive = true;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- load the selected page text
    setLoading(true);
    setError(null);
    setPageText("");
    setPageStatus(current.status ?? null);
    getProjectFilePage(userId, project.slug, doc.id, current.page_no, token)
      .then((res) => {
        if (!alive) return;
        setPageText(res.text || "");
        setPageStatus(res.page?.status ?? current.status ?? null);
      })
      .catch((err) => {
        if (!alive) return;
        setError(errorText(t, err));
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [current, doc.id, project.slug, token, userId, t]);

  const pageLabel = current
    ? t("projects_ws.docs_page_of", { page: current.page_no, total: pages?.length ?? 0 })
    : "";

  return (
    <ModalShell
      wide
      icon={<FileText className="h-5 w-5" aria-hidden />}
      title={doc.original_name}
      subtitle={pageLabel ? `${pageLabel}${doc.folder_path ? ` · ${doc.folder_path}` : ""}` : doc.folder_path || undefined}
      closeLabel={t("btn.cancel")}
      onClose={onClose}
      footer={
        <>
          <button
            type="button"
            className={secondaryBtn}
            disabled={!pages || index <= 0}
            onClick={() => setIndex((i) => Math.max(0, i - 1))}
            title={t("projects_ws.docs_prev_page")}
          >
            <ArrowLeft className="h-3.5 w-3.5" aria-hidden />
            {t("projects_ws.docs_prev_page")}
          </button>
          <button
            type="button"
            className={secondaryBtn}
            disabled={!pages || index < 0 || index >= pages.length - 1}
            onClick={() => setIndex((i) => Math.min((pages?.length ?? 1) - 1, i + 1))}
            title={t("projects_ws.docs_next_page")}
          >
            {t("projects_ws.docs_next_page")}
            <ArrowRight className="h-3.5 w-3.5" aria-hidden />
          </button>
          <button
            type="button"
            className={primaryBtn}
            onClick={() => onDownload(doc)}
          >
            <Download className="h-3.5 w-3.5" aria-hidden />
            {t("projects_ws.docs_download")}
          </button>
        </>
      }
    >
      <div className="space-y-3">
        {error ? (
          <p className="rounded-xl border border-destructive/30 bg-destructive/5 px-3 py-2 text-xs text-destructive">
            {error}
          </p>
        ) : null}
        {loading ? (
          <div className="flex items-center gap-2 py-8 text-xs text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
            {t("projects_ws.docs_preview_loading")}
          </div>
        ) : pages && pages.length === 0 ? (
          <p className="py-6 text-center text-xs text-muted-foreground">
            {t("projects_ws.docs_no_pages")}
          </p>
        ) : (
          <>
            {current ? (
              <div className="flex flex-wrap items-center gap-2 text-[11px] text-muted-foreground">
                <span className="font-semibold text-foreground">
                  {t("projects_ws.docs_page_n", { page: current.page_no })}
                </span>
                {current.section ? <span>· {current.section}</span> : null}
                {current.kind ? <span>· {current.kind}</span> : null}
                {current.status && current.status !== "ok" ? (
                  <span className="rounded-full bg-amber-500/15 px-2 py-0.5 font-medium text-amber-800 dark:text-amber-300">
                    {current.status}
                  </span>
                ) : null}
              </div>
            ) : null}
            {pageStatus && pageStatus !== "ok" && !pageText ? (
              <p className="rounded-xl border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-900 dark:text-amber-100">
                {t("projects_ws.docs_page_failed")}
              </p>
            ) : pageText.trim() ? (
              <pre className="max-h-[55vh] overflow-auto whitespace-pre-wrap break-words rounded-xl border border-border/60 bg-background/70 p-4 font-sans text-sm leading-relaxed text-foreground">
                {pageText}
              </pre>
            ) : (
              <p className="py-6 text-center text-xs text-muted-foreground">
                {t("projects_ws.docs_page_empty")}
              </p>
            )}
          </>
        )}
      </div>
    </ModalShell>
  );
}

export function DocumentsSection({
  project,
  variant = "card",
}: {
  project: ExistingProject;
  /** `panel`: project side-panel tab; `dock`: chat right panel; `card`: project page card. */
  variant?: "card" | "panel" | "dock";
}) {
  const panel = variant === "panel";
  const dock = variant === "dock";
  const t = useT();
  const userId = useStoredUserId();
  const token = useStoredToken();

  const [data, setData] = useState<ProjectFilesList | null>(null);
  const [errors, setErrors] = useState<string[]>([]);
  const [uploading, setUploading] = useState<string | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState<ProjectFile | null>(null);
  const [busy, setBusy] = useState(false);
  const [selectedFolder, setSelectedFolder] = useState("");
  const [query, setQuery] = useState("");
  const [previewDoc, setPreviewDoc] = useState<ProjectFile | null>(null);
  const [renameDoc, setRenameDoc] = useState<ProjectFile | null>(null);
  const [renameValue, setRenameValue] = useState("");
  const [moveDoc, setMoveDoc] = useState<ProjectFile | null>(null);
  const [moveValue, setMoveValue] = useState("");
  const [conflict, setConflict] = useState<ConflictState | null>(null);
  const [modelsOpen, setModelsOpen] = useState(false);
  const [dockExpanded, setDockExpanded] = useState(true);
  const conflictRef = useRef<ConflictState | null>(null);
  const docsRef = useRef<ProjectFile[]>([]);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const folderInputRef = useRef<HTMLInputElement | null>(null);

  const canManage = Boolean(
    data?.can_manage_files ?? project.can_manage_files ?? project.can_manage ?? false,
  );

  const load = useCallback(async () => {
    if (!userId) return;
    let meta: ProjectFilesList | null = null;
    try {
      // Keep the pages already loaded by "Carica altri" when polling refreshes.
      const { items, total: newTotal } = await fetchDocumentPages(
        async (offset, limit) => {
          const res = await listProjectFiles(
            userId,
            project.slug,
            { limit, offset },
            token,
          );
          meta = res;
          return { items: res.files ?? res.documents ?? [], total: res.total };
        },
        {
          pageSize: 500,
          maxPageSize: 500,
          minItems: Math.max(500, docsRef.current.length),
        },
      );
      const base: ProjectFilesList =
        meta ?? {
          files: [],
          documents: [],
          total: 0,
          usage: { documents: 0, bytes: 0 },
          limits: {},
          can_manage_files: Boolean(project.can_manage_files ?? project.can_manage),
        };
      docsRef.current = items;
      setData({ ...base, files: items, documents: items, total: newTotal });
    } catch (err) {
      setErrors(prev => (prev.length ? prev : [errorText(t, err)]));
      setData((d) =>
        d ?? {
          files: [],
          documents: [],
          total: 0,
          usage: { documents: 0, bytes: 0 },
          limits: {},
          can_manage_files: Boolean(project.can_manage_files ?? project.can_manage),
        },
      );
    }
  }, [userId, token, project.slug, project.can_manage, project.can_manage_files, t]);

  useEffect(() => {
    void load();
  }, [load]);

  const docs = useMemo(() => data?.files ?? data?.documents ?? [], [data]);
  const loadMore = useCallback(async () => {
    if (!userId || !data || docs.length >= data.total) return;
    setLoadingMore(true);
    try {
      const res = await listProjectFiles(
        userId,
        project.slug,
        { limit: 500, offset: docs.length },
        token,
      );
      setData((prev) => {
        if (!prev) return res;
        const prevFiles = prev.files ?? prev.documents ?? [];
        const nextFiles = [...prevFiles, ...res.files];
        const seen = new Set(prevFiles.map((f) => f.id));
        const merged = [
          ...prevFiles,
          ...res.files.filter((f) => !seen.has(f.id)),
        ];
        void nextFiles;
        docsRef.current = merged;
        return {
          ...prev,
          files: merged,
          documents: merged,
          total: res.total,
          usage: res.usage,
          limits: res.limits,
        };
      });
      setErrors([]);
    } catch (err) {
      setErrors((prev) => (prev.length ? prev : [errorText(t, err)]));
    } finally {
      setLoadingMore(false);
    }
  }, [userId, data, docs.length, project.slug, token, t]);
  const processing = hasActiveDocuments(docs);
  useEffect(() => {
    if (!processing) return;
    const id = window.setInterval(() => void load(), POLL_MS);
    return () => window.clearInterval(id);
  }, [processing, load]);

  const { folders: folderList } = useMemo(() => buildFolders(docs), [docs]);

  const visibleDocs = useMemo(() => {
    const q = query.trim().toLowerCase();
    return docs.filter((d) => {
      const fp = d.folder_path || "";
      if (selectedFolder && fp !== selectedFolder && !fp.startsWith(`${selectedFolder}/`)) return false;
      if (!q) return true;
      return (
        d.original_name.toLowerCase().includes(q) ||
        fp.toLowerCase().includes(q)
      );
    });
  }, [docs, selectedFolder, query]);

  const askConflict = useCallback(
    (fileName: string, folderPath: string) =>
      new Promise<ConflictChoice>((resolve) => {
        const state: ConflictState = { fileName, folderPath, resolve };
        conflictRef.current = state;
        setConflict(state);
      }),
    [],
  );

  const settleConflict = (choice: ConflictChoice) => {
    const current = conflictRef.current;
    conflictRef.current = null;
    setConflict(null);
    current?.resolve(choice);
  };

  /** Upload a batch sequentially; conflicts ask replace / rename. */
  const uploadItems = async (items: UploadItem[]) => {
    if (!canManage || items.length === 0) return;
    if (dock) setDockExpanded(true);
    const existing = new Set(
      docs.map((d) => folderKey(d.folder_path || "", d.original_name)),
    );
    const failed: string[] = [];
    for (const item of items) {
      const folder = folderOf(item.relativePath, selectedFolder);
      const name = item.file.name;
      let onConflict: "rename" | "replace" = "rename";
      if (existing.has(folderKey(folder, name))) {
        const choice = await askConflict(name, folder);
        if (choice === "cancel") continue;
        onConflict = choice;
      }
      setUploading(name);
      try {
        const created = await uploadProjectFile(
          userId,
          project.slug,
          item.file,
          { folderPath: folder, onConflict },
          token,
        );
        existing.add(folderKey(created.folder_path || folder, created.original_name || name));
      } catch (err) {
        failed.push(errorText(t, err, name));
      }
    }
    setUploading(null);
    setErrors(failed);
    await load();
    notifyProjectsChanged();
  };

  /** Files picked by the hidden input (no relative paths → selected folder). */
  const uploadPicked = async (files: File[]) => {
    await uploadItems(files.map((file) => ({ file, relativePath: file.name })));
  };

  /** Folder picked by the hidden directory input (preserves webkitRelativePath). */
  const uploadPickedFolder = async (files: File[]) => {
    await uploadItems(
      files.map((file) => ({
        file,
        relativePath:
          (file as File & { webkitRelativePath?: string }).webkitRelativePath ||
          file.name,
      })),
    );
  };

  const download = async (d: ProjectFile) => {
    try {
      const blob = await downloadProjectFile(userId, project.slug, d.id, token);
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = d.original_name;
      a.click();
      // Let the browser start the download before freeing the object URL.
      window.setTimeout(() => URL.revokeObjectURL(url), 10_000);
    } catch (err) {
      setErrors([errorText(t, err, d.original_name)]);
    }
  };

  const retry = async (d: ProjectFile) => {
    try {
      await retryProjectFile(userId, project.slug, d.id, token);
      await load();
      notifyProjectsChanged();
    } catch (err) {
      setErrors([errorText(t, err, d.original_name)]);
    }
  };

  const remove = async () => {
    if (!confirmDelete) return;
    setBusy(true);
    try {
      await deleteProjectFile(userId, project.slug, confirmDelete.id, token);
      setConfirmDelete(null);
      await load();
      notifyProjectsChanged();
    } catch (err) {
      setErrors([errorText(t, err, confirmDelete.original_name)]);
      setConfirmDelete(null);
    } finally {
      setBusy(false);
    }
  };

  const submitRename = async () => {
    if (!renameDoc) return;
    const name = renameValue.trim();
    if (!name) return;
    setBusy(true);
    try {
      await patchProjectFile(userId, project.slug, renameDoc.id, { original_name: name }, token);
      setRenameDoc(null);
      await load();
      notifyProjectsChanged();
    } catch (err) {
      setErrors([errorText(t, err, name)]);
      setRenameDoc(null);
    } finally {
      setBusy(false);
    }
  };

  const submitMove = async () => {
    if (!moveDoc) return;
    setBusy(true);
    try {
      await patchProjectFile(
        userId,
        project.slug,
        moveDoc.id,
        { folder_path: moveValue.trim() },
        token,
      );
      setMoveDoc(null);
      await load();
      notifyProjectsChanged();
    } catch (err) {
      setErrors([errorText(t, err, moveDoc.original_name)]);
      setMoveDoc(null);
    } finally {
      setBusy(false);
    }
  };

  const limits = data?.limits;
  const accept = limits?.allowed_types?.length
    ? limits.allowed_types.map((x) => `.${x}`).join(",")
    : undefined;
  const hintText = limits
    ? t("projects_ws.docs_drop_hint", {
        types: limits.allowed_types?.length ? limits.allowed_types.join(", ") : "PDF, Office, TXT, HTML, ZIP…",
        mb: limits.max_file_mb ?? 0,
      })
    : null;

  const dropHandlers = canManage
    ? {
        onDragOver: (e: React.DragEvent) => {
          if (dock && !e.dataTransfer.types.includes("Files")) return;
          e.preventDefault();
          setDragging(true);
        },
        onDragLeave: () => setDragging(false),
        onDrop: (e: React.DragEvent) => {
          e.preventDefault();
          setDragging(false);
          if (!e.dataTransfer.files.length && !e.dataTransfer.items.length) return;
          void collectDropped(e.dataTransfer).then((items) => uploadItems(items));
        },
      }
    : {};

  const fileList = (
    <>
      <div className="flex flex-wrap items-center gap-2 px-2 pb-1 pt-2">
        <label className="flex min-w-0 flex-1 items-center gap-1.5 rounded-lg border border-border/60 bg-background/60 px-2 py-1">
          <Search className="h-3.5 w-3.5 shrink-0 text-muted-foreground" aria-hidden />
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder={t("projects_ws.docs_search_placeholder")}
            aria-label={t("projects_ws.docs_search_placeholder")}
            className="min-w-0 flex-1 bg-transparent text-xs outline-none placeholder:text-muted-foreground/80"
          />
        </label>
      </div>

      {folderList.length > 0 ? (
        <div
          className={cn(
            "mx-1 mb-1 overflow-y-auto rounded-xl border border-border/50 bg-muted/20 p-1.5",
            dock ? "max-h-32" : "max-h-40",
          )}
        >
          <FolderTree
            projectName={project.name}
            files={docs}
            selected={selectedFolder}
            onSelect={setSelectedFolder}
          />
        </div>
      ) : null}

      {data === null ? (
        <p className="px-5 pb-5 text-xs text-muted-foreground">{t("projects_ws.loading")}</p>
      ) : visibleDocs.length === 0 ? (
        <p className="px-5 pb-5 text-xs text-muted-foreground">
          {query.trim() || selectedFolder
            ? t("projects_ws.docs_folder_empty")
            : canManage
              ? t("projects_ws.docs_empty_owner")
              : t("projects_ws.docs_empty")}
        </p>
      ) : (
        <ul className="px-2 pb-2">
          {visibleDocs.map((d) => {
            const meta = docMeta(t, d);
            const active = isActiveDocumentStatus(d.status);
            const icon = getFileIconConfig({ title: d.original_name, typeLabel: d.mime || "file" });
            const canPreview = (d.page_count ?? 0) > 0 || d.status === "partial" || d.status === "ready";
            return (
              <li
                key={d.id}
                className="group flex items-center gap-3 rounded-xl px-3 py-2 hover:bg-muted/40 dark:hover:bg-zinc-800/30"
              >
                <span
                  className={cn(
                    "flex h-8 w-8 shrink-0 items-center justify-center rounded-lg",
                    d.status === "failed"
                      ? "bg-muted text-muted-foreground dark:bg-zinc-800"
                      : icon.bgClass,
                  )}
                >
                  {active ? (
                    <Loader2 className={cn("h-4 w-4 animate-spin", icon.iconClass)} aria-hidden />
                  ) : d.status === "failed" ? (
                    <AlertTriangle className="h-4 w-4 text-amber-600 dark:text-amber-400" aria-hidden />
                  ) : (
                    <icon.icon className={cn("h-4 w-4", icon.iconClass)} aria-hidden />
                  )}
                </span>
                <div className="min-w-0 flex-1">
                  <p
                    className="truncate text-sm font-medium text-foreground"
                    title={d.folder_path ? `${d.folder_path}/${d.original_name}` : d.original_name}
                  >
                    {d.original_name}
                  </p>
                  <p
                    className={cn(
                      "truncate text-[11px]",
                      meta.warn
                        ? "text-amber-700 dark:text-amber-400"
                        : "text-muted-foreground",
                    )}
                    title={d.error_message || d.message || d.warning || undefined}
                  >
                    {dock && d.folder_path ? `${d.folder_path} · ` : ""}
                    {meta.text}
                  </p>
                </div>
                <div className="flex shrink-0 items-center opacity-100 sm:opacity-0 sm:group-hover:opacity-100 sm:group-focus-within:opacity-100">
                  {canPreview && !active ? (
                    <button
                      type="button"
                      className={cn(iconBtn, "h-8 w-8")}
                      title={t("projects_ws.docs_preview")}
                      aria-label={`${t("projects_ws.docs_preview")}: ${d.original_name}`}
                      onClick={() => setPreviewDoc(d)}
                    >
                      <Eye className="h-4 w-4" aria-hidden />
                    </button>
                  ) : null}
                  <button
                    type="button"
                    className={cn(iconBtn, "h-8 w-8")}
                    title={t("projects_ws.docs_download")}
                    aria-label={`${t("projects_ws.docs_download")}: ${d.original_name}`}
                    onClick={() => void download(d)}
                  >
                    <Download className="h-4 w-4" aria-hidden />
                  </button>
                  {canManage && !active && d.status !== "deleting" ? (
                    <>
                      {(d.status === "failed" ||
                        d.status === "stored_only" ||
                        d.status === "partial") ? (
                        <button
                          type="button"
                          className={cn(iconBtn, "h-8 w-8")}
                          title={t("projects_ws.docs_retry")}
                          aria-label={`${t("projects_ws.docs_retry")}: ${d.original_name}`}
                          onClick={() => void retry(d)}
                        >
                          <RotateCcw className="h-4 w-4" aria-hidden />
                        </button>
                      ) : null}
                      <button
                        type="button"
                        className={cn(iconBtn, "h-8 w-8")}
                        title={t("projects_ws.docs_rename")}
                        aria-label={`${t("projects_ws.docs_rename")}: ${d.original_name}`}
                        onClick={() => {
                          setRenameDoc(d);
                          setRenameValue(d.original_name);
                        }}
                      >
                        <Pencil className="h-4 w-4" aria-hidden />
                      </button>
                      <button
                        type="button"
                        className={cn(iconBtn, "h-8 w-8")}
                        title={t("projects_ws.docs_move")}
                        aria-label={`${t("projects_ws.docs_move")}: ${d.original_name}`}
                        onClick={() => {
                          setMoveDoc(d);
                          setMoveValue(d.folder_path || "");
                        }}
                      >
                        <Folder className="h-4 w-4" aria-hidden />
                      </button>
                      <button
                        type="button"
                        className={cn(iconBtn, "h-8 w-8 hover:text-destructive")}
                        title={t("projects_ws.docs_delete")}
                        aria-label={`${t("projects_ws.docs_delete")}: ${d.original_name}`}
                        onClick={() => setConfirmDelete(d)}
                      >
                        <Trash2 className="h-4 w-4" aria-hidden />
                      </button>
                    </>
                  ) : null}
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </>
  );

  const modalDialogs = (
    <>
      {modelsOpen ? (
        <ProjectModelsDialog
          slug={project.slug}
          onClose={() => setModelsOpen(false)}
          onSaved={async () => {
            await load();
            notifyProjectsChanged();
          }}
        />
      ) : null}

      {previewDoc ? (
        <DocumentPreviewDialog
          project={project}
          doc={previewDoc}
          token={token}
          userId={userId}
          onClose={() => setPreviewDoc(null)}
          onDownload={(f) => void download(f)}
        />
      ) : null}

      {confirmDelete ? (
        <ModalShell
          danger
          icon={<Trash2 className="h-5 w-5" aria-hidden />}
          title={t("projects_ws.docs_delete_title")}
          subtitle={confirmDelete.original_name}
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

      {renameDoc ? (
        <ModalShell
          icon={<Pencil className="h-5 w-5" aria-hidden />}
          title={t("projects_ws.docs_rename_title")}
          subtitle={renameDoc.folder_path || undefined}
          closeLabel={t("btn.cancel")}
          onClose={() => setRenameDoc(null)}
          footer={
            <>
              <button type="button" className={secondaryBtn} onClick={() => setRenameDoc(null)}>
                {t("btn.cancel")}
              </button>
              <button
                type="button"
                disabled={busy || !renameValue.trim()}
                className={primaryBtn}
                onClick={() => void submitRename()}
              >
                {busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden /> : null}
                {t("btn.save")}
              </button>
            </>
          }
        >
          <label className="block space-y-1.5">
            <span className="text-sm font-medium">{t("projects_ws.docs_name_label")}</span>
            <input
              autoFocus
              value={renameValue}
              onChange={(e) => setRenameValue(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && renameValue.trim()) void submitRename();
              }}
              className="w-full rounded-xl border border-border/80 bg-background/90 px-3 py-2 text-sm outline-none focus:border-zinc-400 focus:ring-2 focus:ring-zinc-400/20 dark:border-white/15 dark:bg-black/40"
            />
          </label>
        </ModalShell>
      ) : null}

      {moveDoc ? (
        <ModalShell
          icon={<Folder className="h-5 w-5" aria-hidden />}
          title={t("projects_ws.docs_move_title")}
          subtitle={moveDoc.original_name}
          closeLabel={t("btn.cancel")}
          onClose={() => setMoveDoc(null)}
          footer={
            <>
              <button type="button" className={secondaryBtn} onClick={() => setMoveDoc(null)}>
                {t("btn.cancel")}
              </button>
              <button
                type="button"
                disabled={busy}
                className={primaryBtn}
                onClick={() => void submitMove()}
              >
                {busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden /> : null}
                {t("projects_ws.docs_move_submit")}
              </button>
            </>
          }
        >
          <div className="space-y-3">
            <label className="block space-y-1.5">
              <span className="text-sm font-medium">{t("projects_ws.docs_move_folder_label")}</span>
              <input
                autoFocus
                list="project-file-folders"
                value={moveValue}
                onChange={(e) => setMoveValue(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") void submitMove();
                }}
                placeholder={t("projects_ws.docs_move_folder_placeholder")}
                className="w-full rounded-xl border border-border/80 bg-background/90 px-3 py-2 text-sm outline-none focus:border-zinc-400 focus:ring-2 focus:ring-zinc-400/20 dark:border-white/15 dark:bg-black/40"
              />
              <datalist id="project-file-folders">
                <option value="" />
                {folderList.map((f) => (
                  <option key={f.path} value={f.path} />
                ))}
              </datalist>
            </label>
            <p className="text-xs text-muted-foreground">{t("projects_ws.docs_move_folder_hint")}</p>
          </div>
        </ModalShell>
      ) : null}

      {conflict ? (
        <ModalShell
          icon={<AlertTriangle className="h-5 w-5" aria-hidden />}
          title={t("projects_ws.docs_conflict_title")}
          subtitle={conflict.folderPath ? `${conflict.folderPath}/${conflict.fileName}` : conflict.fileName}
          closeLabel={t("btn.cancel")}
          onClose={() => settleConflict("cancel")}
          footer={
            <>
              <button type="button" className={secondaryBtn} onClick={() => settleConflict("cancel")}>
                {t("btn.cancel")}
              </button>
              <button type="button" className={secondaryBtn} onClick={() => settleConflict("rename")}>
                {t("projects_ws.docs_conflict_rename")}
              </button>
              <button
                type="button"
                className={primaryBtn}
                onClick={() => settleConflict("replace")}
              >
                {t("projects_ws.docs_conflict_replace")}
              </button>
            </>
          }
        >
          <div className="space-y-3 text-sm text-muted-foreground">
            <p>{t("projects_ws.docs_conflict_body", { name: conflict.fileName })}</p>
            <div className="grid gap-2 text-xs">
              <div className="rounded-xl border border-border/60 bg-muted/20 px-3 py-2">
                <span className="font-semibold text-foreground">
                  {t("projects_ws.docs_conflict_replace")}
                </span>
                {" · "}
                {t("projects_ws.docs_conflict_replace_hint")}
              </div>
              <div className="rounded-xl border border-border/60 bg-muted/20 px-3 py-2">
                <span className="font-semibold text-foreground">
                  {t("projects_ws.docs_conflict_rename")}
                </span>
                {" · "}
                {t("projects_ws.docs_conflict_rename_hint")}
              </div>
            </div>
          </div>
        </ModalShell>
      ) : null}
    </>
  );

  if (dock) {
    return (
      <div className="space-y-2">
        <div className="mb-3 flex items-center justify-between border-b border-border/15 px-1 py-1 pb-2">
          <h3 className="flex min-w-0 select-none items-center gap-1.5 text-[0.786em] font-bold uppercase tracking-wider text-muted-foreground/60">
            <FolderOpen size={12} className="shrink-0" aria-hidden />
            <span className="truncate">{t("artifacts.project_files")}</span>
          </h3>
          <div className="flex shrink-0 items-center gap-1">
            {canManage ? (
              <>
                <button
                  type="button"
                  onClick={() => setModelsOpen(true)}
                  className="flex select-none items-center gap-1 rounded px-1.5 py-0.5 text-[0.714em] text-muted-foreground/60 transition-all hover:bg-muted/50 hover:text-foreground"
                  title={t("projects_ws.docs_models")}
                  aria-label={t("projects_ws.docs_models")}
                >
                  <Settings2 size={10} aria-hidden />
                </button>
                <button
                  type="button"
                  onClick={() => inputRef.current?.click()}
                  disabled={uploading !== null}
                  className="flex select-none items-center gap-1 rounded px-1.5 py-0.5 text-[0.714em] text-muted-foreground/60 transition-all hover:bg-muted/50 hover:text-foreground disabled:cursor-wait"
                  title={t("artifacts.project_files_upload")}
                >
                  {uploading ? <Loader2 size={10} className="animate-spin" aria-hidden /> : <Upload size={10} aria-hidden />}
                  {t("artifacts.project_files_upload")}
                </button>
                <button
                  type="button"
                  onClick={() => folderInputRef.current?.click()}
                  disabled={uploading !== null}
                  className="flex select-none items-center gap-1 rounded px-1.5 py-0.5 text-[0.714em] text-muted-foreground/60 transition-all hover:bg-muted/50 hover:text-foreground disabled:cursor-wait"
                  title={t("projects_ws.docs_upload_folder")}
                >
                  <FolderUp size={10} aria-hidden />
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
                    void uploadPicked(files);
                  }}
                />
                <input
                  ref={folderInputRef}
                  type="file"
                  multiple
                  accept={accept}
                  className="hidden"
                  {...({ webkitdirectory: "" } as Record<string, string>)}
                  onChange={(e) => {
                    const files = Array.from(e.target.files ?? []);
                    e.target.value = "";
                    void uploadPickedFolder(files);
                  }}
                />
              </>
            ) : null}
            <button
              type="button"
              onClick={() => void load()}
              className="flex select-none items-center gap-1 rounded px-1.5 py-0.5 text-[0.714em] text-muted-foreground/60 transition-all hover:bg-muted/50 hover:text-foreground"
              title={t("artifacts.refresh")}
            >
              <RefreshCw size={10} aria-hidden />
              {t("artifacts.refresh")}
            </button>
          </div>
        </div>

        <div
          {...dropHandlers}
          className={cn(
            "overflow-hidden rounded-xl border bg-card/40 shadow-2xs transition-all duration-200 dark:bg-zinc-900/40",
            dragging
              ? "border-sky-500/60 ring-2 ring-sky-500/30"
              : "border-border/50 dark:border-white/10",
          )}
        >
          <button
            type="button"
            onClick={() => setDockExpanded((v) => !v)}
            className="flex w-full cursor-pointer select-none items-center justify-between px-3 py-2 text-xs font-semibold text-foreground transition-colors hover:bg-muted/40"
          >
            <div className="flex min-w-0 items-center gap-2">
              {dockExpanded ? (
                <ChevronDown size={14} className="shrink-0 text-muted-foreground/75" aria-hidden />
              ) : (
                <ChevronRight size={14} className="shrink-0 text-muted-foreground/75" aria-hidden />
              )}
              <div className="flex shrink-0 items-center justify-center rounded border border-sky-500/30 bg-sky-500/10 p-1 dark:bg-sky-500/20">
                <FolderOpen size={13} className="text-sky-500 dark:text-sky-400" aria-hidden />
              </div>
              <span className="truncate">{project.name}</span>
            </div>
            <span className="rounded-full border border-border/30 bg-muted/65 px-1.5 py-0.5 text-[0.714em] text-muted-foreground">
              {data ? (docs.length < data.total ? `${docs.length}/${data.total}` : data.total) : 0}
            </span>
          </button>

          {dockExpanded ? (
            <div className="border-t border-border/35 bg-card/10 p-1">
              {uploading ? (
                <div className="flex items-center gap-2.5 rounded-md px-2.5 py-1.5 pl-8 text-xs text-muted-foreground">
                  <Loader2 size={13} className="shrink-0 animate-spin" aria-hidden />
                  <span className="truncate">{t("projects_ws.docs_uploading", { name: uploading })}</span>
                </div>
              ) : null}
              {fileList}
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
        {modalDialogs}
      </div>
    );
  }

  return (
    <section className={panel ? "pt-4" : sectionCls}>
      {panel ? null : (
        <SectionHeading
          icon={<FileText className="h-4 w-4" aria-hidden />}
          title={t("projects_ws.docs")}
          count={data ? data.total : undefined}
        />
      )}

      {canManage ? (
        <div className={cn(panel ? "px-4 pb-4" : "px-4 pb-3")}>
          <div className="mb-2 flex justify-end">
            <button
              type="button"
              className={cn(secondaryBtn, "px-2.5 py-1 text-[11px]")}
              onClick={() => setModelsOpen(true)}
              title={t("projects_ws.docs_models")}
            >
              <Settings2 className="h-3.5 w-3.5" aria-hidden />
              {t("projects_ws.docs_models")}
            </button>
          </div>
          <button
            type="button"
            disabled={uploading !== null}
            onClick={() => inputRef.current?.click()}
            {...dropHandlers}
            className={cn(
              "focus-ring flex w-full cursor-pointer flex-col items-center gap-1 rounded-2xl border border-dashed px-3 text-center transition disabled:cursor-wait",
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
              {uploading
                ? t("projects_ws.docs_uploading", { name: uploading })
                : t("projects_ws.docs_drop")}
            </span>
            {hintText ? (
              <span className="text-[11px] text-muted-foreground">{hintText}</span>
            ) : null}
          </button>
          <div className="mt-2 flex flex-wrap items-center justify-center gap-2">
            <button
              type="button"
              disabled={uploading !== null}
              className={cn(secondaryBtn, "px-2.5 py-1 text-[11px]")}
              onClick={() => inputRef.current?.click()}
            >
              <Upload className="h-3.5 w-3.5" aria-hidden />
              {t("projects_ws.docs_pick_files")}
            </button>
            <button
              type="button"
              disabled={uploading !== null}
              className={cn(secondaryBtn, "px-2.5 py-1 text-[11px]")}
              onClick={() => folderInputRef.current?.click()}
            >
              <FolderUp className="h-3.5 w-3.5" aria-hidden />
              {t("projects_ws.docs_upload_folder")}
            </button>
          </div>
          <input
            ref={inputRef}
            type="file"
            multiple
            accept={accept}
            className="hidden"
            onChange={(e) => {
              const files = Array.from(e.target.files ?? []);
              e.target.value = "";
              void uploadPicked(files);
            }}
          />
          <input
            ref={folderInputRef}
            type="file"
            multiple
            accept={accept}
            className="hidden"
            {...({ webkitdirectory: "" } as Record<string, string>)}
            onChange={(e) => {
              const files = Array.from(e.target.files ?? []);
              e.target.value = "";
              void uploadPickedFolder(files);
            }}
          />
        </div>
      ) : (
        <p className="px-5 pb-2 text-[11px] text-muted-foreground">{t("projects_ws.docs_readonly_hint")}</p>
      )}

      {panel ? (
        <SectionHeading
          icon={<FileText className="h-4 w-4" aria-hidden />}
          title={t("projects_ws.docs_uploaded")}
          count={data ? data.total : undefined}
        />
      ) : null}

      {fileList}

      {errors.length > 0 ? (
        <div className="space-y-1 px-5 pb-3">
          {errors.map((e, i) => (
            <p key={i} className="text-xs text-destructive">
              {e}
            </p>
          ))}
        </div>
      ) : null}

      {data && docs.length < data.total ? (
        <div className="px-5 pb-3">
          <button
            type="button"
            onClick={() => void loadMore()}
            disabled={loadingMore}
            className={cn(secondaryBtn, "w-full px-3 py-2 text-xs")}
          >
            {loadingMore ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />
            ) : null}
            {t("projects_ws.docs_load_more", {
              shown: docs.length,
              total: data.total,
            })}
          </button>
        </div>
      ) : null}

      {data && limits && (limits.max_documents_per_dataset ?? 0) > 0 ? (
        <p className="border-t border-border/60 px-5 py-3 text-[11px] text-muted-foreground dark:border-white/10">
          {t("projects_ws.docs_usage", {
            count: data.usage.documents,
            max: limits.max_documents_per_dataset ?? 0,
            used: formatSize(data.usage.bytes),
            total: `${limits.max_dataset_mb ?? 0} MB`,
          })}
        </p>
      ) : null}

      {modalDialogs}
    </section>
  );
}
