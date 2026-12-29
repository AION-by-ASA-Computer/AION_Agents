"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  ArrowDown,
  ArrowUp,
  ArrowUpDown,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Copy,
  Download,
  Eye,
  FileText,
  Folder,
  FolderInput,
  FolderOpen,
  FolderUp,
  Loader2,
  Minus,
  RefreshCw,
  RotateCcw,
  Trash2,
  Upload,
  XCircle,
} from "lucide-react";
import { apiBase } from "@/lib/api";
import { apiFetch } from "@/lib/api/headers";
import { useT } from "@/lib/i18n/use-t";
import { cn } from "@/lib/cn";
import { Dialog } from "@/components/profiles/Dialog";
import { SearchField } from "@/components/ui/SearchField";
import { Select } from "@/components/ui/Select";
import { dangerBtn, ghostBtn, inputCls, outlineBtn, solidBtn } from "@/components/ui/classes";
import {
  apiErrorMessage,
  docStatusTone,
  formatBytes,
  formatDate,
  generationStatusTone,
  readApiError,
  type DatasetDocument,
  type DatasetJob,
  type DatasetLimits,
  type DocumentSummary,
  type DocumentsResponse,
  type DuplicateGroup,
  type FolderStat,
} from "./types";
import { DatasetPagesDialog } from "./DatasetPagesDialog";

const k = "admin_datasets.files";


const PAGE_SIZES = [25, 50, 100, 200, 500] as const;

type DocumentSort = "name" | "folder" | "size" | "status" | "pages" | "uploaded";
type SortOrder = "asc" | "desc";

const STATUS_FILTER_OPTIONS = [
  { value: "", labelKey: `${k}.status_all` },
  { value: "queued,parsing,indexing", labelKey: `${k}.status_in_progress` },
  { value: "ready", labelKey: `admin_datasets.doc_status.ready` },
  { value: "failed,partial", labelKey: `${k}.status_errors` },
  { value: "stored_only", labelKey: `admin_datasets.doc_status.stored_only` },
] as const;

/** Folder path helpers: always use `/` and never leading/trailing separators. */
function cleanFolder(value: string): string {
  return value
    .replace(/\\/g, "/")
    .split("/")
    .map((p) => p.trim())
    .filter((p) => p && p !== "." && p !== "..")
    .join("/");
}

function joinFolder(base: string, rel: string): string {
  const b = cleanFolder(base);
  const r = cleanFolder(rel);
  if (b && r) return `${b}/${r}`;
  return b || r;
}

function parentFolder(relPath: string): string {
  const normalized = relPath.replace(/\\/g, "/");
  const idx = normalized.lastIndexOf("/");
  return idx >= 0 ? normalized.slice(0, idx) : "";
}

type UploadEntry = { file: File; folderPath: string };

type QueueStatus = "pending" | "uploading" | "done" | "error";

interface UploadItem {
  id: string;
  name: string;
  size: number;
  folderPath: string;
  status: QueueStatus;
  error?: string;
  replaced?: boolean;
}

/** Reads a File from a FileSystemFileEntry. */
function readEntryFile(entry: FileSystemFileEntry): Promise<File> {
  return new Promise((resolve, reject) => entry.file(resolve, reject));
}

/** Reads all batches of a directory reader (readEntries returns <=100 entries per call). */
function readAllEntries(reader: FileSystemDirectoryReader): Promise<FileSystemEntry[]> {
  return new Promise((resolve, reject) => {
    const all: FileSystemEntry[] = [];
    const next = () =>
      reader.readEntries((batch) => {
        if (batch.length === 0) resolve(all);
        else {
          all.push(...batch);
          next();
        }
      }, reject);
    next();
  });
}

/** Recursively walks a dropped entry preserving its relative folder as folder_path. */
async function walkEntry(entry: FileSystemEntry, baseFolder: string, relDir: string, out: UploadEntry[]): Promise<void> {
  if (entry.isFile) {
    const file = await readEntryFile(entry as FileSystemFileEntry);
    out.push({ file, folderPath: joinFolder(baseFolder, relDir) });
    return;
  }
  if (entry.isDirectory) {
    const dir = entry as FileSystemDirectoryEntry;
    const rel = joinFolder(relDir, entry.name);
    const children = await readAllEntries(dir.createReader());
    for (const child of children) await walkEntry(child, baseFolder, rel, out);
  }
}

/** Collects files and folders of a drag/drop preserving relative paths. */
async function collectDrop(dataTransfer: DataTransfer, baseFolder: string): Promise<UploadEntry[]> {
  const items = Array.from(dataTransfer.items || []);
  const entries: FileSystemEntry[] = [];
  for (const item of items) {
    const getEntry = (item as unknown as { webkitGetAsEntry?: () => FileSystemEntry | null }).webkitGetAsEntry;
    if (typeof getEntry === "function") {
      const entry = getEntry.call(item);
      if (entry) entries.push(entry);
    }
  }
  if (entries.length === 0) {
    return Array.from(dataTransfer.files).map((file) => ({
      file,
      folderPath: cleanFolder(baseFolder),
    }));
  }
  const out: UploadEntry[] = [];
  for (const entry of entries) {
    await walkEntry(entry, cleanFolder(baseFolder), "", out);
  }
  return out;
}

type FolderTreeNode = {
  path: string;
  name: string;
  depth: number;
  ownFiles: number;
  ownBytes: number;
  totalFiles: number;
  totalBytes: number;
  /** Files directly in this folder. */
  entries: UploadEntry[];
  /** Files in this folder and all descendants (filled after the tree is built). */
  allEntries: UploadEntry[];
  children: FolderTreeNode[];
};

/** Build the folder tree of a pending folder upload (with recursive counts/sizes). */
function buildUploadFolderTree(entries: UploadEntry[], baseFolder: string): FolderTreeNode {
  const base = cleanFolder(baseFolder);
  const nodes = new Map<string, FolderTreeNode>();
  const makeNode = (path: string, name: string, depth: number): FolderTreeNode => {
    const existing = nodes.get(path);
    if (existing) return existing;
    const node: FolderTreeNode = {
      path,
      name,
      depth,
      ownFiles: 0,
      ownBytes: 0,
      totalFiles: 0,
      totalBytes: 0,
      entries: [],
      allEntries: [],
      children: [],
    };
    nodes.set(path, node);
    return node;
  };
  const root = makeNode(base, base || "/", 0);

  for (const entry of entries) {
    const folder = cleanFolder(entry.folderPath) || base;
    const rel =
      base && (folder === base || folder.startsWith(`${base}/`))
        ? folder.slice(base.length).replace(/^\/+/, "")
        : folder;
    let current = root;
    if (rel) {
      const parts = rel.split("/").filter(Boolean);
      let acc = base;
      for (const part of parts) {
        acc = acc ? `${acc}/${part}` : part;
        const thePath = base && !acc.startsWith(`${base}/`) && acc !== base ? `${base}/${acc}` : acc;
        let child = current.children.find((c) => c.path === thePath);
        if (!child) {
          child = makeNode(thePath, part, current.depth + 1);
          current.children.push(child);
        }
        current = child;
      }
    }
    current.ownFiles += 1;
    current.ownBytes += entry.file.size;
    current.entries.push(entry);
  }

  const compute = (node: FolderTreeNode): void => {
    node.children.sort((a, b) => a.name.localeCompare(b.name));
    let files = node.ownFiles;
    let bytes = node.ownBytes;
    const allEntries = [...node.entries];
    for (const child of node.children) {
      compute(child);
      files += child.totalFiles;
      bytes += child.totalBytes;
      allEntries.push(...child.allEntries);
    }
    node.totalFiles = files;
    node.totalBytes = bytes;
    node.allEntries = allEntries;
  };
  compute(root);
  return root;
}

function collectNodeEntries(node: FolderTreeNode): UploadEntry[] {
  return node.allEntries;
}

function countFolderNodes(node: FolderTreeNode): number {
  return 1 + node.children.reduce((sum, child) => sum + countFolderNodes(child), 0);
}

function collectCollapsiblePaths(node: FolderTreeNode): string[] {
  return [
    ...(node.children.length > 0 ? [node.path] : []),
    ...node.children.flatMap(collectCollapsiblePaths),
  ];
}

function collectStatsCollapsiblePaths(node: StatsFolderNode): string[] {
  return [
    ...(node.children.length > 0 ? [node.path] : []),
    ...node.children.flatMap(collectStatsCollapsiblePaths),
  ];
}

type FolderSort = "name" | "size_desc" | "size_asc" | "files_desc" | "files_asc";

function compareFolderNodes(
  a: { name: string; totalBytes: number; totalFiles: number },
  b: { name: string; totalBytes: number; totalFiles: number },
  sort: FolderSort,
): number {
  if (sort === "size_desc") return b.totalBytes - a.totalBytes || a.name.localeCompare(b.name);
  if (sort === "size_asc") return a.totalBytes - b.totalBytes || a.name.localeCompare(b.name);
  if (sort === "files_desc") return b.totalFiles - a.totalFiles || a.name.localeCompare(b.name);
  if (sort === "files_asc") return a.totalFiles - b.totalFiles || a.name.localeCompare(b.name);
  return a.name.localeCompare(b.name);
}

type StatsFolderNode = {
  path: string;
  name: string;
  depth: number;
  ownFiles: number;
  ownBytes: number;
  totalFiles: number;
  totalBytes: number;
  children: StatsFolderNode[];
};

/** Build the sidebar folder tree from per-folder direct counts returned by the API. */
function buildStatsFolderTree(stats: FolderStat[]): StatsFolderNode {
  const nodes = new Map<string, StatsFolderNode>();
  const makeNode = (path: string, name: string, depth: number): StatsFolderNode => {
    const existing = nodes.get(path);
    if (existing) return existing;
    const node: StatsFolderNode = {
      path,
      name,
      depth,
      ownFiles: 0,
      ownBytes: 0,
      totalFiles: 0,
      totalBytes: 0,
      children: [],
    };
    nodes.set(path, node);
    return node;
  };
  const root = makeNode("", "/", 0);
  const ensurePath = (path: string): StatsFolderNode => {
    if (!path) return root;
    const parts = path.split("/").filter(Boolean);
    let current = root;
    let acc = "";
    for (const part of parts) {
      acc = acc ? `${acc}/${part}` : part;
      let child = current.children.find((c) => c.path === acc);
      if (!child) {
        child = makeNode(acc, part, current.depth + 1);
        current.children.push(child);
      }
      current = child;
    }
    return current;
  };
  for (const stat of stats) {
    const clean = cleanFolder(stat.path);
    const node = ensurePath(clean);
    node.ownFiles += stat.files;
    node.ownBytes += stat.bytes;
  }
  const compute = (node: StatsFolderNode): void => {
    let files = node.ownFiles;
    let bytes = node.ownBytes;
    for (const child of node.children) {
      compute(child);
      files += child.totalFiles;
      bytes += child.totalBytes;
    }
    node.totalFiles = files;
    node.totalBytes = bytes;
  };
  compute(root);
  return root;
}

function SidebarFolderRows({
  node,
  sort,
  collapsed,
  onToggleCollapse,
  selectedPath,
  onSelect,
  t,
}: {
  node: StatsFolderNode;
  sort: FolderSort;
  collapsed: Set<string>;
  onToggleCollapse: (path: string) => void;
  selectedPath: string | null;
  onSelect: (path: string) => void;
  t: ReturnType<typeof useT>;
}) {
  const children = [...node.children].sort((a, b) => compareFolderNodes(a, b, sort));
  const hasChildren = children.length > 0;
  const isCollapsed = collapsed.has(node.path);
  const active = selectedPath === node.path;
  return (
    <>
      <div
        className={cn(
          "flex items-center gap-1 rounded-xl pr-1 text-sm transition-colors",
          active ? "bg-secondary font-medium text-foreground" : "text-muted-foreground hover:bg-secondary/50 hover:text-foreground",
        )}
        style={{ paddingLeft: `${4 + node.depth * 12}px` }}
      >
        {hasChildren ? (
          <button
            type="button"
            onClick={() => onToggleCollapse(node.path)}
            className="focus-ring flex h-7 w-6 shrink-0 items-center justify-center rounded-md hover:bg-secondary"
            aria-label={isCollapsed ? t(`${k}.expand_folder`) : t(`${k}.collapse_folder`)}
            title={isCollapsed ? t(`${k}.expand_folder`) : t(`${k}.collapse_folder`)}
          >
            {isCollapsed ? <ChevronRight className="h-3.5 w-3.5" aria-hidden /> : <ChevronDown className="h-3.5 w-3.5" aria-hidden />}
          </button>
        ) : (
          <span className="w-6 shrink-0" aria-hidden />
        )}
        <button
          type="button"
          onClick={() => onSelect(node.path)}
          title={node.path || t(`${k}.root`)}
          className="focus-ring flex min-w-0 flex-1 items-center gap-2 py-1.5 text-left"
        >
          {node.path === "" ? (
            <FolderOpen className="h-3.5 w-3.5 shrink-0" aria-hidden />
          ) : (
            <Folder className="h-3.5 w-3.5 shrink-0" aria-hidden />
          )}
          <span className="min-w-0 flex-1 truncate">{node.path === "" ? t(`${k}.root`) : node.name}</span>
          <span className="shrink-0 text-[11px] tabular-nums text-muted-foreground" title={t(`${k}.folder_select_count`, { files: node.totalFiles, size: formatBytes(node.totalBytes) })}>
            {node.totalFiles}
          </span>
        </button>
      </div>
      {hasChildren && !isCollapsed
        ? children.map((child) => (
            <SidebarFolderRows
              key={child.path}
              node={child}
              sort={sort}
              collapsed={collapsed}
              onToggleCollapse={onToggleCollapse}
              selectedPath={selectedPath}
              onSelect={onSelect}
              t={t}
            />
          ))
        : null}
    </>
  );
}

function SortHeader({
  label,
  column,
  sort,
  order,
  onSort,
}: {
  label: string;
  column: DocumentSort;
  sort: DocumentSort;
  order: SortOrder;
  onSort: (column: DocumentSort) => void;
}) {
  const active = sort === column;
  const ariaSort = active ? (order === "asc" ? "ascending" : "descending") : "none";
  const Icon = !active ? ArrowUpDown : order === "asc" ? ArrowUp : ArrowDown;
  return (
    <th scope="col" aria-sort={ariaSort} className="px-3 py-3">
      <button
        type="button"
        onClick={() => onSort(column)}
        className={cn(
          "focus-ring inline-flex items-center gap-1 rounded-md text-left uppercase tracking-wider transition-colors hover:text-foreground",
          active ? "text-foreground" : "text-muted-foreground",
        )}
      >
        {label}
        <Icon className="h-3 w-3 shrink-0" aria-hidden />
      </button>
    </th>
  );
}

function pageItems(current: number, total: number): Array<number | "ellipsis"> {
  if (total <= 7) return Array.from({ length: total }, (_, i) => i + 1);
  const pages = new Set<number>([1, total, current - 1, current, current + 1]);
  if (current <= 3) {
    pages.add(2);
    pages.add(3);
    pages.add(4);
  }
  if (current >= total - 2) {
    pages.add(total - 1);
    pages.add(total - 2);
    pages.add(total - 3);
  }
  const sorted = [...pages].filter((p) => p >= 1 && p <= total).sort((a, b) => a - b);
  const out: Array<number | "ellipsis"> = [];
  let prev = 0;
  for (const page of sorted) {
    if (prev && page - prev > 1) out.push("ellipsis");
    out.push(page);
    prev = page;
  }
  return out;
}

function PaginationBar({
  total,
  offset,
  visibleCount,
  pageSize,
  onPage,
  onPageSize,
  t,
}: {
  total: number;
  offset: number;
  visibleCount: number;
  pageSize: number;
  onPage: (page: number) => void;
  onPageSize: (size: number) => void;
  t: ReturnType<typeof useT>;
}) {
  const totalPages = Math.max(1, Math.ceil(total / pageSize));
  const current = Math.min(totalPages, Math.floor(offset / pageSize) + 1);
  const from = total === 0 ? 0 : offset + 1;
  const to = Math.min(offset + visibleCount, total);
  const baseBtn =
    "focus-ring inline-flex h-8 min-w-8 items-center justify-center rounded-lg border px-2 text-xs font-medium tabular-nums transition-colors disabled:pointer-events-none disabled:opacity-40";
  return (
    <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
      <div className="flex flex-wrap items-center gap-3">
        <span className="tabular-nums">{t(`${k}.page_info`, { from, to, total })}</span>
        <div className="w-40">
          <Select
            size="sm"
            value={String(pageSize)}
            onChange={(value) => onPageSize(Number(value))}
            aria-label={t(`${k}.per_page`)}
            options={PAGE_SIZES.map((size) => ({
              value: String(size),
              label: t(`${k}.per_page_option`, { count: size }),
            }))}
          />
        </div>
      </div>
      <nav aria-label={t(`${k}.pagination_aria`)} className="flex flex-wrap items-center gap-1">
        <button
          type="button"
          className={cn(baseBtn, "border-border bg-background text-muted-foreground hover:bg-secondary hover:text-foreground")}
          disabled={current <= 1}
          onClick={() => onPage(current - 1)}
          title={t(`${k}.page_prev`)}
          aria-label={t(`${k}.page_prev`)}
        >
          <ChevronLeft className="h-4 w-4" aria-hidden />
        </button>
        {pageItems(current, totalPages).map((item, idx) =>
          item === "ellipsis" ? (
            <span
              key={`ellipsis-${idx}`}
              className="inline-flex h-8 min-w-8 items-center justify-center text-muted-foreground"
              aria-hidden
            >
              …
            </span>
          ) : (
            <button
              key={item}
              type="button"
              onClick={() => onPage(item)}
              aria-current={item === current ? "page" : undefined}
              aria-label={t(`${k}.page_number`, { page: item })}
              className={cn(
                baseBtn,
                item === current
                  ? "border-foreground bg-foreground text-background"
                  : "border-border bg-background text-muted-foreground hover:bg-secondary hover:text-foreground",
              )}
            >
              {item}
            </button>
          ),
        )}
        <button
          type="button"
          className={cn(baseBtn, "border-border bg-background text-muted-foreground hover:bg-secondary hover:text-foreground")}
          disabled={current >= totalPages}
          onClick={() => onPage(current + 1)}
          title={t(`${k}.page_next`)}
          aria-label={t(`${k}.page_next`)}
        >
          <ChevronRight className="h-4 w-4" aria-hidden />
        </button>
      </nav>
    </div>
  );
}

function FolderTreeRows({
  node,
  root,
  selected,
  onToggle,
  sort,
  collapsed,
  onToggleCollapse,
  t,
}: {
  node: FolderTreeNode;
  root: FolderTreeNode;
  selected: Set<UploadEntry>;
  onToggle: (node: FolderTreeNode) => void;
  sort: FolderSort;
  collapsed: Set<string>;
  onToggleCollapse: (path: string) => void;
  t: ReturnType<typeof useT>;
}) {
  const checked =
    node.allEntries.length > 0 && node.allEntries.every((entry) => selected.has(entry));
  const partial =
    !checked && node.allEntries.some((entry) => selected.has(entry));
  const isRoot = node.path === root.path;
  const children = [...node.children].sort((a, b) => compareFolderNodes(a, b, sort));
  const hasChildren = children.length > 0;
  const isCollapsed = collapsed.has(node.path);
  return (
    <>
      <div
        className="flex items-center gap-2 border-b border-border/40 px-3 py-2 text-sm last:border-b-0"
        style={{ paddingLeft: `${12 + node.depth * 16}px` }}
      >
        {hasChildren ? (
          <button
            type="button"
            onClick={() => onToggleCollapse(node.path)}
            className="flex h-5 w-5 shrink-0 items-center justify-center rounded text-muted-foreground hover:bg-secondary hover:text-foreground"
            aria-label={isCollapsed ? t(`${k}.expand_folder`) : t(`${k}.collapse_folder`)}
            title={isCollapsed ? t(`${k}.expand_folder`) : t(`${k}.collapse_folder`)}
          >
            {isCollapsed ? <ChevronRight className="h-3.5 w-3.5" aria-hidden /> : <ChevronDown className="h-3.5 w-3.5" aria-hidden />}
          </button>
        ) : (
          <span className="h-5 w-5 shrink-0" aria-hidden />
        )}
        <button
          type="button"
          role="checkbox"
          aria-checked={partial ? "mixed" : checked}
          aria-label={node.name}
          onClick={() => onToggle(node)}
          className={cn(
            "flex h-4 w-4 shrink-0 items-center justify-center rounded border transition-colors",
            checked || partial
              ? "border-foreground bg-foreground text-background"
              : "border-border bg-background",
          )}
        >
          {checked ? (
            <Check className="h-3 w-3" aria-hidden />
          ) : partial ? (
            <Minus className="h-3 w-3" aria-hidden />
          ) : null}
        </button>
        <Folder className="h-3.5 w-3.5 shrink-0 text-muted-foreground" aria-hidden />
        <button
          type="button"
          onClick={() => onToggle(node)}
          className="min-w-0 flex-1 truncate text-left"
          title={node.path || "/"}
        >
          {isRoot ? node.path || t(`${k}.folder_select_root`) : node.name}
        </button>
        <span className="shrink-0 text-xs tabular-nums text-muted-foreground">
          {t(`${k}.folder_select_count`, {
            files: node.totalFiles,
            size: formatBytes(node.totalBytes),
          })}
        </span>
      </div>
      {hasChildren && !isCollapsed
        ? children.map((child) => (
            <FolderTreeRows
              key={child.path}
              node={child}
              root={root}
              selected={selected}
              onToggle={onToggle}
              sort={sort}
              collapsed={collapsed}
              onToggleCollapse={onToggleCollapse}
              t={t}
            />
          ))
        : null}
    </>
  );
}

/** Dialog shown before a folder upload: pick folders manually after seeing counts/sizes. */
function FolderUploadPickerDialog({
  entries,
  baseFolder,
  limits,
  usage,
  onCancel,
  onConfirm,
}: {
  entries: UploadEntry[];
  baseFolder: string;
  limits: DatasetLimits | null;
  usage: { documents: number; bytes: number };
  onCancel: () => void;
  onConfirm: (selectedEntries: UploadEntry[]) => void;
}) {
  const t = useT();
  const base = cleanFolder(baseFolder);
  const tree = useMemo(() => buildUploadFolderTree(entries, base), [entries, base]);
  const allEntries = useMemo(() => collectNodeEntries(tree), [tree]);
  const [selected, setSelected] = useState<Set<UploadEntry>>(() => new Set());
  const [folderSort, setFolderSort] = useState<FolderSort>("name");
  const [collapsed, setCollapsed] = useState<Set<string>>(() => new Set());

  const totalBytes = useMemo(() => entries.reduce((sum, e) => sum + e.file.size, 0), [entries]);
  const selectedEntries = useMemo(
    () => entries.filter((entry) => selected.has(entry)),
    [entries, selected],
  );
  const selectedBytes = useMemo(
    () => selectedEntries.reduce((sum, e) => sum + e.file.size, 0),
    [selectedEntries],
  );

  const toggleNode = (node: FolderTreeNode) => {
    setSelected((prev) => {
      const next = new Set(prev);
      const allSelected =
        node.allEntries.length > 0 &&
        node.allEntries.every((entry) => prev.has(entry));
      if (allSelected) {
        for (const entry of node.allEntries) next.delete(entry);
      } else {
        for (const entry of node.allEntries) next.add(entry);
      }
      return next;
    });
  };
  const selectAll = () => setSelected(new Set(allEntries));
  const selectNone = () => setSelected(new Set());
  const collapsiblePaths = useMemo(() => collectCollapsiblePaths(tree), [tree]);
  const collapseAll = () => setCollapsed(new Set(collapsiblePaths));
  const expandAll = () => setCollapsed(new Set());
  const toggleCollapse = (path: string) =>
    setCollapsed((prev) => {
      const next = new Set(prev);
      if (next.has(path)) next.delete(path);
      else next.add(path);
      return next;
    });

  const remainingDocs =
    limits !== null ? Math.max(0, limits.max_documents_per_dataset - usage.documents) : null;
  const remainingBytes =
    limits !== null
      ? Math.max(0, limits.max_dataset_mb * 1024 * 1024 - usage.bytes)
      : null;
  const exceedsDocs = remainingDocs !== null && selectedEntries.length > remainingDocs;
  const exceedsBytes = remainingBytes !== null && selectedBytes > remainingBytes;
  const canConfirm = selectedEntries.length > 0 && !exceedsDocs && !exceedsBytes;

  return (
    <Dialog
      title={t(`${k}.folder_select_title`)}
      description={t(`${k}.folder_select_description`, {
        files: entries.length,
        size: formatBytes(totalBytes),
        folders: countFolderNodes(tree),
      })}
      closeLabel={t(`${k}.folder_select_cancel`)}
      onClose={onCancel}
      className="max-w-2xl"
      fill
      icon={<FolderOpen className="h-4 w-4" aria-hidden />}
    >
      <div className="flex min-h-0 flex-1 flex-col gap-3">
        <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
          <span className="font-medium text-foreground">
            {t(`${k}.folder_select_selected`, {
              files: selectedEntries.length,
              size: formatBytes(selectedBytes),
            })}
          </span>
          <div className="flex items-center gap-1">
            <button type="button" className={ghostBtn} onClick={selectAll}>
              {t(`${k}.folder_select_all`)}
            </button>
            <button type="button" className={ghostBtn} onClick={selectNone} disabled={selected.size === 0}>
              {t(`${k}.folder_select_none`)}
            </button>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <span>{t(`${k}.folder_sort`)}</span>
          <div className="w-52">
            <Select
              size="sm"
              value={folderSort}
              onChange={(value) => setFolderSort(value as FolderSort)}
              aria-label={t(`${k}.folder_sort`)}
              options={[
                { value: "name", label: t(`${k}.folder_sort_name`) },
                { value: "size_desc", label: t(`${k}.folder_sort_size_desc`) },
                { value: "size_asc", label: t(`${k}.folder_sort_size_asc`) },
                { value: "files_desc", label: t(`${k}.folder_sort_files_desc`) },
                { value: "files_asc", label: t(`${k}.folder_sort_files_asc`) },
              ]}
            />
          </div>
          <button type="button" className={ghostBtn} onClick={expandAll}>
            {t(`${k}.expand_all`)}
          </button>
          <button type="button" className={ghostBtn} onClick={collapseAll}>
            {t(`${k}.collapse_all`)}
          </button>
        </div>
        {exceedsDocs && remainingDocs !== null ? (
          <p className="rounded-xl border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-900 dark:text-amber-200" role="alert">
            {t(`${k}.folder_select_exceeds_docs`, {
              remaining: remainingDocs,
              selected: selectedEntries.length,
            })}
          </p>
        ) : null}
        {exceedsBytes && remainingBytes !== null ? (
          <p className="rounded-xl border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-900 dark:text-amber-200" role="alert">
            {t(`${k}.folder_select_exceeds_size`, {
              remaining: formatBytes(remainingBytes),
              selected: formatBytes(selectedBytes),
            })}
          </p>
        ) : null}
        <div className="min-h-0 flex-1 overflow-y-auto rounded-xl border border-border/70 bg-card">
          <FolderTreeRows
            node={tree}
            root={tree}
            selected={selected}
            onToggle={toggleNode}
            sort={folderSort}
            collapsed={collapsed}
            onToggleCollapse={toggleCollapse}
            t={t}
          />
        </div>
        <div className="flex shrink-0 justify-end gap-2">
          <button type="button" className={outlineBtn} onClick={onCancel}>
            {t(`${k}.folder_select_cancel`)}
          </button>
          <button
            type="button"
            className={solidBtn}
            disabled={!canConfirm}
            onClick={() => onConfirm(selectedEntries)}
          >
            <Upload className="h-4 w-4" aria-hidden />
            {t(`${k}.folder_select_confirm`, { count: selectedEntries.length })}
          </button>
        </div>
      </div>
    </Dialog>
  );
}

/** Files tab: folder tree, upload queue, document actions and the jobs queue panel. */
export function DatasetFilesTab({
  datasetId,
  canWrite,
  show,
  onChanged,
}: {
  datasetId: string;
  canWrite: boolean;
  show: (message: string, variant?: "success" | "error" | "warning" | "info") => void;
  onChanged: () => void;
}) {
  const t = useT();
  const base = `${apiBase()}/admin/datasets/${encodeURIComponent(datasetId)}`;

  const [docs, setDocs] = useState<DatasetDocument[] | null>(null);
  const [total, setTotal] = useState(0);
  const [usage, setUsage] = useState<{ documents: number; bytes: number }>({ documents: 0, bytes: 0 });
  const [limits, setLimits] = useState<DatasetLimits | null>(null);
  const [summary, setSummary] = useState<DocumentSummary | null>(null);
  const [folderStats, setFolderStats] = useState<FolderStat[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);

  // Filters and folder navigation: null = all files (recursive), "" = root folder.
  const [folder, setFolder] = useState<string | null>(null);
  const [statusFilter, setStatusFilter] = useState("");
  const [qInput, setQInput] = useState("");
  const [q, setQ] = useState("");
  const [sort, setSort] = useState<DocumentSort>("folder");
  const [order, setOrder] = useState<SortOrder>("asc");
  const [offset, setOffset] = useState(0);
  const [pageSize, setPageSize] = useState(100);
  const [selected, setSelected] = useState<string[]>([]);
  const [sidebarSort, setSidebarSort] = useState<FolderSort>("name");
  const [sidebarCollapsed, setSidebarCollapsed] = useState<Set<string>>(() => new Set());

  // Upload queue and drop state.
  const [queue, setQueue] = useState<UploadItem[]>([]);
  const [uploading, setUploading] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [conflict, setConflict] = useState<"rename" | "replace">("rename");
  const [folderPicker, setFolderPicker] = useState<{
    entries: UploadEntry[];
    targetFolder: string;
  } | null>(null);
  const uploadSeq = useRef(0);
  const loadedRef = useRef(false);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const folderInputRef = useRef<HTMLInputElement | null>(null);

  // Jobs queue.
  const [jobs, setJobs] = useState<DatasetJob[]>([]);
  const [jobsOpen, setJobsOpen] = useState(false);

  // Dialogs.
  const [previewDoc, setPreviewDoc] = useState<DatasetDocument | null>(null);
  const [deleteIds, setDeleteIds] = useState<string[] | null>(null);
  const [moveTarget, setMoveTarget] = useState<{ ids: string[]; folder: string } | null>(null);
  const [busyAction, setBusyAction] = useState(false);

  // Duplicates dialog: group -> discard set (everything not kept).
  const [duplicatesOpen, setDuplicatesOpen] = useState(false);
  const [duplicatesLoading, setDuplicatesLoading] = useState(false);
  const [duplicatesError, setDuplicatesError] = useState<string | null>(null);
  const [duplicateGroups, setDuplicateGroups] = useState<DuplicateGroup[] | null>(null);
  const [discardIds, setDiscardIds] = useState<Set<string>>(() => new Set());

  // Debounce the free-text search (list polls every 3 s with server filters).
  useEffect(() => {
    const id = window.setTimeout(() => {
      setQ(qInput.trim());
      setOffset(0);
    }, 350);
    return () => window.clearTimeout(id);
  }, [qInput]);

  // Give the folder picker the non-standard webkitdirectory attribute.
  useEffect(() => {
    const el = folderInputRef.current;
    if (el) {
      el.setAttribute("webkitdirectory", "");
      el.setAttribute("directory", "");
    }
  }, [canWrite]);

  // Clear selection when the visible list changes.
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- reset selection on filter/folder/page change
    setSelected([]);
  }, [folder, statusFilter, q, sort, order, offset, pageSize]);

  const loadDocs = useCallback(
    async (initial = false) => {
      try {
        const params = new URLSearchParams({
          limit: String(pageSize),
          offset: String(offset),
          sort,
          order,
        });
        if (folder !== null) params.set("folder", folder);
        if (statusFilter) params.set("status", statusFilter);
        if (q) params.set("q", q);
        const res = await apiFetch(`${base}/documents?${params.toString()}`);
        if (!res.ok) throw await readApiError(res);
        const data = (await res.json()) as DocumentsResponse;
        setDocs(data.documents);
        setTotal(data.total);
        setUsage(data.usage);
        setLimits(data.limits);
        setSummary(data.summary);
        setFolderStats(data.folders ?? []);
        setLoadError(null);
        const safeOffset =
          data.total === 0
            ? 0
            : Math.min(offset, Math.floor((data.total - 1) / pageSize) * pageSize);
        if (safeOffset !== offset) setOffset(safeOffset);
      } catch (err) {
        if (initial) setLoadError(apiErrorMessage(t, err));
      } finally {
        if (initial) {
          loadedRef.current = true;
          setDocs((prev) => prev ?? []);
        }
      }
    },
    [base, folder, statusFilter, q, sort, order, offset, pageSize, t],
  );

  const loadJobs = useCallback(async () => {
    try {
      const res = await apiFetch(`${base}/jobs?limit=50`);
      if (res.ok) {
        const data = (await res.json()) as DatasetJob[];
        setJobs(Array.isArray(data) ? data : []);
      }
    } catch {
      /* jobs panel is informative; list polling reports connectivity */
    }
  }, [base]);

  // Initial load + filter change + 3-second polling alongside the jobs queue.
  useEffect(() => {
    void loadDocs(!loadedRef.current);
    void loadJobs();
  }, [loadDocs, loadJobs]);

  useEffect(() => {
    const id = window.setInterval(() => {
      void loadDocs(false);
      void loadJobs();
    }, 3000);
    return () => window.clearInterval(id);
  }, [loadDocs, loadJobs]);

  const sidebarTree = useMemo(() => buildStatsFolderTree(folderStats), [folderStats]);
  const sidebarChildren = useMemo(
    () => [...sidebarTree.children].sort((a, b) => compareFolderNodes(a, b, sidebarSort)),
    [sidebarTree, sidebarSort],
  );
  const sidebarCollapsiblePaths = useMemo(
    () => collectStatsCollapsiblePaths(sidebarTree),
    [sidebarTree],
  );
  const rootCount = sidebarTree.ownFiles;
  const allCount = summary?.total ?? usage.documents;

  const activeJobs = jobs.filter((j) => j.status === "queued" || j.status === "running");
  const inProgressCount = Math.max(summary?.in_progress ?? 0, activeJobs.length);

  const selectFolder = (path: string | null) => {
    setFolder(path);
    setOffset(0);
  };

  const changePage = (page: number) => {
    const totalPages = Math.max(1, Math.ceil(total / pageSize));
    const clamped = Math.min(totalPages, Math.max(1, page));
    setOffset((clamped - 1) * pageSize);
  };

  const changePageSize = (size: number) => {
    setPageSize(size);
    setOffset(0);
  };

  const changeStatusFilter = (value: string) => {
    setStatusFilter(value);
    setOffset(0);
  };

  const toggleSort = (column: DocumentSort) => {
    if (sort === column) {
      setOrder((prev) => (prev === "asc" ? "desc" : "asc"));
    } else {
      setSort(column);
      setOrder(column === "size" || column === "uploaded" || column === "pages" ? "desc" : "asc");
    }
    setOffset(0);
  };

  const toggleSidebarCollapse = (path: string) =>
    setSidebarCollapsed((prev) => {
      const next = new Set(prev);
      if (next.has(path)) next.delete(path);
      else next.add(path);
      return next;
    });

  // ---- uploads ------------------------------------------------------------------------

  const updateQueueItem = (id: string, patch: Partial<UploadItem>) => {
    setQueue((prev) => prev.map((it) => (it.id === id ? { ...it, ...patch } : it)));
  };

  const uploadEntries = async (entries: UploadEntry[]) => {
    if (!canWrite || uploading || entries.length === 0) return;
    const targetFolder = folder ?? "";
    const items: UploadItem[] = entries.map((entry) => ({
      id: `u${++uploadSeq.current}`,
      name: entry.file.name,
      size: entry.file.size,
      folderPath: entry.folderPath || cleanFolder(targetFolder),
      status: "pending",
    }));
    setQueue((prev) => [...prev, ...items]);
    setUploading(true);
    try {
      for (let i = 0; i < entries.length; i++) {
        const item = items[i];
        const entry = entries[i];
        updateQueueItem(item.id, { status: "uploading" });
        const form = new FormData();
        form.append("file", entry.file, entry.file.name);
        form.append("folder_path", entry.folderPath || cleanFolder(targetFolder));
        form.append("on_conflict", conflict);
        try {
          const res = await apiFetch(`${base}/documents`, { method: "POST", body: form });
          if (!res.ok) throw await readApiError(res);
          const doc = (await res.json()) as DatasetDocument & { replaced?: boolean };
          updateQueueItem(item.id, { status: "done", replaced: Boolean(doc.replaced) });
        } catch (err) {
          updateQueueItem(item.id, { status: "error", error: apiErrorMessage(t, err) });
        }
      }
    } finally {
      setUploading(false);
      await loadDocs(false);
      onChanged();
    }
  };

  const handleFileInput = (list: FileList | null) => {
    if (!list) return;
    const files = Array.from(list);
    if (files.length === 0) return;
    const targetFolder = cleanFolder(folder ?? "");
    const hasFolder = files.some((file) =>
      Boolean((file as File & { webkitRelativePath?: string }).webkitRelativePath),
    );
    const entries: UploadEntry[] = files.map((file) => {
      const rel = (file as File & { webkitRelativePath?: string }).webkitRelativePath || "";
      return {
        file,
        folderPath: rel ? joinFolder(targetFolder, parentFolder(rel)) : targetFolder,
      };
    });
    // A folder selection opens the folder picker first (counts/sizes and manual selection).
    if (hasFolder) {
      setFolderPicker({ entries, targetFolder });
      return;
    }
    void uploadEntries(entries);
  };

  const handleDrop = async (e: React.DragEvent) => {
    e.preventDefault();
    setDragging(false);
    if (!canWrite || uploading) return;
    if (!e.dataTransfer.files.length && !e.dataTransfer.items.length) return;
    const targetFolder = cleanFolder(folder ?? "");
    try {
      const entries = await collectDrop(e.dataTransfer, targetFolder);
      const hasFolder = entries.some(
        (entry) => cleanFolder(entry.folderPath) !== targetFolder,
      );
      if (hasFolder) {
        setFolderPicker({ entries, targetFolder });
      } else {
        await uploadEntries(entries);
      }
    } catch (err) {
      show(apiErrorMessage(t, err), "error");
    }
  };

  // ---- bulk actions -------------------------------------------------------------------

  const runBulk = async (
    action: "retry" | "delete" | "move",
    ids: string[],
    folderPath?: string,
  ): Promise<boolean> => {
    if (ids.length === 0) return false;
    setBusyAction(true);
    try {
      const res = await apiFetch(`${base}/documents/bulk`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          action,
          document_ids: ids,
          ...(action === "move" ? { folder_path: folderPath ?? "" } : {}),
        }),
      });
      if (!res.ok) throw await readApiError(res);
      const result = (await res.json()) as { ok: boolean; done: string[]; errors: { id: string; code: string }[] };
      if (result.errors?.length) {
        show(
          t(`${k}.bulk_partial`, {
            done: result.done.length,
            errors: result.errors.map((e) => apiErrorMessage(t, { code: e.code, status: 0 })).join(", "),
          }),
          "warning",
        );
      } else {
        const key = action === "retry" ? "bulk_retried" : action === "delete" ? "bulk_deleted" : "bulk_moved";
        show(t(`${k}.${key}`, { count: result.done.length }));
      }
      setSelected([]);
      setDeleteIds(null);
      setMoveTarget(null);
      await loadDocs(false);
      onChanged();
      return true;
    } catch (err) {
      const msg = apiErrorMessage(t, err);
      setError(msg);
      show(msg, "error");
      return false;
    } finally {
      setBusyAction(false);
    }
  };

  const download = async (doc: DatasetDocument) => {
    try {
      const res = await apiFetch(`${base}/documents/${encodeURIComponent(doc.id)}/download`);
      if (!res.ok) throw await readApiError(res);
      const href = URL.createObjectURL(await res.blob());
      const a = document.createElement("a");
      a.href = href;
      a.download = doc.original_name;
      a.click();
      window.setTimeout(() => URL.revokeObjectURL(href), 10_000);
    } catch (err) {
      show(apiErrorMessage(t, err), "error");
    }
  };

  const loadDuplicates = async () => {
    setDuplicatesLoading(true);
    setDuplicatesError(null);
    try {
      const res = await apiFetch(`${base}/duplicates`);
      if (!res.ok) throw await readApiError(res);
      const data = (await res.json()) as { groups: DuplicateGroup[] };
      const groups = data.groups ?? [];
      setDuplicateGroups(groups);
      const next = new Set<string>();
      for (const group of groups) {
        const keep = [...group.members].sort((a, b) => {
          const versionDiff = (b.version ?? 1) - (a.version ?? 1);
          if (versionDiff !== 0) return versionDiff;
          const dateDiff =
            Date.parse(b.uploaded_at || "") - Date.parse(a.uploaded_at || "");
          if (!Number.isNaN(dateDiff) && dateDiff !== 0) return dateDiff;
          return a.id.localeCompare(b.id);
        })[0];
        for (const member of group.members) {
          if (member.id !== keep?.id) next.add(member.id);
        }
      }
      setDiscardIds(next);
    } catch (err) {
      setDuplicatesError(apiErrorMessage(t, err));
      setDuplicateGroups([]);
      setDiscardIds(new Set());
    } finally {
      setDuplicatesLoading(false);
    }
  };

  const openDuplicates = () => {
    setDuplicatesOpen(true);
    setDuplicateGroups(null);
    setDiscardIds(new Set());
    void loadDuplicates();
  };

  const setDuplicateDisposition = (id: string, disposition: "keep" | "discard") => {
    setDiscardIds((prev) => {
      const next = new Set(prev);
      if (disposition === "discard") next.add(id);
      else next.delete(id);
      return next;
    });
  };

  const duplicateMembers = useMemo(() => {
    const map = new Map<string, DatasetDocument>();
    for (const group of duplicateGroups ?? []) {
      for (const member of group.members) map.set(member.id, member);
    }
    return map;
  }, [duplicateGroups]);

  const duplicateDiscardIds = useMemo(
    () => Array.from(discardIds).filter((id) => duplicateMembers.has(id)),
    [discardIds, duplicateMembers],
  );
  const duplicateDiscardBytes = useMemo(
    () =>
      duplicateDiscardIds.reduce(
        (sum, id) => sum + (duplicateMembers.get(id)?.size_bytes ?? 0),
        0,
      ),
    [duplicateDiscardIds, duplicateMembers],
  );
  const duplicateMemberCount = duplicateMembers.size;

  const deleteDuplicates = async () => {
    if (duplicateDiscardIds.length === 0) return;
    const ok = await runBulk("delete", duplicateDiscardIds);
    if (ok) {
      setDuplicatesOpen(false);
      setDuplicateGroups(null);
      setDiscardIds(new Set());
    }
  };

  const toggleSelected = (id: string) => {
    setSelected((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));
  };

  const allVisibleSelected = (docs?.length ?? 0) > 0 && (docs ?? []).every((d) => selected.includes(d.id));
  const toggleAll = () => {
    if (!docs) return;
    setSelected(allVisibleSelected ? [] : docs.map((d) => d.id));
  };

  const displayPath = (doc: DatasetDocument) =>
    doc.folder_path ? `${doc.folder_path}/${doc.original_name}` : doc.original_name;

  const folderBreadcrumbs = useMemo(() => {
    if (folder === null) return null;
    const parts = folder ? folder.split("/") : [];
    const crumbs: { label: string; path: string }[] = [{ label: t(`${k}.root`), path: "" }];
    let acc = "";
    for (const part of parts) {
      acc = acc ? `${acc}/${part}` : part;
      crumbs.push({ label: part, path: acc });
    }
    return crumbs;
  }, [folder, t]);

  const uploadingBusy = uploading || queue.some((it) => it.status === "pending" || it.status === "uploading");

  return (
    <div className="flex flex-col gap-4">
      {loadError && (
        <div className="flex flex-wrap items-center gap-3 rounded-2xl border border-destructive/30 bg-destructive/10 px-4 py-3 text-sm text-destructive" role="alert">
          <span className="min-w-0 flex-1">{t(`${k}.load_error`, { error: loadError })}</span>
          <button type="button" className={outlineBtn} onClick={() => void loadDocs(true)}>
            <RefreshCw className="h-3.5 w-3.5" aria-hidden />
            {t("admin_datasets.retry")}
          </button>
        </div>
      )}

      <div className="flex flex-wrap items-stretch divide-y divide-border/50 overflow-hidden rounded-2xl border border-border/70 bg-card sm:flex-nowrap sm:divide-x sm:divide-y-0">
        <button
          type="button"
          onClick={() => changeStatusFilter("")}
          aria-pressed={statusFilter === ""}
          className={cn(
            "focus-ring flex min-w-[9rem] flex-1 items-center gap-3 px-4 py-3 text-left transition-colors",
            statusFilter === "" ? "bg-secondary/70" : "hover:bg-secondary/40",
          )}
        >
          <FileText className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden />
          <span className="min-w-0">
            <span className="block text-[11px] font-medium uppercase tracking-wider text-muted-foreground">
              {t(`${k}.summary_uploaded`)}
            </span>
            <span className="block text-lg font-semibold tabular-nums leading-tight">
              {summary?.total ?? 0}
            </span>
            <span className="block text-[11px] tabular-nums text-muted-foreground">
              {formatBytes(summary?.bytes ?? 0)}
            </span>
          </span>
        </button>
        <button
          type="button"
          onClick={() => changeStatusFilter("ready")}
          aria-pressed={statusFilter === "ready"}
          className={cn(
            "focus-ring flex min-w-[9rem] flex-1 items-center gap-3 px-4 py-3 text-left transition-colors",
            statusFilter === "ready" ? "bg-success/10" : "hover:bg-secondary/40",
          )}
        >
          <CheckCircle2 className="h-4 w-4 shrink-0 text-success" aria-hidden />
          <span className="min-w-0">
            <span className="block text-[11px] font-medium uppercase tracking-wider text-muted-foreground">
              {t(`${k}.summary_indexed`)}
            </span>
            <span className="block text-lg font-semibold tabular-nums leading-tight text-success">
              {summary?.indexed ?? 0}
            </span>
            <span className="block text-[11px] tabular-nums text-muted-foreground">
              {summary && summary.total > 0
                ? `${Math.round((summary.indexed / summary.total) * 100)}%`
                : "—"}
            </span>
          </span>
        </button>
        <button
          type="button"
          onClick={() => changeStatusFilter("queued,parsing,indexing")}
          aria-pressed={statusFilter === "queued,parsing,indexing"}
          className={cn(
            "focus-ring flex min-w-[9rem] flex-1 items-center gap-3 px-4 py-3 text-left transition-colors",
            statusFilter === "queued,parsing,indexing" ? "bg-secondary/70" : "hover:bg-secondary/40",
          )}
        >
          {inProgressCount > 0 ? (
            <Loader2 className="h-4 w-4 shrink-0 animate-spin text-muted-foreground" aria-hidden />
          ) : (
            <ArrowUpDown className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden />
          )}
          <span className="min-w-0">
            <span className="block text-[11px] font-medium uppercase tracking-wider text-muted-foreground">
              {t(`${k}.summary_in_progress`)}
            </span>
            <span className="block text-lg font-semibold tabular-nums leading-tight">
              {inProgressCount}
            </span>
            <span className="block text-[11px] tabular-nums text-muted-foreground">
              {t(`${k}.summary_in_progress_hint`)}
            </span>
          </span>
        </button>
        <button
          type="button"
          onClick={() => changeStatusFilter("failed,partial")}
          aria-pressed={statusFilter === "failed,partial"}
          className={cn(
            "focus-ring flex min-w-[9rem] flex-1 items-center gap-3 px-4 py-3 text-left transition-colors",
            statusFilter === "failed,partial" ? "bg-destructive/10" : "hover:bg-secondary/40",
          )}
        >
          <AlertTriangle
            className={cn(
              "h-4 w-4 shrink-0",
              (summary?.errors ?? 0) > 0 ? "text-destructive" : "text-muted-foreground",
            )}
            aria-hidden
          />
          <span className="min-w-0">
            <span className="block text-[11px] font-medium uppercase tracking-wider text-muted-foreground">
              {t(`${k}.summary_errors`)}
            </span>
            <span
              className={cn(
                "block text-lg font-semibold tabular-nums leading-tight",
                (summary?.errors ?? 0) > 0 ? "text-destructive" : "text-foreground",
              )}
            >
              {summary?.errors ?? 0}
            </span>
            <span className="block text-[11px] tabular-nums text-muted-foreground">
              {summary?.partial ? t(`${k}.summary_partial`, { count: summary.partial }) : t(`${k}.summary_errors_hint`)}
            </span>
          </span>
        </button>
      </div>

      {/* Drop zone, upload buttons, conflict mode and limits */}
      <div
        onDragOver={
          canWrite
            ? (e) => {
                if (!e.dataTransfer.types.includes("Files")) return;
                e.preventDefault();
                setDragging(true);
              }
            : undefined
        }
        onDragLeave={canWrite ? () => setDragging(false) : undefined}
        onDrop={canWrite ? (e) => void handleDrop(e) : undefined}
        className={cn(
          "rounded-2xl border border-dashed bg-card/70 p-4 transition-colors",
          dragging ? "border-foreground/50 bg-secondary/50 ring-2 ring-foreground/10" : "border-border",
        )}
      >
        <div className="flex flex-wrap items-start gap-3">
          <div className="min-w-0 flex-1">
            <p className="text-sm text-muted-foreground">
              {canWrite ? t(`${k}.drop_hint`) : t(`${k}.read_only_hint`)}
            </p>
            {limits && (
              <p className="mt-1 text-xs text-muted-foreground/80">
                {t(`${k}.limits`, {
                  documents: usage.documents,
                  maxDocuments: limits.max_documents_per_dataset,
                  used: formatBytes(usage.bytes),
                  maxMb: limits.max_dataset_mb,
                  fileMb: limits.max_file_mb,
                })}
              </p>
            )}
          </div>
          {canWrite && (
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                className={outlineBtn}
                disabled={uploadingBusy}
                onClick={() => fileInputRef.current?.click()}
              >
                <Upload className="h-4 w-4" aria-hidden />
                {t(`${k}.upload_files`)}
              </button>
              <button
                type="button"
                className={outlineBtn}
                disabled={uploadingBusy}
                onClick={() => folderInputRef.current?.click()}
              >
                <FolderUp className="h-4 w-4" aria-hidden />
                {t(`${k}.upload_folder`)}
              </button>
              <input
                ref={fileInputRef}
                type="file"
                multiple
                className="hidden"
                onChange={(e) => {
                  handleFileInput(e.target.files);
                  e.target.value = "";
                }}
              />
              <input
                ref={folderInputRef}
                type="file"
                multiple
                className="hidden"
                onChange={(e) => {
                  handleFileInput(e.target.files);
                  e.target.value = "";
                }}
              />
            </div>
          )}
        </div>
        {canWrite && (
          <div className="mt-3 flex flex-wrap items-center gap-3 border-t border-border/60 pt-3 text-xs text-muted-foreground">
            <span>
              {t(`${k}.upload_to`, { folder: folder === null || folder === "" ? "/" : folder })}
            </span>
            <span className="inline-flex items-center gap-1.5">
              <span>{t(`${k}.on_conflict`)}</span>
              <Select
                size="sm"
                value={conflict}
                onChange={setConflict}
                disabled={uploadingBusy}
                aria-label={t(`${k}.on_conflict`)}
                options={[
                  { value: "rename", label: t(`${k}.conflict_rename`) },
                  { value: "replace", label: t(`${k}.conflict_replace`) },
                ]}
              />
            </span>
          </div>
        )}
      </div>

      {/* Upload queue */}
      {queue.length > 0 && (
        <div className="rounded-2xl border border-border/70 bg-card">
          <div className="flex items-center gap-2 border-b border-border/60 px-4 py-2.5">
            <span className="text-sm font-medium">{t(`${k}.queue_title`)}</span>
            <span className="rounded-md bg-secondary px-1.5 py-0.5 text-[11px] tabular-nums text-muted-foreground">
              {queue.filter((it) => it.status === "done").length}/{queue.length}
            </span>
            <button
              type="button"
              className={cn(ghostBtn, "ml-auto h-8 text-xs")}
              disabled={uploadingBusy}
              onClick={() => setQueue([])}
            >
              {t(`${k}.queue_clear`)}
            </button>
          </div>
          <ul className="max-h-56 divide-y divide-border/40 overflow-y-auto">
            {queue.map((it) => (
              <li key={it.id} className="flex items-center gap-3 px-4 py-2 text-sm">
                {it.status === "done" && <CheckCircle2 className="h-4 w-4 shrink-0 text-success" aria-hidden />}
                {it.status === "error" && <XCircle className="h-4 w-4 shrink-0 text-destructive" aria-hidden />}
                {(it.status === "pending" || it.status === "uploading") && (
                  <Loader2 className="h-4 w-4 shrink-0 animate-spin text-muted-foreground" aria-hidden />
                )}
                <div className="min-w-0 flex-1">
                  <p className="truncate">{it.name}</p>
                  <p className="truncate text-xs text-muted-foreground">
                    {formatBytes(it.size)}
                    {it.folderPath ? ` · ${it.folderPath}` : ""}
                  </p>
                  {it.error && <p className="mt-0.5 break-words text-xs text-destructive">{it.error}</p>}
                </div>
                <span className="shrink-0 text-xs text-muted-foreground">
                  {it.status === "done" && (it.replaced ? t(`${k}.queue_replaced`) : t(`${k}.queue_done`))}
                  {it.status === "error" && t(`${k}.queue_error`)}
                  {it.status === "uploading" && t(`${k}.queue_uploading`)}
                  {it.status === "pending" && t(`${k}.queue_pending`)}
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}

      {/* Jobs queue panel */}
      <section className="rounded-2xl border border-border/70 bg-card/70">
        <button
          type="button"
          onClick={() => setJobsOpen((o) => !o)}
          aria-expanded={jobsOpen}
          className="focus-ring flex w-full items-center gap-2 px-4 py-2.5 text-left text-sm"
        >
          {jobsOpen ? <ChevronDown className="h-4 w-4 text-muted-foreground" aria-hidden /> : <ChevronRight className="h-4 w-4 text-muted-foreground" aria-hidden />}
          <span className="font-medium">{t(`${k}.jobs_title`)}</span>
          <span className="ml-1 text-xs text-muted-foreground">
            {t(`${k}.jobs_summary`, { active: activeJobs.length, total: jobs.length })}
          </span>
          {jobs.slice(0, 1).map((j) => (
            <span
              key={j.id}
              className={cn(
                "ml-auto hidden rounded-full px-2 py-0.5 text-[11px] font-medium ring-1 ring-inset sm:inline-flex",
                generationStatusTone(j.status),
              )}
            >
              {t(`admin_datasets.job_status.${j.status}`)}
            </span>
          ))}
        </button>
        {jobsOpen && (
          <div className="border-t border-border/60">
            {jobs.length === 0 ? (
              <p className="px-4 py-4 text-sm text-muted-foreground">{t(`${k}.jobs_empty`)}</p>
            ) : (
              <div className="max-h-64 overflow-auto">
                <table className="w-full text-left text-xs">
                  <thead className="sticky top-0 bg-card text-muted-foreground">
                    <tr className="border-b border-border/60">
                      <th className="px-4 py-2 font-medium">{t(`${k}.jobs_type`)}</th>
                      <th className="px-3 py-2 font-medium">{t(`${k}.jobs_status`)}</th>
                      <th className="px-3 py-2 font-medium">{t(`${k}.jobs_progress`)}</th>
                      <th className="px-3 py-2 font-medium">{t(`${k}.jobs_created`)}</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border/40">
                    {jobs.map((j) => (
                      <tr key={j.id}>
                        <td className="px-4 py-2">
                          <span className="font-medium text-foreground">{t(`admin_datasets.job_type.${j.type}`)}</span>
                          {j.stage && <span className="ml-1 text-muted-foreground">· {j.stage}</span>}
                          {j.error_code && (
                            <div className="mt-0.5 text-destructive" title={j.error_message || j.error_code}>
                              {apiErrorMessage(t, { code: j.error_code, message: j.error_message, status: 0 })}
                            </div>
                          )}
                        </td>
                        <td className="px-3 py-2">
                          <span className={cn("inline-flex rounded-full px-2 py-0.5 text-[11px] font-medium ring-1 ring-inset", generationStatusTone(j.status))}>
                            {t(`admin_datasets.job_status.${j.status}`)}
                          </span>
                        </td>
                        <td className="px-3 py-2 tabular-nums text-muted-foreground">
                          {j.progress_total ? `${j.progress_done ?? 0}/${j.progress_total}` : "—"}
                        </td>
                        <td className="px-3 py-2 tabular-nums text-muted-foreground">{formatDate(j.created_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        )}
      </section>

      <div className="grid gap-4 lg:grid-cols-[14rem_minmax(0,1fr)]">
        {/* Folder tree */}
        <aside className="flex min-h-0 min-w-0 max-h-[calc(100dvh-7rem)] flex-col gap-1 self-start rounded-2xl border border-border/70 bg-card p-2 lg:sticky lg:top-4">
          <div className="flex items-center gap-1 px-0.5 pb-1">
            <div className="min-w-0 flex-1">
              <Select
                size="sm"
                value={sidebarSort}
                onChange={(value) => setSidebarSort(value as FolderSort)}
                aria-label={t(`${k}.sidebar_sort`)}
                options={[
                  { value: "name", label: t(`${k}.sidebar_sort_name`) },
                  { value: "size_desc", label: t(`${k}.sidebar_sort_size`) },
                  { value: "files_desc", label: t(`${k}.sidebar_sort_files`) },
                ]}
              />
            </div>
            <button
              type="button"
              onClick={() => setSidebarCollapsed(new Set())}
              title={t(`${k}.expand_all`)}
              aria-label={t(`${k}.expand_all`)}
              className="focus-ring flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-muted-foreground hover:bg-secondary hover:text-foreground"
            >
              <ChevronDown className="h-4 w-4" aria-hidden />
            </button>
            <button
              type="button"
              onClick={() => setSidebarCollapsed(new Set(sidebarCollapsiblePaths))}
              title={t(`${k}.collapse_all`)}
              aria-label={t(`${k}.collapse_all`)}
              className="focus-ring flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-muted-foreground hover:bg-secondary hover:text-foreground"
            >
              <ChevronRight className="h-4 w-4" aria-hidden />
            </button>
          </div>
          <button
            type="button"
            onClick={() => selectFolder(null)}
            className={cn(
              "focus-ring flex shrink-0 items-center gap-2 rounded-xl px-2.5 py-2 text-left text-sm transition-colors",
              folder === null ? "bg-secondary font-medium text-foreground" : "text-muted-foreground hover:bg-secondary/50 hover:text-foreground",
            )}
          >
            <FolderOpen className="h-4 w-4 shrink-0" aria-hidden />
            <span className="min-w-0 flex-1 truncate">{t(`${k}.all_files`)}</span>
            <span className="text-[11px] tabular-nums text-muted-foreground">{allCount}</span>
          </button>
          <button
            type="button"
            onClick={() => selectFolder("")}
            className={cn(
              "focus-ring flex shrink-0 items-center gap-2 rounded-xl px-2.5 py-2 text-left text-sm transition-colors",
              folder === "" ? "bg-secondary font-medium text-foreground" : "text-muted-foreground hover:bg-secondary/50 hover:text-foreground",
            )}
          >
            <Folder className="h-4 w-4 shrink-0" aria-hidden />
            <span className="min-w-0 flex-1 truncate">{t(`${k}.root`)}</span>
            <span className="text-[11px] tabular-nums text-muted-foreground">{rootCount}</span>
          </button>
          {sidebarChildren.length > 0 && <div className="my-1 h-px shrink-0 bg-border/60" aria-hidden />}
          <div className="min-h-0 flex-1 overflow-y-auto">
            {sidebarChildren.map((node) => (
              <SidebarFolderRows
                key={node.path}
                node={node}
                sort={sidebarSort}
                collapsed={sidebarCollapsed}
                onToggleCollapse={toggleSidebarCollapse}
                selectedPath={folder}
                onSelect={(path) => selectFolder(path)}
                t={t}
              />
            ))}
          </div>
        </aside>

        {/* File list */}
        <div className="flex min-w-0 flex-col gap-3">
          <div className="flex flex-wrap items-center gap-2">
            {folderBreadcrumbs ? (
              <nav aria-label={t(`${k}.breadcrumb_aria`)} className="flex min-w-0 flex-wrap items-center gap-1 text-sm">
                <button
                  type="button"
                  onClick={() => selectFolder(null)}
                  className="focus-ring rounded-md px-1.5 py-0.5 text-muted-foreground hover:bg-secondary hover:text-foreground"
                >
                  {t(`${k}.all_files`)}
                </button>
                {folderBreadcrumbs.map((crumb, idx) => (
                  <span key={crumb.path || "root"} className="inline-flex items-center gap-1">
                    <span className="text-muted-foreground/60" aria-hidden>/</span>
                    <button
                      type="button"
                      onClick={() => selectFolder(crumb.path)}
                      className={cn(
                        "focus-ring max-w-[16rem] truncate rounded-md px-1.5 py-0.5 hover:bg-secondary",
                        idx === folderBreadcrumbs.length - 1 ? "font-medium text-foreground" : "text-muted-foreground",
                      )}
                    >
                      {crumb.label}
                    </button>
                  </span>
                ))}
              </nav>
            ) : (
              <span className="text-sm font-medium">{t(`${k}.all_files`)}</span>
            )}
            <span className="ml-auto text-xs text-muted-foreground">
              {t(`${k}.list_count`, { shown: docs?.length ?? 0, total })}
            </span>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <div className="min-w-[12rem] flex-1">
              <SearchField
                value={qInput}
                onChange={setQInput}
                placeholder={t(`${k}.search_ph`)}
                className="bg-background"
              />
            </div>
            <div className="w-48">
              <Select
                size="sm"
                value={statusFilter}
                onChange={changeStatusFilter}
                aria-label={t(`${k}.status_filter`)}
                options={STATUS_FILTER_OPTIONS.map((opt) => ({
                  value: opt.value,
                  label: t(opt.labelKey),
                }))}
              />
            </div>
            <button
              type="button"
              className={outlineBtn}
              onClick={openDuplicates}
              title={t(`${k}.duplicates_button_title`)}
            >
              <Copy className="h-3.5 w-3.5" aria-hidden />
              {t(`${k}.duplicates_button`)}
            </button>
            <button
              type="button"
              className={cn(outlineBtn, "h-9 px-2.5")}
              onClick={() => void loadDocs(false)}
              title={t(`${k}.refresh`)}
              aria-label={t(`${k}.refresh`)}
            >
              <RefreshCw className="h-3.5 w-3.5" aria-hidden />
            </button>
          </div>

          {docs !== null && total > 0 ? (
            <PaginationBar
              total={total}
              offset={offset}
              visibleCount={docs.length}
              pageSize={pageSize}
              onPage={changePage}
              onPageSize={changePageSize}
              t={t}
            />
          ) : null}

          {/* Bulk action bar */}
          {canWrite && selected.length > 0 && (
            <div className="flex flex-wrap items-center gap-2 rounded-xl border border-border bg-secondary/50 px-3 py-2 text-sm">
              <span className="font-medium">{t(`${k}.selected_count`, { count: selected.length })}</span>
              <button
                type="button"
                className={ghostBtn}
                disabled={busyAction}
                onClick={() => void runBulk("retry", selected)}
              >
                <RotateCcw className="h-3.5 w-3.5" aria-hidden />
                {t(`${k}.retry`)}
              </button>
              <button
                type="button"
                className={ghostBtn}
                disabled={busyAction}
                onClick={() => setMoveTarget({ ids: selected, folder: "" })}
              >
                <FolderInput className="h-3.5 w-3.5" aria-hidden />
                {t(`${k}.move`)}
              </button>
              <button
                type="button"
                className={cn(ghostBtn, "hover:text-destructive")}
                disabled={busyAction}
                onClick={() => setDeleteIds(selected)}
              >
                <Trash2 className="h-3.5 w-3.5" aria-hidden />
                {t(`${k}.delete`)}
              </button>
              <button type="button" className={cn(ghostBtn, "ml-auto")} onClick={() => setSelected([])}>
                {t(`${k}.clear_selection`)}
              </button>
            </div>
          )}

          {error && (
            <p className="rounded-xl border border-destructive/30 bg-destructive/10 px-3.5 py-2.5 text-sm text-destructive" role="alert">
              {error}
            </p>
          )}

          {/* File table */}
          <div className="overflow-x-auto rounded-2xl border border-border/70 bg-card">
            {docs === null ? (
              <div className="flex items-center justify-center gap-2 py-12 text-sm text-muted-foreground" role="status">
                <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
                {t("admin_datasets.loading")}
              </div>
            ) : docs.length === 0 ? (
              <p className="px-4 py-12 text-center text-sm text-muted-foreground">
                {folder === null && !q && !statusFilter ? t(`${k}.empty`) : t(`${k}.empty_filter`)}
              </p>
            ) : (
              <table className="w-full text-left text-sm">
                <thead>
                  <tr className="border-b border-border/60 text-xs font-medium uppercase tracking-wider text-muted-foreground">
                    {canWrite && (
                      <th className="w-10 px-3 py-3" scope="col">
                        <input
                          type="checkbox"
                          checked={allVisibleSelected}
                          onChange={toggleAll}
                          aria-label={t(`${k}.select_all`)}
                          className="h-4 w-4 accent-foreground"
                        />
                      </th>
                    )}
                    <SortHeader label={t(`${k}.col_file`)} column="name" sort={sort} order={order} onSort={toggleSort} />
                    <SortHeader label={t(`${k}.col_folder`)} column="folder" sort={sort} order={order} onSort={toggleSort} />
                    <SortHeader label={t(`${k}.col_size`)} column="size" sort={sort} order={order} onSort={toggleSort} />
                    <SortHeader label={t(`${k}.col_status`)} column="status" sort={sort} order={order} onSort={toggleSort} />
                    <SortHeader label={t(`${k}.col_pages`)} column="pages" sort={sort} order={order} onSort={toggleSort} />
                    <SortHeader label={t(`${k}.col_uploaded`)} column="uploaded" sort={sort} order={order} onSort={toggleSort} />
                    <th
                      className="sticky right-0 z-20 border-l border-border/60 bg-card px-3 py-3 text-right"
                      scope="col"
                    >
                      <span className="sr-only">{t(`${k}.col_actions`)}</span>
                    </th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border/40">
                  {docs.map((d) => {
                    const checked = selected.includes(d.id);
                    const totalPages = d.page_count ?? d.pages_total ?? null;
                    const pagesText =
                      totalPages !== null
                        ? t(`${k}.pages_progress`, { done: d.pages_done ?? 0, total: totalPages })
                        : "—";
                    const errText = d.error_code
                      ? apiErrorMessage(t, { code: d.error_code, message: d.error_message || "", status: 0 })
                      : d.error_message || null;
                    return (
                      <tr key={d.id} className={cn("align-top", checked && "bg-secondary/30")}>
                        {canWrite && (
                          <td className="px-3 py-3">
                            <input
                              type="checkbox"
                              checked={checked}
                              onChange={() => toggleSelected(d.id)}
                              aria-label={d.original_name}
                              className="mt-0.5 h-4 w-4 accent-foreground"
                            />
                          </td>
                        )}
                        <td className="min-w-[11rem] px-2 py-3">
                          <div className="flex items-start gap-2">
                            <FileText className="mt-0.5 h-4 w-4 shrink-0 text-muted-foreground" aria-hidden />
                            <div className="min-w-0">
                              <p className="break-words font-medium text-foreground" title={displayPath(d)}>
                                {d.original_name}
                              </p>
                              <p className="mt-0.5 break-words text-xs text-muted-foreground">
                                {d.version > 1 ? `v${d.version}` : (d.mime || "")}
                              </p>
                              {errText && (
                                <p className="mt-1 break-words text-xs text-destructive" title={d.error_message || d.error_code || undefined}>
                                  {errText}
                                </p>
                              )}
                              {d.warning && (
                                <p className="mt-1 break-words text-xs text-warning">{d.warning}</p>
                              )}
                            </div>
                          </div>
                        </td>
                        <td className="max-w-[12rem] px-3 py-3 text-xs text-muted-foreground">
                          <span className="block truncate" title={d.folder_path || t(`${k}.root`)}>
                            {d.folder_path ? d.folder_path : t(`${k}.root`)}
                          </span>
                        </td>
                        <td className="whitespace-nowrap px-3 py-3 text-xs tabular-nums text-muted-foreground">
                          {formatBytes(d.size_bytes)}
                        </td>
                        <td className="px-3 py-3">
                          <span
                            className={cn(
                              "inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 text-[11px] font-medium ring-1 ring-inset",
                              docStatusTone(d.status),
                            )}
                          >
                            {(d.status === "parsing" || d.status === "indexing" || d.status === "queued") && (
                              <Loader2 className="h-3 w-3 animate-spin" aria-hidden />
                            )}
                            {t(`admin_datasets.doc_status.${d.status}`)}
                          </span>
                        </td>
                        <td className="whitespace-nowrap px-3 py-3 text-xs tabular-nums text-muted-foreground">
                          {pagesText}
                          {d.pages_failed ? ` · ${t(`${k}.pages_failed`, { count: d.pages_failed })}` : ""}
                        </td>
                        <td className="whitespace-nowrap px-3 py-3 text-xs tabular-nums text-muted-foreground">
                          {d.uploaded_at ? formatDate(d.uploaded_at) : "—"}
                        </td>
                        <td className="sticky right-0 z-10 border-l border-border/60 bg-card px-3 py-3">
                          <div className="flex items-center justify-end gap-0.5">
                            <button
                              type="button"
                              className={ghostBtn}
                              onClick={() => setPreviewDoc(d)}
                              title={t(`${k}.preview`)}
                              aria-label={t(`${k}.preview`)}
                            >
                              <Eye className="h-4 w-4" aria-hidden />
                            </button>
                            <button
                              type="button"
                              className={ghostBtn}
                              onClick={() => void download(d)}
                              title={t(`${k}.download`)}
                              aria-label={t(`${k}.download`)}
                            >
                              <Download className="h-4 w-4" aria-hidden />
                            </button>
                            {canWrite && (
                              <>
                                {(d.status === "failed" || d.status === "partial") && (
                                  <button
                                    type="button"
                                    className={ghostBtn}
                                    disabled={busyAction}
                                    onClick={() => void runBulk("retry", [d.id])}
                                    title={t(`${k}.retry`)}
                                    aria-label={t(`${k}.retry`)}
                                  >
                                    <RotateCcw className="h-4 w-4" aria-hidden />
                                  </button>
                                )}
                                <button
                                  type="button"
                                  className={ghostBtn}
                                  disabled={busyAction}
                                  onClick={() => setMoveTarget({ ids: [d.id], folder: d.folder_path || "" })}
                                  title={t(`${k}.move`)}
                                  aria-label={t(`${k}.move`)}
                                >
                                  <FolderInput className="h-4 w-4" aria-hidden />
                                </button>
                                <button
                                  type="button"
                                  className={cn(ghostBtn, "hover:text-destructive")}
                                  disabled={busyAction}
                                  onClick={() => setDeleteIds([d.id])}
                                  title={t(`${k}.delete`)}
                                  aria-label={t(`${k}.delete`)}
                                >
                                  <Trash2 className="h-4 w-4" aria-hidden />
                                </button>
                              </>
                            )}
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            )}
          </div>
          {docs !== null && total > 0 ? (
            <PaginationBar
              total={total}
              offset={offset}
              visibleCount={docs.length}
              pageSize={pageSize}
              onPage={changePage}
              onPageSize={changePageSize}
              t={t}
            />
          ) : null}
        </div>
      </div>

      {duplicatesOpen ? (
        <Dialog
          title={t(`${k}.duplicates_title`)}
          description={t(`${k}.duplicates_description`)}
          closeLabel={t(`${k}.cancel`)}
          onClose={() => setDuplicatesOpen(false)}
          className="max-w-3xl"
          fill
          icon={<Copy className="h-4 w-4" aria-hidden />}
        >
          <div className="flex min-h-0 flex-1 flex-col gap-3">
            {duplicatesLoading ? (
              <div className="flex min-h-0 flex-1 items-center justify-center gap-2 text-sm text-muted-foreground" role="status">
                <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
                {t(`${k}.duplicates_loading`)}
              </div>
            ) : duplicatesError ? (
              <div className="flex min-h-0 flex-1 flex-col items-center justify-center gap-3 text-center text-sm text-destructive" role="alert">
                <p>{t(`${k}.duplicates_load_error`, { error: duplicatesError })}</p>
                <button type="button" className={outlineBtn} onClick={() => void loadDuplicates()}>
                  <RefreshCw className="h-3.5 w-3.5" aria-hidden />
                  {t(`${k}.retry`)}
                </button>
              </div>
            ) : !duplicateGroups || duplicateGroups.length === 0 ? (
              <div className="flex min-h-0 flex-1 flex-col items-center justify-center gap-2 px-4 text-center text-sm text-muted-foreground">
                <CheckCircle2 className="h-6 w-6 text-success" aria-hidden />
                <p>{t(`${k}.duplicates_empty`)}</p>
              </div>
            ) : (
              <>
                <div className="min-h-0 flex-1 space-y-3 overflow-y-auto pr-1">
                  {duplicateGroups.map((group, groupIdx) => (
                    <section key={`${group.reason}-${groupIdx}`} className="rounded-2xl border border-border/70 bg-background/40">
                      <header className="flex flex-wrap items-center gap-2 border-b border-border/50 px-3 py-2 text-xs">
                        <span
                          className={cn(
                            "inline-flex items-center gap-1 rounded-full px-2 py-0.5 font-medium ring-1 ring-inset",
                            group.reason === "same_content"
                              ? "bg-warning/10 text-warning ring-warning/30"
                              : "bg-secondary text-muted-foreground ring-border",
                          )}
                        >
                          {group.reason === "same_content"
                            ? t(`${k}.duplicates_reason_same_content`)
                            : t(`${k}.duplicates_reason_similar`)}
                        </span>
                        <span className="tabular-nums text-muted-foreground">
                          {t(`${k}.folder_select_count`, {
                            files: group.count,
                            size: formatBytes(group.bytes),
                          })}
                        </span>
                      </header>
                      <ul className="divide-y divide-border/40">
                        {group.members.map((member) => {
                          const discard = discardIds.has(member.id);
                          return (
                            <li key={member.id} className="flex flex-wrap items-center gap-2 px-3 py-2">
                              <div className="min-w-0 flex-1">
                                <p className="truncate text-sm font-medium" title={displayPath(member)}>
                                  {member.original_name}
                                </p>
                                <p className="truncate text-xs text-muted-foreground">
                                  {member.folder_path ? member.folder_path : t(`${k}.root`)}
                                  {member.version > 1 ? ` · v${member.version}` : ""}
                                  {` · ${formatBytes(member.size_bytes)}`}
                                  {member.uploaded_at ? ` · ${formatDate(member.uploaded_at)}` : ""}
                                </p>
                              </div>
                              <div className="inline-flex shrink-0 overflow-hidden rounded-lg border border-border text-xs">
                                <button
                                  type="button"
                                  onClick={() => setDuplicateDisposition(member.id, "keep")}
                                  aria-pressed={!discard}
                                  className={cn(
                                    "focus-ring px-2.5 py-1.5 font-medium transition-colors",
                                    !discard ? "bg-success/15 text-success" : "text-muted-foreground hover:bg-secondary",
                                  )}
                                >
                                  {t(`${k}.duplicates_keep`)}
                                </button>
                                <button
                                  type="button"
                                  onClick={() => setDuplicateDisposition(member.id, "discard")}
                                  aria-pressed={discard}
                                  className={cn(
                                    "focus-ring border-l border-border px-2.5 py-1.5 font-medium transition-colors",
                                    discard ? "bg-destructive/15 text-destructive" : "text-muted-foreground hover:bg-secondary",
                                  )}
                                >
                                  {t(`${k}.duplicates_discard`)}
                                </button>
                              </div>
                            </li>
                          );
                        })}
                      </ul>
                    </section>
                  ))}
                </div>
                <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-t border-border/60 pt-3 text-xs text-muted-foreground">
                  <span className="tabular-nums">
                    {t(`${k}.duplicates_summary`, {
                      groups: duplicateGroups.length,
                      files: duplicateMemberCount,
                      discard: duplicateDiscardIds.length,
                      size: formatBytes(duplicateDiscardBytes),
                    })}
                  </span>
                  <div className="flex items-center gap-2">
                    <button type="button" className={outlineBtn} onClick={() => setDuplicatesOpen(false)}>
                      {t(`${k}.cancel`)}
                    </button>
                    <button
                      type="button"
                      className={dangerBtn}
                      disabled={duplicateDiscardIds.length === 0 || busyAction}
                      onClick={() => void deleteDuplicates()}
                    >
                      {busyAction ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />
                      ) : (
                        <Trash2 className="h-3.5 w-3.5" aria-hidden />
                      )}
                      {t(`${k}.duplicates_delete`, { count: duplicateDiscardIds.length })}
                    </button>
                  </div>
                </div>
              </>
            )}
          </div>
        </Dialog>
      ) : null}

      {folderPicker ? (
        <FolderUploadPickerDialog
          entries={folderPicker.entries}
          baseFolder={folderPicker.targetFolder}
          limits={limits}
          usage={usage}
          onCancel={() => setFolderPicker(null)}
          onConfirm={(selectedEntries) => {
            const picker = folderPicker;
            setFolderPicker(null);
            if (picker) void uploadEntries(selectedEntries);
          }}
        />
      ) : null}

      {previewDoc && (
        <DatasetPagesDialog datasetId={datasetId} doc={previewDoc} onClose={() => setPreviewDoc(null)} />
      )}

      {/* Delete documents confirmation */}
      {deleteIds && (
        <Dialog
          title={t(`${k}.delete_title`)}
          closeLabel={t(`${k}.cancel`)}
          onClose={() => setDeleteIds(null)}
        >
          <div className="flex flex-col gap-4">
            <p className="text-sm text-muted-foreground">
              {deleteIds.length === 1
                ? t(`${k}.delete_body_one`, {
                    name: docs?.find((d) => d.id === deleteIds[0])?.original_name || "",
                  })
                : t(`${k}.delete_body_many`, { count: deleteIds.length })}
            </p>
            <div className="flex justify-end gap-2">
              <button type="button" className={ghostBtn} onClick={() => setDeleteIds(null)}>
                {t(`${k}.cancel`)}
              </button>
              <button
                type="button"
                className={dangerBtn}
                disabled={busyAction}
                onClick={() => void runBulk("delete", deleteIds)}
              >
                {busyAction ? <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden /> : <Trash2 className="h-3.5 w-3.5" aria-hidden />}
                {t(`${k}.delete`)}
              </button>
            </div>
          </div>
        </Dialog>
      )}

      {/* Move documents dialog */}
      {moveTarget && (
        <Dialog
          title={t(`${k}.move_title`)}
          closeLabel={t(`${k}.cancel`)}
          onClose={() => setMoveTarget(null)}
        >
          <form
            className="flex flex-col gap-4"
            onSubmit={(e) => {
              e.preventDefault();
              void runBulk("move", moveTarget.ids, cleanFolder(moveTarget.folder));
            }}
          >
            <p className="text-sm text-muted-foreground">
              {t(`${k}.move_hint`, { count: moveTarget.ids.length })}
            </p>
            <label className="flex flex-col gap-1.5">
              <span className="text-sm font-medium">{t(`${k}.move_folder`)}</span>
              <input
                autoFocus
                value={moveTarget.folder}
                onChange={(e) => setMoveTarget({ ...moveTarget, folder: e.target.value })}
                placeholder={t(`${k}.move_placeholder`)}
                className={inputCls}
              />
            </label>
            <div className="flex justify-end gap-2">
              <button type="button" className={ghostBtn} onClick={() => setMoveTarget(null)}>
                {t(`${k}.cancel`)}
              </button>
              <button type="submit" className={outlineBtn} disabled={busyAction}>
                {busyAction ? <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden /> : <FolderInput className="h-3.5 w-3.5" aria-hidden />}
                {t(`${k}.move_confirm`)}
              </button>
            </div>
          </form>
        </Dialog>
      )}
    </div>
  );
}
