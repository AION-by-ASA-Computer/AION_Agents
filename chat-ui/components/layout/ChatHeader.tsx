"use client";

import { FileDown, PanelLeft, PanelRight, Settings2 } from "lucide-react";
import Link from "next/link";
import { useCallback, useState, useRef, useEffect, type ReactNode } from "react";
import { ExportChatDialog } from "@/components/chat/ExportChatDialog";
import { HeaderButton } from "@/components/layout/HeaderButton";
import { CapabilitiesChip, type UsedTool } from "@/components/layout/CapabilitiesChip";
import type { SkillStatus } from "@/components/chat/ChatWorkspace";
import { colorOf, colorStyle } from "@/components/poster/look";
import { ProjectSheets } from "@/components/projects/ProjectSheets";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";
import type { DockTab } from "@/lib/layout/dock-tab";

export type AgentMode = "normal" | "plan" | "ask" | "debug" | "deep_research";

/** Project workspace a chat belongs to (`GET /chat-ui/conversations/{id}` → `project`). */
export type ChatProjectRef = {
  slug: string;
  name: string;
  /** Owner/admin/super-admin may open the project settings from the chat. */
  can_manage?: boolean;
  /** Colour picked for the project; none = derived from the slug, as on its page. */
  color?: string | null;
};

export function ChatHeader({
  conversationId,
  dockTab,
  onToggleDock,
  isSidebarOpen,
  onToggleSidebar,
  title,
  onTitleChange,
  usedTools,
  skillStatuses,
  project,
  canExport = false,
  canEditTitle = true,
  sharingSlot,
  onProjectSettings,
}: {
  conversationId?: string;
  profiles?: unknown[];
  profile?: string;
  onProfileChange?: (name: string) => void;
  agentMode?: AgentMode;
  onAgentModeChange?: (mode: AgentMode) => void;
  dockTab?: DockTab;
  onToggleDock?: () => void;
  isSidebarOpen?: boolean;
  onToggleSidebar?: () => void;
  title: string | null;
  onTitleChange?: (newTitle: string) => void;
  llmProviders?: unknown[];
  selectedProvider?: string | null;
  providersLoading?: boolean;
  onProviderChange?: (slug: string | null) => void;
  /** Tool MCP effettivamente invocati nella conversazione corrente (dai segmenti SSE). */
  usedTools?: UsedTool[];
  /** Skill con stato di caricamento reale derivato dai segmenti skill_view. */
  skillStatuses?: SkillStatus[];
  /** Chat of a project workspace: its poster in small, linking to the project page,
   *  so the user always knows the chat lives inside that project. */
  project?: ChatProjectRef | null;
  /** The chat has messages: shows the "Export as PDF" button. */
  canExport?: boolean;
  /** False for collaborators on a shared chat (owner-only metadata). */
  canEditTitle?: boolean;
  /** Sharing / presence controls injected by ChatWorkspace (owner share button, badges). */
  sharingSlot?: ReactNode;
  /** Opens the project settings dialog from a project chat header. */
  onProjectSettings?: () => void;
}) {
  const [isEditing, setIsEditing] = useState(false);
  /** "Export as PDF" dialog (button next to the right panel toggle). */
  const [exportOpen, setExportOpen] = useState(false);
  const [editValue, setEditValue] = useState(title || "");
  const inputRef = useRef<HTMLInputElement>(null);
  const t = useT();

  useEffect(() => {
    if (!isEditing) {
      const val = title || "";
      const handle = requestAnimationFrame(() => {
        setEditValue(val);
      });
      return () => cancelAnimationFrame(handle);
    }
  }, [title, isEditing]);

  useEffect(() => {
    if (isEditing) {
      inputRef.current?.focus();
      inputRef.current?.select();
    }
  }, [isEditing]);

  const handleSave = useCallback(() => {
    const trimmed = editValue.trim();
    if (trimmed && trimmed !== title) {
      onTitleChange?.(trimmed);
    }
    setIsEditing(false);
  }, [editValue, title, onTitleChange]);

  const handleKeyDown = useCallback((e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "Enter") {
      e.preventDefault();
      handleSave();
    } else if (e.key === "Escape") {
      setEditValue(title || "");
      setIsEditing(false);
    }
  }, [handleSave, title]);

  const handleDoubleClick = useCallback(() => {
    if (canEditTitle) setIsEditing(true);
  }, [canEditTitle]);

  return (
    <header
      className={cn(
        "grid shrink-0 grid-cols-1 items-start gap-2 border-b border-black/[0.06] bg-background/70 px-3 py-2 backdrop-blur-xl transition-all duration-300 dark:border-white/[0.08] dark:bg-background/50 sm:gap-3 sm:px-4 z-30",
        "lg:grid-cols-[minmax(0,1fr)_auto] lg:items-center"
      )}
    >
      {/* Left: sidebar toggle + title/project pill */}
      <div className="flex min-w-0 max-w-full items-center gap-2">
        {onToggleSidebar && (
          <HeaderButton
            icon={<PanelLeft size={15} aria-hidden />}
            active={Boolean(isSidebarOpen)}
            title={isSidebarOpen ? t("header.toggle_sidebar.hide") : t("header.toggle_sidebar.show")}
            aria-label={isSidebarOpen ? t("header.toggle_sidebar.hide") : t("header.toggle_sidebar.show")}
            onClick={onToggleSidebar}
          />
        )}
        <div className="flex h-[32px] min-w-0 max-w-full items-center gap-1.5 rounded-full border border-black/[0.08] bg-card/60 px-1.5 shadow-2xs backdrop-blur-xl dark:border-white/[0.08] dark:bg-card/40">
          {project ? (
            <span className="po-tag" style={colorStyle(colorOf(project.color, project.slug))}>
              <Link href={`/projects/${encodeURIComponent(project.slug)}`} title={t("projects_ws.open_project")}>
                <ProjectSheets name={project.name} />
                <span className="n">{project.name}</span>
              </Link>
              {project.can_manage && onProjectSettings ? (
                <button
                  type="button"
                  onClick={onProjectSettings}
                  title={t("projects_ws.settings")}
                  aria-label={`${t("projects_ws.settings")}: ${project.name}`}
                >
                  <Settings2 size={13} aria-hidden />
                </button>
              ) : null}
            </span>
          ) : null}
          {isEditing ? (
            <input
              ref={inputRef}
              type="text"
              value={editValue}
              onChange={(e) => setEditValue(e.target.value)}
              onKeyDown={handleKeyDown}
              onBlur={handleSave}
              maxLength={100}
              className="w-36 sm:w-56 px-2.5 py-0.5 text-xs font-semibold text-foreground bg-muted/50 border border-primary/40 rounded-full focus:outline-none focus:ring-2 focus:ring-primary/20 transition-all"
            />
          ) : (
            <div
              onDoubleClick={handleDoubleClick}
              className={cn(
                "group flex min-w-0 flex-1 items-center gap-1.5 rounded-full px-1.5 py-0.5 transition-colors",
                canEditTitle && "cursor-pointer hover:bg-muted/40",
              )}
              title={t("header.edit_title")}
            >
              <span className="min-w-0 flex-1 truncate text-xs font-semibold text-foreground select-none sm:text-sm">
                {title || t("header.new_conversation")}
              </span>
            </div>
          )}
        </div>
      </div>

      {/* Right: sharing/presence, export PDF and dock toggle, all with the
          same height and pill surface. Labels collapse on narrow screens. */}
      <div className="flex min-w-0 flex-wrap items-center gap-2 lg:justify-end">
        {sharingSlot}
        {conversationId && canExport ? (
          <HeaderButton
            icon={<FileDown size={15} aria-hidden />}
            labelClassName="hidden sm:inline"
            onClick={() => setExportOpen(true)}
            title={t("chat_export.action")}
            aria-label={t("chat_export.action")}
          >
            {t("chat_export.button")}
          </HeaderButton>
        ) : null}
        {onToggleDock && (
          <HeaderButton
            icon={<PanelRight size={15} aria-hidden />}
            active={dockTab !== "none"}
            onClick={onToggleDock}
            title={dockTab !== "none" ? t("header.toggle_dock.hide") : t("header.toggle_dock.show")}
            aria-label={dockTab !== "none" ? t("header.toggle_dock.hide") : t("header.toggle_dock.show")}
          />
        )}
      </div>
      {exportOpen && conversationId ? (
        <ExportChatDialog
          conversationId={conversationId}
          title={title}
          onClose={() => setExportOpen(false)}
        />
      ) : null}
    </header >
  );
}
