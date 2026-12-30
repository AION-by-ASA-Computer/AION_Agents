"use client";

import React, { useState } from "react";
import { cn } from "@/lib/cn";
import {
  LucideIcon,
  File,
  FileCode,
  FileSpreadsheet,
  FileText,
  FileImage,
  FileVideo,
  FileAudio,
  FileArchive,
  DownloadIcon,
  Folder,
  FolderOpen,
  ChevronRight,
  ChevronDown,
  RefreshCw,
} from "lucide-react";
import { useT } from "@/lib/i18n/use-t";
import { StreamingContentPreview } from "@/components/dock/StreamingContentPreview";
import { filterUserVisibleSessionFiles, sessionFileKind } from "@/lib/session-file-paths";
import {
  sessionDownloadUrl,
  type SessionFileRow,
  type ToolLedgerEntry,
} from "@/lib/api/aion";

export type DockArtifactItem = {
  key: string;
  id: string;
  title: string;
  language: string;
  typeLabel: string;
  savedPath?: string;
  downloadUrl?: string;
  execution?: string;
  source: "history" | "live";
  order: number;
  /** In-progress SSE buffer (not yet saved to workspace). */
  buffer?: string;
  streaming?: boolean;
};

interface IconConfig {
  icon: LucideIcon;
  bgClass: string;
  iconClass: string;
}

export function getFileIconConfig(item: {
  title?: string;
  savedPath?: string;
  language?: string;
  typeLabel?: string;
}): IconConfig {
  const path = (item.savedPath || "").toLowerCase();
  const title = (item.title || "").toLowerCase();
  const lang = (item.language || "").toLowerCase();
  const typeLabel = (item.typeLabel || "").toLowerCase();

  const pdfExtensions = [".pdf"];
  const wordExtensions = [".doc", ".docx", ".odt", ".rtf"];
  const excelExtensions = [".xls", ".xlsx", ".csv", ".ods", ".tsv"];
  const imageExtensions = [".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp"];
  const videoExtensions = [".mp4", ".mov", ".avi", ".mkv", ".webm"];
  const audioExtensions = [".mp3", ".wav", ".ogg", ".m4a", ".flac"];
  const archiveExtensions = [".zip", ".rar", ".tar", ".gz", ".7z", ".tgz"];

  const codeLanguages = [
    "tsx", "typescript", "jsx", "javascript", "python", "json", "markdown", "html", "css",
    "yaml", "yml", "bash", "sh", "sql", "rust", "go", "cpp", "c", "java", "php", "ruby",
    "shell", "powershell", "xml"
  ];
  const codeExtensions = [
    ".tsx", ".ts", ".jsx", ".js", ".py", ".json", ".md", ".html", ".css",
    ".yaml", ".yml", ".sh", ".sql", ".rs", ".go", ".cpp", ".h", ".java", ".php", ".rb",
    ".xml", ".toml", ".ini", ".conf"
  ];

  // PDF
  if (
    pdfExtensions.some(ext => path.endsWith(ext) || title.endsWith(ext)) ||
    typeLabel.includes("pdf") ||
    lang === "pdf"
  ) {
    return {
      icon: FileText,
      bgClass: "bg-rose-500/10 border border-rose-500/20",
      iconClass: "text-rose-400",
    };
  }

  // Word
  if (
    wordExtensions.some(ext => path.endsWith(ext) || title.endsWith(ext)) ||
    typeLabel.includes("word") ||
    typeLabel.includes("docx") ||
    typeLabel.includes("msword")
  ) {
    return {
      icon: FileText,
      bgClass: "bg-blue-500/10 border border-blue-500/20",
      iconClass: "text-blue-400",
    };
  }

  // Excel / Spreadsheet
  if (
    excelExtensions.some(ext => path.endsWith(ext) || title.endsWith(ext)) ||
    typeLabel.includes("excel") ||
    typeLabel.includes("spreadsheet") ||
    typeLabel.includes("csv") ||
    typeLabel.includes("sheet") ||
    lang === "csv"
  ) {
    return {
      icon: FileSpreadsheet,
      bgClass: "bg-emerald-500/10 border border-emerald-500/20",
      iconClass: "text-emerald-400",
    };
  }

  // Images
  if (
    imageExtensions.some(ext => path.endsWith(ext) || title.endsWith(ext)) ||
    typeLabel.startsWith("image/") ||
    typeLabel.includes("image")
  ) {
    return {
      icon: FileImage,
      bgClass: "bg-violet-500/10 border border-violet-500/20",
      iconClass: "text-violet-400",
    };
  }

  // Video
  if (
    videoExtensions.some(ext => path.endsWith(ext) || title.endsWith(ext)) ||
    typeLabel.startsWith("video/") ||
    typeLabel.includes("video")
  ) {
    return {
      icon: FileVideo,
      bgClass: "bg-fuchsia-500/10 border border-fuchsia-500/20",
      iconClass: "text-fuchsia-400",
    };
  }

  // Audio
  if (
    audioExtensions.some(ext => path.endsWith(ext) || title.endsWith(ext)) ||
    typeLabel.startsWith("audio/") ||
    typeLabel.includes("audio")
  ) {
    return {
      icon: FileAudio,
      bgClass: "bg-cyan-500/10 border border-cyan-500/20",
      iconClass: "text-cyan-400",
    };
  }

  // Archives
  if (
    archiveExtensions.some(ext => path.endsWith(ext) || title.endsWith(ext)) ||
    typeLabel.includes("zip") ||
    typeLabel.includes("archive") ||
    typeLabel.includes("compressed")
  ) {
    return {
      icon: FileArchive,
      bgClass: "bg-amber-500/10 border border-amber-500/20",
      iconClass: "text-amber-400",
    };
  }

  // Generic Code
  if (
    codeLanguages.includes(lang) ||
    codeExtensions.some(ext => path.endsWith(ext) || title.endsWith(ext)) ||
    typeLabel.includes("code") ||
    (lang !== "text" && lang !== "" && !lang.includes("artifact"))
  ) {
    return {
      icon: FileCode,
      bgClass: "bg-indigo-500/10 border border-indigo-500/20",
      iconClass: "text-indigo-400",
    };
  }

  // Default
  return {
    icon: File,
    bgClass: "bg-slate-500/10 border border-slate-500/20",
    iconClass: "text-slate-400",
  };
}

export function ArtifactsPanel({
  items,
  sessionFiles = [],
  toolLedgerEntries = [],
  loadingFiles = false,
  onRefreshFiles,
  conversationId,
  token,
  projectSection,
  agentSection,
}: {
  items: DockArtifactItem[];
  sessionFiles?: SessionFileRow[];
  toolLedgerEntries?: ToolLedgerEntry[];
  loadingFiles?: boolean;
  onRefreshFiles?: () => void;
  conversationId?: string;
  token?: string | null;
  /**
   * Rendered right under "File di sessione": in a project chat the
   * "File di progetto" section (`ProjectFilesSection`, `DocumentsSection`
   * dock variant with folders/upload/conflict/preview), otherwise nothing.
   */
  projectSection?: React.ReactNode;
  /**
   * Read-only files of the chat's agent (`AgentFilesSection`, searchable,
   * download gated by `users_can_download`), rendered after the project files;
   * it renders nothing when the agent has no linked files.
   */
  agentSection?: React.ReactNode;
}) {
  const t = useT();

  const [expandedFolders, setExpandedFolders] = useState<Record<string, boolean>>({});
  const toggleFolder = (folder: string, currentExpanded: boolean) => {
    setExpandedFolders((prev) => ({
      ...prev,
      [folder]: !currentExpanded,
    }));
  };

  // Filtra i file relativi agli "execution_plan"
  const filteredItems = items.filter((item) => {
    const title = (item.title || "").toLowerCase();
    const savedPath = (item.savedPath || "").toLowerCase();
    const typeLabel = (item.typeLabel || "").toLowerCase();
    const lang = (item.language || "").toLowerCase();

    const isExecutionPlan =
      title.includes("execution_plan") ||
      savedPath.includes("execution_plan") ||
      typeLabel === "plan" ||
      lang === "plan";
    const isPiiReview =
      typeLabel === "pii_review" || /(^|\/)pii_review\b/.test(savedPath);

    return !isExecutionPlan && !isPiiReview;
  });

  const handleItemClick = (itemId: string) => {
    const element = document.getElementById(`artifact-${itemId}`);
    if (element) {
      // 1. Scroll the element into center view smoothly
      element.scrollIntoView({ behavior: "smooth", block: "center" });

      // 2. Add visual highlight pulse effect
      element.classList.add("ring-2", "ring-primary", "scale-[1.01]", "transition-all", "duration-300");
      setTimeout(() => {
        element.classList.remove("ring-2", "ring-primary", "scale-[1.01]");
      }, 2000);

      // 3. Open the details accordion if closed
      const summary = element.querySelector("summary");
      if (summary && element instanceof HTMLDetailsElement && !element.open) {
        summary.click();
      }
    }
  };

  const visibleSessionFiles = filterUserVisibleSessionFiles(sessionFiles);

  const rootFiles = visibleSessionFiles.filter((f) => {
    const rel = f.relative_path || "";
    return !rel.includes("/");
  });
  const uploadsFiles = visibleSessionFiles.filter((f) => f.relative_path?.startsWith("uploads/"));
  // What the agent wrote (workspace/ on disk) is split by file type: results
  // for the user ("Output": Word, Excel, PDF, images…) and the code that made
  // them ("Script": .py, .js, .json…), see `sessionFileKind`. The extracted
  // text (derived/) is not shown: it is the agent's reading material, not a
  // file the user needs.
  const agentFiles = sessionFiles.filter((f) => f.relative_path?.startsWith("workspace/"));
  const outputFiles = agentFiles.filter((f) => sessionFileKind(f.relative_path || f.name) === "output");
  const scriptFiles = agentFiles.filter((f) => sessionFileKind(f.relative_path || f.name) === "script");

  /**
   * One collapsible session folder. Every folder but the root carries a
   * one-line description of what it holds (`artifacts.<key>_hint`), so the
   * user does not have to guess what each folder holds.
   * `extra` (with `extraCount` rows) is rendered after the files: the
   * "Script" folder adds the artifacts that have no listed file yet.
   */
  const renderFolder = (
    folderKey: "root" | "uploads" | "output" | "workspace",
    files: SessionFileRow[],
    extra?: React.ReactNode,
    extraCount = 0,
  ) => {
    const hasExtra = Boolean(extra);
    const isExpanded =
      expandedFolders[folderKey] !== undefined
        ? expandedFolders[folderKey]
        : files.length > 0 || hasExtra;
    const folderTitle = t(`artifacts.${folderKey}`);
    const folderHint = folderKey === "root" ? "" : t(`artifacts.${folderKey}_hint`);
    
    // Custom theme colors for folders
    const themeColors = {
      root: {
        bg: "bg-emerald-500/10 hover:bg-emerald-500/15 border-emerald-500/20",
        text: "text-emerald-500 dark:text-emerald-400",
        folderBg: "bg-emerald-500/10 dark:bg-emerald-500/20",
        border: "border-emerald-500/30",
      },
      uploads: {
        bg: "bg-amber-500/10 hover:bg-amber-500/15 border-amber-500/20",
        text: "text-amber-500 dark:text-amber-400",
        folderBg: "bg-amber-500/10 dark:bg-amber-500/20",
        border: "border-amber-500/30",
      },
      output: {
        bg: "bg-sky-500/10 hover:bg-sky-500/15 border-sky-500/20",
        text: "text-sky-500 dark:text-sky-400",
        folderBg: "bg-sky-500/10 dark:bg-sky-500/20",
        border: "border-sky-500/30",
      },
      workspace: {
        bg: "bg-violet-500/10 hover:bg-violet-500/15 border-violet-500/20",
        text: "text-violet-500 dark:text-violet-400",
        folderBg: "bg-violet-500/10 dark:bg-violet-500/20",
        border: "border-violet-500/30",
      },
    }[folderKey];

    return (
      <div className="border border-border/50 dark:border-white/10 rounded-xl bg-card/40 dark:bg-zinc-900/40 overflow-hidden transition-all duration-200 shadow-2xs">
        {/* Folder Header Row */}
        <button
          type="button"
          onClick={() => toggleFolder(folderKey, isExpanded)}
          className="w-full flex items-center justify-between px-3 py-2 text-xs font-semibold text-foreground hover:bg-muted/40 transition-colors select-none cursor-pointer"
        >
          <div className="flex min-w-0 items-center gap-2">
            {isExpanded ? <ChevronDown size={14} className="shrink-0 text-muted-foreground/75" /> : <ChevronRight size={14} className="shrink-0 text-muted-foreground/75" />}
            <div className={cn("p-1 rounded flex shrink-0 items-center justify-center border", themeColors.folderBg, themeColors.border)}>
              {folderKey === "workspace" ? (
                <FileCode size={13} className={themeColors.text} />
              ) : isExpanded ? (
                <FolderOpen size={13} className={themeColors.text} />
              ) : (
                <Folder size={13} className={themeColors.text} />
              )}
            </div>
            <div className="min-w-0 text-left">
              <span className="block truncate">{folderTitle}</span>
              {folderHint ? (
                <span className="block truncate text-[0.786em] font-normal text-muted-foreground/60" title={folderHint}>
                  {folderHint}
                </span>
              ) : null}
            </div>
          </div>
          <span className="text-[0.714em] bg-muted/65 text-muted-foreground px-1.5 py-0.5 rounded-full border border-border/30">
            {files.length + extraCount}
          </span>
        </button>

        {/* Expanded Content */}
        {isExpanded && (
          <div className="border-t border-border/35 bg-card/10 p-2 space-y-1 animate-in fade-in-50 duration-150">
            {files.length === 0 && !hasExtra ? (
              <p className="text-[0.786em] text-muted-foreground/50 italic py-2 px-3 pl-8 select-none">
                {t("artifacts.empty_folder") || "Nessun file presente."}
              </p>
            ) : (
              files.map((file, idx) => {
                const relPath = file.relative_path || "";
                const displayName = file.name || relPath.split("/").pop() || "file";
                const downloadUrl = conversationId ? sessionDownloadUrl(conversationId, relPath, token) : undefined;
                const iconConfig = getFileIconConfig({
                  title: displayName,
                  savedPath: relPath,
                  language: file.mime || "",
                  typeLabel: file.mime || "file",
                });

                // A file the agent wrote in this chat: clicking it scrolls to its
                // artifact in the conversation (the artifact has no row of its own).
                const artifact = artifactByPath.get(normPath(relPath));

                return (
                  <div
                    key={idx}
                    role={artifact ? "button" : undefined}
                    tabIndex={artifact ? 0 : undefined}
                    onClick={artifact ? () => handleItemClick(artifact.id) : undefined}
                    onKeyDown={
                      artifact
                        ? (e) => {
                            if (e.key === "Enter") handleItemClick(artifact.id);
                          }
                        : undefined
                    }
                    className={cn(
                      "group relative flex items-center justify-between rounded-md px-2.5 py-1.5 text-xs text-muted-foreground hover:bg-card/65 hover:text-foreground transition-all duration-150 pl-8",
                      artifact && "cursor-pointer",
                    )}
                  >
                    <div className="flex items-center gap-2.5 min-w-0 flex-1">
                      <div className={cn("p-1 rounded shrink-0 flex items-center justify-center", iconConfig.bgClass)}>
                        <iconConfig.icon size={13} className={iconConfig.iconClass} />
                      </div>
                      <div className="min-w-0 flex-1 flex items-center justify-between gap-2 pr-2">
                        <span className="truncate text-xs font-medium text-foreground/85 group-hover:text-foreground">
                          {displayName}
                        </span>
                        {file.size_bytes !== undefined && (
                          <span className="shrink-0 text-[0.714em] text-muted-foreground/50">
                            {formatBytes(file.size_bytes)}
                          </span>
                        )}
                      </div>
                    </div>

                    {downloadUrl ? (
                      <a
                        href={downloadUrl}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="focus-ring opacity-0 group-hover:opacity-100 transition-opacity p-1 rounded hover:bg-muted text-muted-foreground hover:text-foreground shrink-0"
                        onClick={(e) => e.stopPropagation()}
                      >
                        <DownloadIcon size={13} />
                      </a>
                    ) : null}
                  </div>
                );
              })
            )}
            {extra}
          </div>
        )}
      </div>
    );
  };

  // Artifacts (files the agent wrote / edited with its tools, live while
  // streaming) are merged into the "Script" folder as plain rows: no separate
  // "history" list. One that matches a file already listed (same path) is not
  // repeated: that file row becomes clickable instead and scrolls to the
  // artifact in the chat. Only artifacts without a listed file (still being
  // written, in memory, not saved yet) get a row of their own, one per path.
  const normPath = (p?: string) => (p || "").replace(/\\/g, "/").replace(/^\/+/, "").trim().toLowerCase();
  const listedPaths = new Set(visibleSessionFiles.concat(agentFiles).map((f) => normPath(f.relative_path)));
  const artifactByPath = new Map<string, DockArtifactItem>();
  for (const item of filteredItems) {
    const key = normPath(item.savedPath);
    const prev = key ? artifactByPath.get(key) : undefined;
    if (key && (!prev || item.order >= prev.order)) artifactByPath.set(key, item);
  }
  const extraArtifacts: DockArtifactItem[] = [];
  const seenExtra = new Set<string>();
  for (const item of filteredItems) {
    const key = normPath(item.savedPath);
    if (!item.streaming && key && listedPaths.has(key)) continue;
    // Several edits of the same unsaved file: keep the latest one only.
    if (key && !item.streaming) {
      if (seenExtra.has(key)) continue;
      seenExtra.add(key);
      const latest = artifactByPath.get(key);
      if (latest && latest !== item && !latest.streaming) continue;
    }
    extraArtifacts.push(item);
  }

  /** Rows of the artifacts with no listed file, styled like the file rows. */
  const artifactRows =
    extraArtifacts.length > 0 ? (
      <>
        {extraArtifacts.map((item) => {
          const iconConfig = getFileIconConfig(item);
          const name = item.savedPath?.split("/").pop() || item.title;
          return (
            <div key={item.key}>
              <div
                role="button"
                tabIndex={0}
                onClick={() => handleItemClick(item.id)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") handleItemClick(item.id);
                }}
                className="group relative flex cursor-pointer items-center justify-between rounded-md px-2.5 py-1.5 pl-8 text-xs text-muted-foreground transition-all duration-150 hover:bg-card/65 hover:text-foreground"
                title={item.savedPath || item.title}
              >
                <div className="flex min-w-0 flex-1 items-center gap-2.5">
                  <div className={cn("flex shrink-0 items-center justify-center rounded p-1", iconConfig.bgClass)}>
                    <iconConfig.icon size={13} className={iconConfig.iconClass} />
                  </div>
                  <div className="flex min-w-0 flex-1 items-center justify-between gap-2 pr-2">
                    <span className="truncate text-xs font-medium text-foreground/85 group-hover:text-foreground">
                      {name}
                    </span>
                    <span className="shrink-0 text-[0.714em] text-muted-foreground/50">
                      {item.streaming ? t("artifacts.source.live") : item.downloadUrl ? "" : t("artifacts.in_memory")}
                    </span>
                  </div>
                </div>
                {item.downloadUrl ? (
                  <a
                    href={item.downloadUrl}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="focus-ring shrink-0 rounded p-1 text-muted-foreground opacity-0 transition-opacity hover:bg-muted hover:text-foreground group-hover:opacity-100"
                    onClick={(e) => e.stopPropagation()}
                    aria-label={t("artifacts.download")}
                  >
                    <DownloadIcon size={13} />
                  </a>
                ) : null}
              </div>
              {item.streaming ? (
                <div className="ml-8 mt-1 overflow-hidden rounded-lg border border-border/60">
                  <StreamingContentPreview title={item.title} content={item.buffer || ""} streaming kind="artifact" />
                </div>
              ) : null}
            </div>
          );
        })}
      </>
    ) : null;

  return (
    <div className="space-y-4 p-3">
      {/* Session Files Section */}
      <div className="space-y-2">
        <div className="flex items-center justify-between px-1 py-1 border-b border-border/15 pb-2 mb-3">
          <h3 className="text-[0.786em] font-bold uppercase tracking-wider text-muted-foreground/60 flex items-center gap-1.5 select-none">
            <Folder size={12} />
            {t("artifacts.session_files")}
          </h3>
          {onRefreshFiles && (
            <button
              type="button"
              onClick={onRefreshFiles}
              className="flex items-center gap-1 px-1.5 py-0.5 rounded text-[0.714em] text-muted-foreground/60 hover:text-foreground hover:bg-muted/50 transition-all select-none"
              title={t("artifacts.refresh")}
            >
              <RefreshCw size={10} className={cn(loadingFiles && "animate-spin")} />
              {t("artifacts.refresh")}
            </button>
          )}
        </div>
        
        <div className="space-y-2.5">
          {/* What the user attached, what the agent produced for them, then
              the code it wrote to produce it (with the artifact history). */}
          {rootFiles.length > 0 && renderFolder("root", rootFiles)}
          {renderFolder("uploads", uploadsFiles)}
          {renderFolder("output", outputFiles)}
          {renderFolder("workspace", scriptFiles, artifactRows, extraArtifacts.length)}
        </div>
      </div>

      {/* Project files (project chats only) */}
      {projectSection ? <div className="mt-6">{projectSection}</div> : null}

      {/* Agent knowledge documents (self-hiding when there are none) */}
      {agentSection}

    </div>
  );
}

function formatBytes(bytes?: number): string {
  if (bytes === undefined || bytes === null || isNaN(bytes)) return "";
  if (bytes === 0) return "0 B";
  const k = 1024;
  const sizes = ["B", "KB", "MB", "GB"];
  const i = Math.floor(Math.log(bytes) / Math.log(k));
  return parseFloat((bytes / Math.pow(k, i)).toFixed(1)) + " " + sizes[i];
}
