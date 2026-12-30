"use client";

import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  ArrowUpRight,
  CalendarClock,
  Check,
  ChevronRight,
  Clock,
  CornerDownRight,
  UserRound,
  Edit3,
  FileDown,
  Folder,
  FolderMinus,
  FolderOpen,
  FolderPlus,
  MessageSquare,
  MessageSquarePlus,
  MessageSquareQuote,
  MoreHorizontal,
  PanelLeftClose,
  PanelLeftOpen,
  Plug,
  Search,
  Pin,
  PinOff,
  Trash2,
  X,
  FolderKanban,
  Plus,
} from "lucide-react";

import {
  ChatFolderError,
  fetchConversationDetails,
  listSideThreads,
  type ChatFolder,
  type ConversationSummary,
  type SideThreadSummary,
} from "@/lib/api/aion";
import { initials, ProjectMark } from "@/components/projects/project-ui";
import { ProjectsError, type Project } from "@/lib/api/projects";
import { ExtensionNavLinks } from "./ExtensionNavLinks";
import type { ShellSection } from "@/lib/shell/use-conversation-threads";
import { useChatFolders } from "@/lib/shell/use-chat-folders";
import {
  RECENT_PROJECTS,
  useSidebarProjects,
  type ProjectTreeOps,
  type SidebarProjectContent,
  type SidebarProjectsApi,
} from "@/lib/shell/use-sidebar-projects";
import { useCollapsedSections, type SidebarSectionId } from "@/lib/shell/use-collapsed-sections";
import { cn } from "@/lib/cn";
import { ChatBrand } from "../brand/ChatBrand";
import { ExportChatDialog } from "../chat/ExportChatDialog";
import { TelegramIcon } from "../brand/TelegramIcon";
import { WhatsAppIcon } from "../brand/WhatsAppIcon";
import { SidebarProfileMenu } from "./SidebarProfileMenu";
import { useStoredToken } from "@/lib/auth/use-stored-auth";
import { buildBranchTree, type BranchTree } from "@/lib/sidebar/branch-tree";
import { useCurrentUser } from "@/lib/auth/current-user";
import { useConversationStreaming } from "@/lib/stream-activity";
import { useT } from "@/lib/i18n/use-t";
import { randomUUID } from "@/lib/uuid";

function isFavorite(c: ConversationSummary) {
  return c.metadata?.favorite === true || c.metadata?.favorite === "true";
}

/**
 * DataTransfer type of a dragged classic chat (its id). Project chats use
 * `projectDragMime(slug)`: a drop zone only reacts to chats of its own scope,
 * so a chat can never be dropped into another project or out of its project
 * (the type is readable during `dragover`, the data is not).
 */
const DRAG_MIME = "application/x-aion-conversation";

/** Drag type of the chats of one project (slugs are lowercase, MIME-safe). */
function projectDragMime(slug: string): string {
  return `application/x-aion-project-conversation-${slug}`;
}

/** Drop-zone key of the "Chat" section root (classic chats without folder). */
const CHAT_ROOT_KEY = "chat-root";
/** Drop-zone key of a project root (its chats without folder). */
const projectRootKey = (slug: string) => `project:${slug}`;

function isDragOf(e: React.DragEvent, mime: string): boolean {
  return Array.from(e.dataTransfer.types).includes(mime);
}

/** Maps a folder API error code (classic or project folders) to a translated message. */
function folderErrorMessage(err: unknown, t: ReturnType<typeof useT>): string {
  const code = err instanceof ChatFolderError || err instanceof ProjectsError ? err.code : "";
  if (code === "folder_name_taken") return t("sidebar.folders.name_taken");
  if (code === "folder_name_too_long") return t("sidebar.folders.name_too_long");
  if (code === "folder_limit_reached") return t("sidebar.folders.limit_reached");
  return t("sidebar.folders.error");
}

/**
 * Drop-target props for a folder header, the "Chat" section or a project.
 *
 * `key` identifies the zone for the highlight (`dropTarget` in
 * ThreadSidebar); `mime` is the drag type it accepts. Zones nest (folders
 * inside "Chat" or inside a project), so events stop at the innermost zone;
 * `dragleave` ignores moves between children.
 */
function dropZoneProps(
  key: string,
  mime: string,
  setDropTarget: (v: string | undefined) => void,
  onDropChat: (convId: string) => void,
) {
  return {
    onDragOver: (e: React.DragEvent) => {
      if (!isDragOf(e, mime)) return;
      e.preventDefault(); // required to allow the drop
      e.stopPropagation(); // the innermost zone wins
      e.dataTransfer.dropEffect = "move";
      setDropTarget(key);
    },
    onDragLeave: (e: React.DragEvent) => {
      if (e.currentTarget.contains(e.relatedTarget as Node | null)) return;
      setDropTarget(undefined);
    },
    onDrop: (e: React.DragEvent) => {
      if (!isDragOf(e, mime)) return;
      e.preventDefault();
      e.stopPropagation();
      setDropTarget(undefined);
      const convId = e.dataTransfer.getData(mime);
      if (convId) onDropChat(convId);
    },
  };
}

export function ThreadSidebar({
  currentId,
  userId,
  items,
  onRefresh,
  onSelectConversation,
  onDeleteConversation,
  onRenameConversation,
  onToggleFavorite,
  activeSection = "chat",
  isCollapsed = false,
  onToggleCollapse,
}: {
  currentId: string;
  userId: string;
  items: ConversationSummary[];
  onRefresh: () => void;
  onSelectConversation?: (id: string) => void;
  onDeleteConversation?: (id: string) => void;
  onRenameConversation?: (id: string, newTitle: string) => void;
  onToggleFavorite?: (id: string, isFav: boolean) => void;
  activeSection?: ShellSection;
  isCollapsed?: boolean;
  onToggleCollapse?: () => void;
}) {
  const router = useRouter();
  const token = useStoredToken();
  const isLoggedIn = Boolean(token);
  const t = useT();

  const [searchQuery, setSearchQuery] = useState("");
  /** Parent of the open conversation when it is a side thread (to expand it in the list). */
  const [parentLookup, setParentLookup] = useState<{ id: string; parentId: string | null } | null>(null);

  // Account data comes from the shared current-user context (one /auth/me
  // fetch for the whole app, reloaded on "aion-profile-updated").
  const { user: me, isAdmin, hasFeature } = useCurrentUser();

  // Sidebar folders of classic chats: list, lazily loaded contents and optimistic moves.
  const chatFolders = useChatFolders({ userId, token, items, onRefresh });
  const { folders, folderOf, allConversations } = chatFolders;
  // "Progetti" section: most recent projects with their chats and folders.
  const sidebarProjects = useSidebarProjects({
    userId,
    token,
    enabled: hasFeature("projects"),
    items,
  });
  /** Chat being dragged (to reveal the "Chat" drop hint while dragging out of a folder). */
  const [draggingId, setDraggingId] = useState<string | null>(null);
  /** Highlighted drop zone key (folder id, CHAT_ROOT_KEY, project root), undefined = none. */
  const [dropTarget, setDropTarget] = useState<string | undefined>(undefined);
  const [folderError, setFolderError] = useState<string | null>(null);
  const [creatingFolder, setCreatingFolder] = useState(false);
  /** Favorites / Progetti / Chat collapsed state, remembered per browser. */
  const sections = useCollapsedSections();

  /** Shared by drag & drop and the "Cartella" menu; errors show under the "Chat" header. */
  const moveChat = useCallback(
    (convId: string, target: string | null) => {
      const conv = allConversations.find((c) => c.id === convId);
      if (conv && folderOf(conv) === target) return;
      setFolderError(null);
      chatFolders.moveConversation(convId, target).catch((err: unknown) => {
        console.error("Error moving conversation to folder:", err);
        setFolderError(folderErrorMessage(err, t));
      });
    },
    [allConversations, folderOf, chatFolders, t],
  );

  // Reset the drag state at window level. The row's own `dragend` is not
  // enough: a successful drop moves the chat optimistically to another
  // section, React unmounts the dragged row and its `dragend` never fires,
  // leaving `draggingId` set (the "drop here" hint stayed visible).
  // Capture phase (`true`): the drop zones call `stopPropagation()` on
  // `drop`, so a bubbling window listener would never see the event.
  useEffect(() => {
    if (!draggingId) return;
    const reset = () => {
      setDraggingId(null);
      setDropTarget(undefined);
    };
    window.addEventListener("drop", reset, true);
    window.addEventListener("dragend", reset, true);
    return () => {
      window.removeEventListener("drop", reset, true);
      window.removeEventListener("dragend", reset, true);
    };
  }, [draggingId]);

  const draggingConv = draggingId ? allConversations.find((c) => c.id === draggingId) : undefined;
  const draggingFromFolder = draggingConv ? folderOf(draggingConv) !== null : false;

  const hasThreads = allConversations.some((c) => (c.thread_count ?? 0) > 0);
  const currentIsTopLevel = allConversations.some((c) => c.id === currentId);

  useEffect(() => {
    if (!currentId || currentIsTopLevel || !hasThreads || !token) return;
    let cancelled = false;
    fetchConversationDetails(currentId, userId, token)
      .then((d) => {
        if (cancelled) return;
        setParentLookup({
          id: currentId,
          parentId: d?.parent_conversation_id ? String(d.parent_conversation_id) : null,
        });
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [currentId, currentIsTopLevel, hasThreads, userId, token]);
  const activeParentId = parentLookup?.id === currentId ? parentLookup.parentId : null;
  const profileLabel = me?.display_name || me?.identifier || userId;
  const profileSubtitle = me?.email || me?.identifier || "";
  const avatarUrl = me?.metadata?.avatar_url || "";
  const profileColor = me?.metadata?.profile_color || "violet";

  const query = searchQuery.trim().toLowerCase();
  const matches = useCallback(
    (c: ConversationSummary) =>
      !query || (c.title || "").toLowerCase().includes(query) || c.id.toLowerCase().includes(query),
    [query],
  );
  const filteredItems = useMemo(() => allConversations.filter(matches), [allConversations, matches]);
  // Branches (forks on message edit) are drawn under the chat they come from,
  // in whatever section that chat is; only orphans stay top-level.
  const branchTree = useMemo(() => buildBranchTree(filteredItems), [filteredItems]);

  // Favorites win over folders: a favorite chat is listed only under Favorites
  // (its folder still counts it), the same way it is not repeated in "Chat".
  const favoritedItems = useMemo(
    () => filteredItems.filter((c) => isFavorite(c) && !branchTree.isNested(c)),
    [filteredItems, branchTree],
  );
  const normalItems = useMemo(
    () => filteredItems.filter((c) => !isFavorite(c) && folderOf(c) === null && !branchTree.isNested(c)),
    [filteredItems, folderOf, branchTree],
  );
  const itemsByFolder = useMemo(() => {
    const map = new Map<string, ConversationSummary[]>();
    for (const c of filteredItems) {
      const fid = folderOf(c);
      if (!fid || isFavorite(c) || branchTree.isNested(c)) continue;
      map.set(fid, [...(map.get(fid) ?? []), c]);
    }
    return map;
  }, [filteredItems, folderOf, branchTree]);
  // While searching, show only folders whose name or loaded chats match, opened.
  const visibleFolders = useMemo(
    () =>
      query
        ? folders.filter((f) => f.name.toLowerCase().includes(query) || (itemsByFolder.get(f.id)?.length ?? 0) > 0)
        : folders,
    [folders, query, itemsByFolder],
  );

  // Projects: the most recent ones; while searching, every project whose name
  // or loaded chats match.
  const visibleProjects = useMemo(() => {
    const all = sidebarProjects.projects;
    if (!query) return all.slice(0, RECENT_PROJECTS);
    return all.filter(
      (p) =>
        p.name.toLowerCase().includes(query) ||
        (sidebarProjects.content[p.slug]?.chats ?? []).some(matches),
    );
  }, [sidebarProjects.projects, sidebarProjects.content, query, matches]);

  /** Folder context of a classic chat row (drag source + "Cartella" menu). */
  const rowFolderCtx = (c: ConversationSummary): RowFolderCtx => ({
    folders,
    folderId: folderOf(c),
    dragMime: DRAG_MIME,
    onMove: moveChat,
    onCreateAndMove: async (convId, name) => {
      const folder = await chatFolders.createFolder(name);
      chatFolders.toggleFolder(folder.id, true);
      moveChat(convId, folder.id);
    },
    onDragStart: setDraggingId,
    onDragEnd: () => {
      setDraggingId(null);
      setDropTarget(undefined);
    },
  });

  /**
   * One chat row with its branches nested below it (recursively: a branch can
   * be forked again). Nested branches follow their parent: no folder menu or
   * drag, no pin. `tree` is the branch tree of the list being drawn (the
   * project tree passes its own).
   */
  const renderRow: RenderRow = (c, favorite, ctx = rowFolderCtx(c), tree = branchTree) => {
    const branches = tree.branchesOf(c.id);
    return (
      <ConversationRow
        key={c.id}
        conv={c}
        currentId={currentId}
        isFavorite={favorite}
        onSelectConversation={onSelectConversation}
        onDeleteConversation={onDeleteConversation}
        onRenameConversation={onRenameConversation}
        onToggleFavorite={onToggleFavorite}
        onRefresh={onRefresh}
        userId={userId}
        // Open on its own when it holds the open chat: parent of the open
        // thread, or the open chat (or its thread's parent) is one of its branches.
        autoExpand={c.id === activeParentId || tree.holds(c.id, [currentId, activeParentId])}
        folderCtx={ctx}
        nestedBranch={tree.isNested(c)}
        branchCount={branches.length}
        branches={
          branches.length > 0
            ? branches.map((b) => renderRow(b, false, null, tree))
            : undefined
        }
      />
    );
  };

  /** Opens chat `id` (new or existing) the way the sidebar opens chats. */
  const openChat = (id: string) => {
    if (onSelectConversation) {
      onSelectConversation(id);
    } else {
      router.push(`/c/${id}`);
    }
  };

  const startNewChat = () => openChat(randomUUID());

  // No "Chat" entry: the chats are the sidebar list itself and "Nuova
  // conversazione" opens a new one, so the link only took space.
  const navItems: Array<{
    section: ShellSection;
    href: string;
    icon: typeof MessageSquare;
    label: string;
  }> = [
      { section: "integrations", href: "/integrations", icon: Plug, label: t("sidebar.integrations") },
      // Own scheduled jobs: only with the `schedules` chat feature (group rule).
      ...(hasFeature("schedules")
        ? [{ section: "schedules" as const, href: "/schedules", icon: Clock, label: t("sidebar.schedules") }]
        : []),
      // Private agent profiles (access control Phase 3). Always listed: existing
      // profiles stay usable/deletable even without the `private_profiles` feature.
      { section: "profiles", href: "/profiles", icon: UserRound, label: t("sidebar.my_profiles") },
      // Shared project workspaces (PLAN_projects.md): only with the `projects` chat feature.
      ...(hasFeature("projects")
        ? [{ section: "projects" as const, href: "/projects", icon: FolderKanban, label: t("sidebar.projects") }]
        : []),
    ];

  // Sections are force-opened while searching (results must be visible) and
  // "Chat" while dragging a chat (its folders are the drop targets).
  const sectionOpen = (id: SidebarSectionId) =>
    Boolean(query) || (id === "recent" && Boolean(draggingId)) || !sections.isCollapsed(id);

  const showProjects = hasFeature("projects") && (!query || visibleProjects.length > 0);
  const showChats = !query || visibleFolders.length > 0 || normalItems.length > 0;

  const conversationList = (
    <div className="space-y-1 pt-1">
      {favoritedItems.length > 0 ? (
        <SidebarSection
          id="favorites"
          icon={<Pin className="h-3 w-3" aria-hidden />}
          label={t("sidebar.favorites")}
          count={favoritedItems.length}
          open={sectionOpen("favorites")}
          onToggle={sections.toggle}
        >
          {favoritedItems.map((c) => renderRow(c, true))}
        </SidebarSection>
      ) : null}

      {/* Progetti: the most recently used project workspaces, each expandable
          into the user's chats and folders of that project. */}
      {showProjects ? (
        <SidebarSection
          id="projects"
          icon={<FolderKanban className="h-3 w-3" aria-hidden />}
          label={t("sidebar.projects")}
          count={sidebarProjects.projects.length}
          open={sectionOpen("projects")}
          onToggle={sections.toggle}
          action={
            <Link
              href="/projects"
              className="rounded-md p-1 text-muted-foreground transition-colors hover:bg-muted/80 hover:text-foreground"
              title={t("sidebar.projects_all")}
              aria-label={t("sidebar.projects_all")}
            >
              <ArrowUpRight className="h-3.5 w-3.5" aria-hidden />
            </Link>
          }
        >
          {sidebarProjects.projects.length === 0 ? (
            <Link
              href="/projects"
              className="block px-2.5 py-1 text-[11px] leading-snug text-muted-foreground/80 hover:text-foreground"
            >
              {t("sidebar.projects_empty")}
            </Link>
          ) : null}
          {visibleProjects.map((p) => (
            <SidebarProjectRow
              key={p.slug}
              project={p}
              api={sidebarProjects}
              query={query}
              matches={matches}
              currentId={currentId}
              dropTarget={dropTarget}
              setDropTarget={setDropTarget}
              renderRow={renderRow}
              onOpenChat={openChat}
            />
          ))}
          {!query && sidebarProjects.projects.length > RECENT_PROJECTS ? (
            <Link
              href="/projects"
              className="flex items-center gap-1.5 rounded-lg px-2.5 py-1 text-[11px] font-medium text-muted-foreground transition-colors hover:text-foreground"
            >
              {t("sidebar.projects_more", { count: sidebarProjects.projects.length - RECENT_PROJECTS })}
              <ChevronRight className="h-3 w-3" aria-hidden />
            </Link>
          ) : null}
        </SidebarSection>
      ) : null}

      {/* Chat = classic chats: their folders first, then the chats without a
          folder. The whole section (header included, also when collapsed) is
          the drop zone that takes a chat out of its folder. */}
      {showChats ? (
        <SidebarSection
          id="recent"
          icon={<MessageSquare className="h-3 w-3" aria-hidden />}
          label={t("sidebar.chats")}
          open={sectionOpen("recent")}
          onToggle={sections.toggle}
          isDropTarget={dropTarget === CHAT_ROOT_KEY}
          dropProps={dropZoneProps(CHAT_ROOT_KEY, DRAG_MIME, setDropTarget, (id) => moveChat(id, null))}
          action={
            <button
              type="button"
              onClick={() => {
                setFolderError(null);
                setCreatingFolder(true);
                // Creating inside a collapsed section would be invisible.
                if (sections.isCollapsed("recent")) sections.toggle("recent");
              }}
              className="rounded-md p-1 text-muted-foreground transition-colors hover:bg-muted/80 hover:text-foreground"
              title={t("sidebar.folders.new")}
              aria-label={t("sidebar.folders.new")}
            >
              <FolderPlus className="h-3.5 w-3.5" aria-hidden />
            </button>
          }
        >
          {creatingFolder ? (
            <FolderNameInput
              placeholder={t("sidebar.folders.name_placeholder")}
              onSubmit={async (name) => {
                const folder = await chatFolders.createFolder(name);
                chatFolders.toggleFolder(folder.id, true);
                setCreatingFolder(false);
              }}
              onCancel={() => setCreatingFolder(false)}
            />
          ) : null}
          {folderError ? (
            <p role="alert" className="px-2.5 pb-1 text-[11px] text-rose-500">
              {folderError}
            </p>
          ) : null}
          {visibleFolders.map((f) => (
            <FolderRow
              key={f.id}
              folder={f}
              open={Boolean(query) || chatFolders.expanded.includes(f.id)}
              loaded={chatFolders.folderLoaded(f.id) || f.conversation_count === 0}
              isDropTarget={dropTarget === f.id}
              onToggle={() => chatFolders.toggleFolder(f.id)}
              onRename={(name) => chatFolders.renameFolder(f.id, name)}
              onDelete={() =>
                chatFolders.removeFolder(f.id).catch((err: unknown) => {
                  console.error("Error deleting folder:", err);
                  setFolderError(folderErrorMessage(err, t));
                })
              }
              dropProps={dropZoneProps(f.id, DRAG_MIME, setDropTarget, (id) => moveChat(id, f.id))}
            >
              {(itemsByFolder.get(f.id) ?? []).map((c) => renderRow(c, false))}
            </FolderRow>
          ))}
          {draggingFromFolder ? (
            <p className="mx-1 my-1 rounded-lg border border-dashed border-primary/40 px-2 py-1.5 text-center text-[11px] text-muted-foreground">
              {t("sidebar.folders.drop_here")}
            </p>
          ) : null}
          {normalItems.map((c) => renderRow(c, false))}
          {filteredItems.length === 0 && folders.length === 0 && !creatingFolder ? (
            <p className="px-2.5 py-1 text-[11px] text-muted-foreground">{t("sidebar.no_conversations")}</p>
          ) : null}
        </SidebarSection>
      ) : null}

      {query && !showChats && !showProjects && favoritedItems.length === 0 ? (
        <p className="mt-4 px-2 text-xs text-muted-foreground">{t("sidebar.no_conversations")}</p>
      ) : null}
    </div>
  );

  const profileFooter = (
    <div className="border-t border-sidebar-border/60 p-3">
      <SidebarProfileMenu
        profileLabel={profileLabel}
        profileSubtitle={profileSubtitle}
        avatarUrl={avatarUrl}
        profileColor={profileColor}
        isLoggedIn={isLoggedIn}
        isAdmin={isAdmin}
        variant="expanded"
      />
    </div>
  );

  if (isCollapsed) {
    return (
      <aside className="flex h-full w-full flex-col items-center py-3">
        <button
          type="button"
          onClick={onToggleCollapse}
          className="mb-3 inline-flex h-9 w-9 items-center justify-center rounded-xl text-muted-foreground transition hover:bg-muted/60 hover:text-foreground"
          aria-label={t("sidebar.expand")}
          title={t("sidebar.expand")}
        >
          <PanelLeftOpen className="h-4 w-4" aria-hidden />
        </button>

        <button
          type="button"
          onClick={startNewChat}
          className="mb-3 inline-flex h-10 w-10 items-center justify-center rounded-2xl bg-gradient-to-r from-rose-500 to-brand-end hover:from-rose-600 hover:to-brand-end-hover text-white shadow-lg shadow-rose-500/25 border border-rose-400/30 backdrop-blur-xl transition-all duration-200 hover:scale-105 active:scale-95 cursor-pointer"
          aria-label={t("sidebar.new_conversation")}
          title={t("sidebar.new_conversation")}
        >
          <MessageSquarePlus className="h-4 w-4" aria-hidden />
        </button>

        <nav className="flex flex-col items-center gap-1.5">
          {navItems.map((item) => {
            const Icon = item.icon;
            const active = activeSection === item.section;
            return (
              <Link
                key={item.section}
                href={item.href}
                title={item.label}
                aria-label={item.label}
                className={cn(
                  "inline-flex h-9 w-9 items-center justify-center rounded-xl transition-all duration-200",
                  active
                    ? "bg-primary/10 text-primary dark:bg-white/10 dark:text-foreground border border-primary/15 dark:border-white/10"
                    : "text-muted-foreground hover:bg-muted/60 hover:text-foreground",
                )}
              >
                <Icon className="h-4 w-4" aria-hidden />
              </Link>
            );
          })}
        </nav>
        <ExtensionNavLinks token={token} collapsed />

        <div className="mt-auto flex flex-col items-center gap-2 border-t border-sidebar-border/45 pt-3">
          <SidebarProfileMenu
            profileLabel={profileLabel}
            profileSubtitle={profileSubtitle}
            avatarUrl={avatarUrl}
            profileColor={profileColor}
            isLoggedIn={isLoggedIn}
            isAdmin={isAdmin}
            variant="collapsed"
          />
        </div>
      </aside>
    );
  }

  return (
    <aside className="flex h-full min-h-0 w-full flex-col overflow-hidden">
      <div className="shrink-0">
        <div className="flex items-center justify-between px-4 pb-3 pt-3.5">
          <div className="min-w-0 flex-1">
            <ChatBrand className="max-w-[120px]" placement="sidebar" />
          </div>
          <button
            type="button"
            onClick={onToggleCollapse}
            className="rounded-xl p-1.5 text-muted-foreground transition hover:bg-muted/60 hover:text-foreground"
            aria-label={t("sidebar.collapse")}
            title={t("sidebar.collapse")}
          >
            <PanelLeftClose className="h-4 w-4" aria-hidden />
          </button>
        </div>

        <div className="px-3 pt-1">
          <button
            type="button"
            onClick={startNewChat}
            className="group relative flex w-full items-center justify-center gap-2 overflow-hidden rounded-2xl bg-gradient-to-r from-rose-500 to-brand-end hover:from-rose-600 hover:to-brand-end-hover py-2.5 px-3.5 text-sm font-bold text-white shadow-lg shadow-rose-500/25 border border-rose-400/30 backdrop-blur-xl transition-all duration-200 hover:scale-[1.01] active:scale-[0.98] cursor-pointer"
          >
            <div
              className="pointer-events-none absolute inset-0 -translate-x-full bg-gradient-to-r from-transparent via-white/25 to-transparent transition-transform duration-700 ease-out group-hover:translate-x-full"
              aria-hidden
            />
            <MessageSquarePlus className="h-4 w-4 transition-transform duration-300 group-hover:scale-110 shrink-0" aria-hidden />
            <span>{t("sidebar.new_conversation")}</span>
          </button>
        </div>

        <nav className="mt-3.5 flex flex-col gap-1 px-2.5">
          {navItems.map((item) => {
            const Icon = item.icon;
            const active = activeSection === item.section;
            const className = cn(
              "group flex items-center gap-2.5 rounded-xl px-3 py-2 text-sm font-medium transition-all duration-300 ease-out",
              active
                ? "bg-primary/10 text-primary dark:bg-white/10 dark:text-foreground border border-primary/15 dark:border-white/10 shadow-2xs font-semibold"
                : "text-muted-foreground hover:translate-x-1 hover:bg-muted/50 hover:text-foreground dark:hover:bg-white/[0.06]",
            );
            return (
              <Link
                key={item.section}
                href={item.href}
                className={className}
              >
                <Icon className="h-4 w-4 shrink-0 transition-transform duration-300 group-hover:scale-110" aria-hidden />
                <span className="truncate">{item.label}</span>
              </Link>
            );
          })}
        </nav>
        <ExtensionNavLinks token={token} />
      </div>

      <div className="mt-3 shrink-0 px-3 pb-2">
        <div className="flex items-center gap-2 rounded-xl border border-black/[0.08] dark:border-white/[0.08] bg-background/50 dark:bg-card/40 px-2.5 py-1.5 backdrop-blur-md transition-all duration-200 focus-within:border-primary/50 focus-within:shadow-[0_0_12px_rgba(var(--primary-rgb),0.12)]">
          <Search className="h-3.5 w-3.5 shrink-0 text-muted-foreground" aria-hidden />
          <input
            type="text"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            placeholder={t("sidebar.search_placeholder")}
            className="min-w-0 flex-1 bg-transparent text-xs text-foreground placeholder:text-muted-foreground/70 focus:outline-none"
            aria-label={t("sidebar.search_placeholder")}
          />
          {searchQuery ? (
            <button
              type="button"
              onClick={() => setSearchQuery("")}
              className="rounded p-0.5 text-muted-foreground transition hover:bg-muted/60 hover:text-foreground"
              aria-label={t("btn.cancel")}
            >
              <X className="h-3 w-3" aria-hidden />
            </button>
          ) : null}
        </div>
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto px-2 pb-2 [scrollbar-width:thin]">{conversationList}</div>

      <div className="shrink-0">{profileFooter}</div>
    </aside>
  );
}

/**
 * Collapsible sidebar section (Favorites, Progetti, Chat).
 *
 * The header is a toggle button with chevron, icon, label and optional count;
 * `action` renders extra controls on the right (e.g. "new folder"). When
 * `dropProps` is given the whole section, header included, accepts dragged
 * chats, so it still works as a drop zone while collapsed.
 */
function SidebarSection({
  id,
  icon,
  label,
  count,
  open,
  onToggle,
  action,
  isDropTarget = false,
  dropProps,
  children,
}: {
  id: SidebarSectionId;
  icon: React.ReactNode;
  label: string;
  count?: number;
  open: boolean;
  onToggle: (id: SidebarSectionId) => void;
  action?: React.ReactNode;
  isDropTarget?: boolean;
  dropProps?: ReturnType<typeof dropZoneProps>;
  children: React.ReactNode;
}) {
  const t = useT();
  const bodyId = `sidebar-section-${id}`;
  return (
    <section
      {...dropProps}
      className={cn(
        "rounded-xl transition-colors duration-200",
        isDropTarget && "bg-primary/5 ring-1 ring-primary/40",
      )}
    >
      {/* Divider-style header (label + hairline + count + chevron on the right):
          deliberately unlike a folder or project row, so a section is not mistaken for one. */}
      <div className="group/section flex items-center gap-1 pr-1 pt-2 select-none">
        <button
          type="button"
          onClick={() => onToggle(id)}
          aria-expanded={open}
          aria-controls={bodyId}
          title={open ? t("sidebar.section_collapse") : t("sidebar.section_expand")}
          className="flex min-w-0 flex-1 items-center gap-2 rounded-lg px-2 py-1 text-[10px] font-bold uppercase tracking-[0.16em] text-muted-foreground/55 transition-colors hover:text-foreground/80"
        >
          <span className="shrink-0 opacity-80">{icon}</span>
          <span className="shrink-0">{label}</span>
          <span
            className="h-px min-w-4 flex-1 bg-gradient-to-r from-sidebar-border via-sidebar-border/60 to-transparent transition-colors group-hover/section:from-muted-foreground/40"
            aria-hidden
          />
          {count !== undefined && count > 0 ? (
            <span className="shrink-0 text-[10px] font-semibold tracking-normal tabular-nums text-muted-foreground/70">
              {count}
            </span>
          ) : null}
          <ChevronRight
            className={cn(
              "h-3 w-3 shrink-0 opacity-60 transition-transform duration-200 group-hover/section:opacity-100",
              open && "rotate-90",
            )}
            aria-hidden
          />
        </button>
        {action}
      </div>
      {open ? (
        <div id={bodyId} className="space-y-0.5 pb-1 animate-in fade-in-0 duration-150">
          {children}
        </div>
      ) : null}
    </section>
  );
}

/** Folder context of a conversation row: drag source + "Cartella" menu, in one scope
 *  (classic chats, or the chats of one project). */
export type RowFolderCtx = {
  /** Folders the chat can go in (same scope as the chat). */
  folders: ChatFolder[];
  /** Current (optimistic) folder of the chat, null = none. */
  folderId: string | null;
  /** Drag type of the row: drop zones accept only chats of their scope. */
  dragMime: string;
  onMove: (convId: string, folderId: string | null) => void;
  /** Creates a folder in the scope and files the chat in it (rejects on API errors). */
  onCreateAndMove: (convId: string, name: string) => Promise<void>;
  onDragStart: (convId: string) => void;
  onDragEnd: () => void;
  /** Project chats have no favorite (Favorites lists classic chats only). */
  hideFavorite?: boolean;
};

/** Width of the folder submenu (Tailwind `w-56`), used to flip it to the left. */
const MOVE_SUBMENU_WIDTH = 224;
/** Minimum distance kept between the submenu and the viewport edges. */
const MOVE_SUBMENU_MARGIN = 8;

/**
 * Folder submenu shown beside the "Cartella" item of a chat's "⋯" menu: the
 * folders of the chat's scope (current one checked), "Rimuovi dalla cartella"
 * when it is in one and, at the bottom, "Crea cartella", an inline field that
 * creates the folder and files the chat in it in one step.
 *
 * Rendered in a portal with fixed positioning: the conversation list scrolls
 * (`overflow-y-auto`) and the menu is animated with a transform, so a submenu
 * positioned inside them would be clipped. It opens to the right of `anchor`
 * (the item's rect), flips to the left when there is no room and is kept inside
 * the viewport vertically. Closes itself on resize/scroll (the anchor rect
 * would go stale). `onPick(null)` removes the chat from its folder.
 */
function FolderSubmenu({
  anchor,
  folders,
  currentFolderId,
  onPick,
  onCreate,
  onDismiss,
}: {
  anchor: DOMRect;
  folders: ChatFolder[];
  currentFolderId: string | null;
  onPick: (folderId: string | null) => void;
  /** Create a folder with this name and file the chat in it. */
  onCreate: (name: string) => Promise<void>;
  onDismiss: () => void;
}) {
  const t = useT();
  const ref = useRef<HTMLDivElement>(null);
  const [top, setTop] = useState(anchor.top - 6);
  const [creating, setCreating] = useState(false);
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Horizontal side: right of the item, or left of it when it would overflow.
  const fitsRight = anchor.right + 4 + MOVE_SUBMENU_WIDTH + MOVE_SUBMENU_MARGIN <= window.innerWidth;
  const left = fitsRight
    ? anchor.right + 4
    : Math.max(MOVE_SUBMENU_MARGIN, anchor.left - 4 - MOVE_SUBMENU_WIDTH);

  // Vertical clamp needs the rendered height, hence a layout effect (no flicker).
  useLayoutEffect(() => {
    const h = ref.current?.offsetHeight ?? 0;
    const maxTop = window.innerHeight - h - MOVE_SUBMENU_MARGIN;
    setTop(Math.max(MOVE_SUBMENU_MARGIN, Math.min(anchor.top - 6, maxTop)));
  }, [anchor, folders.length, currentFolderId, creating, error]);

  useEffect(() => {
    // Capture: the sidebar list scrolls, not the window. Scrolling the
    // submenu's own folder list must not close it.
    const onScroll = (e: Event) => {
      if (e.target instanceof Node && ref.current?.contains(e.target)) return;
      onDismiss();
    };
    window.addEventListener("resize", onDismiss);
    window.addEventListener("scroll", onScroll, true);
    return () => {
      window.removeEventListener("resize", onDismiss);
      window.removeEventListener("scroll", onScroll, true);
    };
  }, [onDismiss]);

  const submitNew = async () => {
    const clean = name.trim();
    if (!clean || busy) return;
    setBusy(true);
    setError(null);
    try {
      await onCreate(clean);
    } catch (err) {
      setError(folderErrorMessage(err, t));
      setBusy(false);
    }
  };

  const itemClass =
    "flex w-full items-center gap-2 rounded-xl px-2.5 py-2 text-left text-xs font-medium transition-colors";

  return createPortal(
    <div
      ref={ref}
      role="menu"
      style={{ top, left }}
      // Above the menu's click-catching backdrop (z-40) and the menu (z-50).
      className="fixed z-[60] w-56 rounded-2xl border border-border bg-popover p-1.5 text-popover-foreground shadow-2xl ring-1 ring-border/50 animate-in fade-in-0 zoom-in-95 duration-150"
      onClick={(e) => e.stopPropagation()}
    >
      <div className="max-h-56 overflow-y-auto [scrollbar-width:thin]">
        {folders.length === 0 ? (
          <p className="px-2.5 py-2 text-[11px] text-muted-foreground">{t("sidebar.folders.no_folders_short")}</p>
        ) : (
          folders.map((f) => {
            const current = f.id === currentFolderId;
            return (
              <button
                key={f.id}
                type="button"
                role="menuitem"
                disabled={current}
                onClick={() => onPick(f.id)}
                className={cn(
                  itemClass,
                  current
                    ? "cursor-default text-primary"
                    : "text-muted-foreground hover:bg-primary/10 hover:text-foreground dark:hover:bg-white/10",
                )}
              >
                <Folder size={13} className="shrink-0 fill-amber-400/80 text-amber-500" />
                <span className="min-w-0 flex-1 truncate">{f.name}</span>
                {current ? <Check size={13} className="shrink-0" /> : null}
              </button>
            );
          })
        )}
      </div>
      {currentFolderId ? (
        <button
          type="button"
          role="menuitem"
          onClick={() => onPick(null)}
          className={cn(
            itemClass,
            "text-muted-foreground hover:bg-primary/10 hover:text-foreground dark:hover:bg-white/10",
          )}
        >
          <FolderMinus size={13} className="shrink-0 opacity-80" />
          <span>{t("sidebar.folders.remove_from_folder")}</span>
        </button>
      ) : null}
      <div className="mt-1 border-t border-border/60 pt-1">
        {creating ? (
          <div className="px-1 py-1">
            <div className="flex items-center gap-1.5 rounded-xl border border-primary/30 bg-muted/40 px-2 py-1.5">
              <FolderPlus size={13} className="shrink-0 text-muted-foreground" aria-hidden />
              <input
                autoFocus
                value={name}
                maxLength={128}
                disabled={busy}
                placeholder={t("sidebar.folders.name_placeholder")}
                aria-label={t("sidebar.folders.name_placeholder")}
                onChange={(e) => setName(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    e.preventDefault();
                    void submitNew();
                  } else if (e.key === "Escape") {
                    e.preventDefault();
                    setCreating(false);
                    setName("");
                    setError(null);
                  }
                }}
                className="min-w-0 flex-1 bg-transparent text-xs text-foreground placeholder:text-muted-foreground/70 focus:outline-none"
              />
              <button
                type="button"
                onClick={() => void submitNew()}
                disabled={busy || !name.trim()}
                className="rounded p-0.5 text-emerald-500 hover:text-emerald-400 disabled:opacity-40"
                title={t("sidebar.folders.create_and_move")}
                aria-label={t("sidebar.folders.create_and_move")}
              >
                <Check size={13} />
              </button>
            </div>
            {error ? (
              <p role="alert" className="px-1.5 pt-1 text-[11px] text-rose-500">
                {error}
              </p>
            ) : null}
          </div>
        ) : (
          <button
            type="button"
            role="menuitem"
            onClick={() => setCreating(true)}
            className={cn(
              itemClass,
              "text-foreground/90 hover:bg-primary/10 hover:text-foreground dark:hover:bg-white/10",
            )}
          >
            <FolderPlus size={13} className="shrink-0 opacity-80" />
            <span>{t("sidebar.folders.new")}</span>
          </button>
        )}
      </div>
    </div>,
    document.body,
  );
}

/**
 * One project in the "Progetti" section. The row has a chevron (expand), the
 * project monogram and name (opens the project home), and on the right "new
 * chat" (always visible) and "new folder" (on hover). Expanded, it shows the
 * user's folders of the project, then the chats without folder and the shared
 * ones. The project header and the expanded body are the drop zones that take
 * a chat out of its project folder (it stays in the project); while such a
 * chat is dragged a dashed "drop here" strip appears below the folders. Drag &
 * drop and the "Cartella" menu only ever move a chat within its own project.
 */
function SidebarProjectRow({
  project,
  api,
  query,
  matches,
  currentId,
  dropTarget,
  setDropTarget,
  renderRow,
  onOpenChat,
}: {
  project: Project;
  api: SidebarProjectsApi;
  /** Opens a chat the way the sidebar does (used by "new chat"). */
  onOpenChat: (id: string) => void;
  query: string;
  matches: (c: ConversationSummary) => boolean;
  currentId: string;
  dropTarget: string | undefined;
  setDropTarget: (v: string | undefined) => void;
  renderRow: RenderRow;
}) {
  const t = useT();
  const router = useRouter();
  const slug = project.slug;

  const [starting, setStarting] = useState(false);
  /** "+": empty chat of this project, opened right away. */
  const startChat = () => {
    setError(null);
    setStarting(true);
    api
      .newChat(slug)
      .then(onOpenChat)
      .catch((err: unknown) => setError(folderErrorMessage(err, t)))
      .finally(() => setStarting(false));
  };
  /** Project home: assistant, chats, shared chats and settings. */
  const openProjectPage = () => {
    router.push(`/projects/${encodeURIComponent(slug)}`);
  };
  const data = api.content[slug];
  const open = Boolean(query) ? Boolean(data) || api.expanded.includes(slug) : api.expanded.includes(slug);
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const mime = projectDragMime(slug);
  const rootKey = projectRootKey(slug);
  const hasCurrent = (data?.chats ?? []).some((c) => c.id === currentId);

  // Dropping a project chat on the project row takes it out of its folder.
  const moveToRoot = (convId: string) => {
    setError(null);
    api.moveChat(slug, convId, null).catch((err: unknown) => setError(folderErrorMessage(err, t)));
  };

  const openForCreate = () => {
    setError(null);
    setCreating(true);
    api.toggleProject(slug, true);
  };

  return (
    <div>
      <div
        {...dropZoneProps(rootKey, mime, setDropTarget, moveToRoot)}
        className={cn(
          "group relative flex h-9 items-center gap-1 rounded-xl pl-0.5 pr-1 text-[13px] transition-colors duration-200",
          hasCurrent && !open ? "bg-primary/5 text-foreground" : "text-foreground/90 hover:bg-muted/60 hover:text-foreground dark:hover:bg-white/[0.06]",
          dropTarget === rootKey && "ring-1 ring-primary/40",
        )}
      >
        <button
          type="button"
          onClick={() => api.toggleProject(slug)}
          aria-expanded={open}
          aria-label={`${open ? t("sidebar.section_collapse") : t("sidebar.section_expand")}: ${project.name}`}
          className="focus-ring flex h-7 w-6 shrink-0 items-center justify-center rounded-lg text-muted-foreground/70 hover:bg-muted/80 hover:text-foreground"
        >
          <ChevronRight
            className={cn("h-3.5 w-3.5 transition-transform duration-200", open && "rotate-90")}
            aria-hidden
          />
        </button>
        <button
          type="button"
          onClick={openProjectPage}
          className="focus-ring flex h-full min-w-0 flex-1 items-center gap-2 rounded-lg text-left"
          title={`${t("projects_ws.open_project")}: ${project.name}`}
        >
          <ProjectMark name={project.name} color={project.color} slug={project.slug} size="xs" />
          <span className="truncate font-semibold">{project.name}</span>
        </button>
        <button
          type="button"
          onClick={openForCreate}
          className="focus-ring hidden h-7 w-7 shrink-0 items-center justify-center rounded-lg text-muted-foreground hover:bg-muted/80 hover:text-foreground group-focus-within:flex group-hover:flex [@media(hover:none)]:flex"
          title={t("sidebar.folders.new")}
          aria-label={`${t("sidebar.folders.new")}: ${project.name}`}
        >
          <FolderPlus className="h-4 w-4" aria-hidden />
        </button>
        <button
          type="button"
          onClick={startChat}
          disabled={starting}
          className="focus-ring flex h-7 w-7 shrink-0 items-center justify-center rounded-lg text-muted-foreground hover:bg-muted/80 hover:text-foreground disabled:opacity-50"
          title={t("projects_ws.new_chat_in_project")}
          aria-label={`${t("projects_ws.new_chat_in_project")}: ${project.name}`}
        >
          <Plus className="h-4 w-4" aria-hidden />
        </button>
      </div>
      {error && !open ? (
        <p role="alert" className="px-2 pb-1 text-[11px] text-rose-500">
          {error}
        </p>
      ) : null}

      {open ? (
        <ProjectTreeBody
          slug={slug}
          data={data}
          ops={api}
          query={query}
          matches={matches}
          dropTarget={dropTarget}
          setDropTarget={setDropTarget}
          renderRow={renderRow}
          creating={creating}
          onCreatingChange={setCreating}
          error={error}
          onError={setError}
          className="mb-1.5 ml-3 mt-0.5 rounded-r-lg border-l border-sidebar-border pl-1.5"
        />
      ) : null}
    </div>
  );
}

/**
 * Content of one project as a tree: its folders (rename / delete, drop
 * target, open state shared through `ops.expandedFolders`) with their chats,
 * then the chats without folder. Chats can be dragged between folders and to
 * the root, or filed from their "⋯" menu (`RowFolderCtx`); deleting and
 * renaming a chat are done by the rows themselves (`renderRow`).
 *
 * Shared by the sidebar ("Progetti" section, `SidebarProjectRow`) and the
 * project page (`components/projects/ProjectChatTree.tsx`), so a project's
 * chats behave and look the same in both places. The container is the drop
 * zone of the project root (moving a chat out of its folder).
 */
export function ProjectTreeBody({
  slug,
  data,
  ops,
  query,
  matches,
  dropTarget,
  setDropTarget,
  renderRow,
  creating,
  onCreatingChange,
  error,
  onError,
  className,
  showShared = true,
}: {
  slug: string;
  /** Loaded content (undefined while loading: shows "…"). */
  data: SidebarProjectContent | undefined;
  ops: ProjectTreeOps;
  /** Lower-case search text ("" = none): folders open and filter by it. */
  query: string;
  matches: (c: ConversationSummary) => boolean;
  dropTarget: string | undefined;
  setDropTarget: (v: string | undefined) => void;
  renderRow: RenderRow;
  /** Inline "new folder" field open (driven by the caller's "+ cartella" button). */
  creating: boolean;
  onCreatingChange: (v: boolean) => void;
  error: string | null;
  onError: (msg: string | null) => void;
  className?: string;
  /** Show the project's shared chats inside the tree (sidebar); the project
   *  page renders them in its dedicated `SharedChatsSection` instead. */
  showShared?: boolean;
}) {
  const t = useT();
  const router = useRouter();
  const mime = projectDragMime(slug);
  const rootKey = projectRootKey(slug);
  /** This project's chat being dragged (drives the "drop here" strip). */
  const [draggingId, setDraggingId] = useState<string | null>(null);

  // Same reset as the main list: a successful drop re-renders the dragged row
  // elsewhere and its own `dragend` may never fire. Capture phase because the
  // drop zones stop the `drop` event's propagation.
  useEffect(() => {
    if (!draggingId) return;
    const reset = () => setDraggingId(null);
    window.addEventListener("drop", reset, true);
    window.addEventListener("dragend", reset, true);
    return () => {
      window.removeEventListener("drop", reset, true);
      window.removeEventListener("dragend", reset, true);
    };
  }, [draggingId]);

  const chats = (data?.chats ?? []).filter(matches);
  // Branches of project chats are drawn under the chat they come from.
  const tree = buildBranchTree(chats);
  const topLevel = chats.filter((c) => !tree.isNested(c));
  const folderIds = new Set((data?.folders ?? []).map((f) => f.id));
  const loose = topLevel.filter((c) => !c.folder_id || !folderIds.has(c.folder_id));
  const byFolder = (fid: string) => topLevel.filter((c) => c.folder_id === fid);
  const visibleFolders = (data?.folders ?? []).filter(
    (f) => !query || f.name.toLowerCase().includes(query) || byFolder(f.id).length > 0,
  );
  const draggingFiled = (data?.chats ?? []).some(
    (c) => c.id === draggingId && Boolean(c.folder_id) && folderIds.has(c.folder_id as string),
  );

  const move = (convId: string, folderId: string | null) => {
    onError(null);
    ops.moveChat(slug, convId, folderId).catch((err: unknown) => onError(folderErrorMessage(err, t)));
  };

  /** Folder context of this project's chat rows. */
  const ctxFor = (c: ConversationSummary): RowFolderCtx => ({
    folders: data?.folders ?? [],
    folderId: c.folder_id && folderIds.has(c.folder_id) ? c.folder_id : null,
    dragMime: mime,
    onMove: move,
    onCreateAndMove: async (convId, name) => {
      const folder = await ops.createFolder(slug, name);
      move(convId, folder.id);
    },
    onDragStart: setDraggingId,
    onDragEnd: () => {
      setDraggingId(null);
      setDropTarget(undefined);
    },
    hideFavorite: true,
  });

  return (
    <div
      {...dropZoneProps(rootKey, mime, setDropTarget, (id) => move(id, null))}
      className={cn("space-y-0.5 transition-colors", className, dropTarget === rootKey && "bg-primary/5")}
    >
      {creating ? (
        <FolderNameInput
          placeholder={t("sidebar.folders.name_placeholder")}
          onSubmit={async (name) => {
            await ops.createFolder(slug, name);
            onCreatingChange(false);
          }}
          onCancel={() => onCreatingChange(false)}
        />
      ) : null}
      {error ? (
        <p role="alert" className="px-2 pb-1 text-[11px] text-rose-500">
          {error}
        </p>
      ) : null}
      {!data ? (
        <p className="px-2 py-1 text-[11px] text-muted-foreground">…</p>
      ) : (
        <>
          {visibleFolders.map((f) => (
            <FolderRow
              key={f.id}
              folder={f}
              open={Boolean(query) || ops.expandedFolders.includes(f.id)}
              loaded
              isDropTarget={dropTarget === f.id}
              onToggle={() => ops.toggleFolder(f.id)}
              onRename={(name) => ops.renameFolder(slug, f.id, name)}
              onDelete={() =>
                ops.removeFolder(slug, f.id).catch((err: unknown) => onError(folderErrorMessage(err, t)))
              }
              dropProps={dropZoneProps(f.id, mime, setDropTarget, (id) => move(id, f.id))}
            >
              {byFolder(f.id).map((c) => renderRow(c, false, ctxFor(c), tree))}
            </FolderRow>
          ))}
          {draggingFiled ? (
            <p className="mx-1 my-1 rounded-lg border border-dashed border-primary/40 px-2 py-1.5 text-center text-[11px] text-muted-foreground">
              {t("sidebar.folders.drop_here")}
            </p>
          ) : null}
          {loose.map((c) => renderRow(c, false, ctxFor(c), tree))}
          {chats.length === 0 && visibleFolders.length === 0 && !creating ? (
            <p className="px-2.5 py-1 text-xs text-muted-foreground">{t("sidebar.project_no_chats")}</p>
          ) : null}
          {showShared ? (() => {
            const shared = (data?.sharedChats ?? []).filter(matches);
            if (!shared.length) return null;
            return (
              <div className="mt-1 border-t border-sidebar-border/70 pt-1">
                <p className="flex items-center gap-1.5 px-2.5 py-1 text-[11px] font-medium text-muted-foreground">
                  {t("collab.shared_chats_title") || "Chat condivise"}
                  <span className="tabular-nums">{shared.length}</span>
                </p>
                {shared.map((c) => (
                  <button
                    key={c.id}
                    type="button"
                    onClick={() => router.push(`/c/${c.id}`)}
                    className="focus-ring flex w-full items-center gap-2 rounded-xl px-2.5 py-1.5 text-left text-[13px] text-foreground/80 transition hover:bg-muted/60 hover:text-foreground dark:hover:bg-white/[0.06]"
                    title={c.title || undefined}
                  >
                    <MessageSquare className="h-3.5 w-3.5 shrink-0 text-primary/80" aria-hidden />
                    <span className="min-w-0 flex-1 truncate">
                      {c.title || t("projects_ws.untitled_chat") || "—"}
                    </span>
                    {/* Author as initials: a full name would squeeze the title. */}
                    {c.is_owner ? null : (
                      <span
                        className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-muted text-[9px] font-bold text-muted-foreground dark:bg-zinc-800"
                        title={c.owner?.display_name || undefined}
                      >
                        {initials(c.owner?.display_name || "?")}
                      </span>
                    )}
                  </button>
                ))}
              </div>
            );
          })() : null}
        </>
      )}
    </div>
  );
}

type ConversationRowProps = {
  conv: ConversationSummary;
  currentId: string;
  isFavorite: boolean;
  onSelectConversation?: (id: string) => void;
  onDeleteConversation?: (id: string) => void;
  onRenameConversation?: (id: string, newTitle: string) => void;
  onToggleFavorite?: (id: string, isFav: boolean) => void;
  onRefresh: () => void;
  /** Folder menu + drag source; absent (or null) on rows that follow a parent. */
  folderCtx?: RowFolderCtx | null;
  /**
   * Branch drawn under the chat it was forked from: follows its parent (no
   * pin). The corner arrow is shown on every branch (`conv.forked_from_id`).
   */
  nestedBranch?: boolean;
};

/**
 * Draws one chat row of a list, with its branches nested below.
 *
 * @param ctx folder context of the row (`null` = none: nested branches).
 * @param tree branch tree of the list being drawn (`lib/sidebar/branch-tree.ts`).
 */
export type RenderRow = (
  c: ConversationSummary,
  favorite: boolean,
  ctx?: RowFolderCtx | null,
  tree?: BranchTree,
) => React.ReactNode;

/**
 * Inline text field used to create or rename a folder.
 *
 * `onSubmit` may reject (e.g. duplicate name): the error is shown below the
 * field and the field stays open so the user can fix the name.
 */
function FolderNameInput({
  initial = "",
  placeholder,
  onSubmit,
  onCancel,
}: {
  initial?: string;
  placeholder?: string;
  onSubmit: (name: string) => Promise<void>;
  onCancel: () => void;
}) {
  const t = useT();
  const [value, setValue] = useState(initial);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const submit = async () => {
    const name = value.trim();
    if (!name) {
      onCancel();
      return;
    }
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await onSubmit(name);
    } catch (err) {
      setError(folderErrorMessage(err, t));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="mb-0.5">
      <div className="flex items-center gap-1.5 rounded-xl border border-primary/30 bg-muted/40 px-2.5 py-1.5 shadow-[0_0_12px_rgba(var(--primary-rgb),0.08)]">
        <Folder className="h-4 w-4 shrink-0 fill-amber-400/60 text-amber-500" aria-hidden />
        <input
          type="text"
          value={value}
          maxLength={128}
          placeholder={placeholder}
          aria-label={placeholder}
          onChange={(e) => setValue(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              void submit();
            } else if (e.key === "Escape") {
              e.preventDefault();
              onCancel();
            }
          }}
          className="min-w-0 flex-1 bg-transparent text-[0.929em] text-foreground placeholder:text-muted-foreground/70 focus:outline-none"
          autoFocus
          disabled={busy}
        />
        <button
          type="button"
          onClick={() => void submit()}
          className="rounded p-0.5 text-emerald-500 hover:text-emerald-400"
          title={t("btn.save")}
          aria-label={t("btn.save")}
        >
          <Check size={14} />
        </button>
        <button
          type="button"
          onClick={onCancel}
          className="rounded p-0.5 text-muted-foreground hover:text-foreground"
          title={t("btn.cancel")}
          aria-label={t("btn.cancel")}
        >
          <X size={14} />
        </button>
      </div>
      {error ? (
        <p role="alert" className="px-3 pt-1 text-[11px] text-rose-500">
          {error}
        </p>
      ) : null}
    </div>
  );
}

/**
 * One sidebar folder: a collapsible header (also a drop target for dragged
 * chats) with count badge and rename/delete menu, and its chats below.
 */
function FolderRow({
  folder,
  open,
  loaded,
  isDropTarget,
  onToggle,
  onRename,
  onDelete,
  dropProps,
  children,
}: {
  folder: ChatFolder;
  open: boolean;
  /** False while an expanded folder's chats are being fetched for the first time. */
  loaded: boolean;
  isDropTarget: boolean;
  onToggle: () => void;
  onRename: (name: string) => Promise<void>;
  onDelete: () => void;
  dropProps: ReturnType<typeof dropZoneProps>;
  children: React.ReactNode;
}) {
  const t = useT();
  const [menuOpen, setMenuOpen] = useState(false);
  const [renaming, setRenaming] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const hasChildren = React.Children.count(children) > 0;
  const Icon = open ? FolderOpen : Folder;

  if (renaming) {
    return (
      <FolderNameInput
        initial={folder.name}
        placeholder={t("sidebar.folders.name_placeholder")}
        onSubmit={async (name) => {
          if (name !== folder.name) await onRename(name);
          setRenaming(false);
        }}
        onCancel={() => setRenaming(false)}
      />
    );
  }

  if (confirmDelete) {
    return (
      <div className="flex items-center justify-between gap-1 rounded-xl border border-rose-500/20 bg-rose-500/10 px-3 py-2 animate-in fade-in zoom-in-95 duration-150">
        <span className="min-w-0 text-xs font-medium text-rose-400/90">{t("sidebar.folders.delete_confirm")}</span>
        <div className="flex shrink-0 items-center gap-1">
          <button
            type="button"
            onClick={() => {
              setConfirmDelete(false);
              onDelete();
            }}
            className="rounded-lg bg-rose-500 px-2 py-0.5 text-[0.714em] font-semibold uppercase tracking-wider text-white shadow-sm transition-all duration-150 hover:bg-rose-600"
          >
            {t("btn.yes")}
          </button>
          <button
            type="button"
            onClick={() => setConfirmDelete(false)}
            className="rounded-lg bg-muted px-1.5 py-0.5 text-[0.714em] font-semibold uppercase tracking-wider text-foreground transition-all duration-150 hover:bg-muted/80"
          >
            {t("btn.no")}
          </button>
        </div>
      </div>
    );
  }

  return (
    <div>
      {/* Windows-explorer look: yellow folder icon, amber gradient when open,
          on hover and (stronger) when a dragged chat hovers it. */}
      <div
        {...dropProps}
        className={cn(
          "group relative flex items-center gap-1 rounded-xl border px-1.5 py-1 text-xs sm:text-[13px] transition-all duration-200 ease-out",
          isDropTarget
            ? "border-amber-400/60 bg-gradient-to-r from-amber-400/30 via-amber-400/10 to-transparent text-foreground shadow-[0_0_14px_rgba(251,191,36,0.18)]"
            : menuOpen
              ? "border-amber-400/25 bg-gradient-to-r from-amber-400/20 to-transparent text-foreground"
              : open
                ? "border-transparent bg-gradient-to-r from-amber-400/12 to-transparent text-foreground hover:from-amber-400/20"
                : "border-transparent text-foreground/85 hover:bg-gradient-to-r hover:from-amber-400/15 hover:to-transparent hover:text-foreground",
        )}
      >
        <button
          type="button"
          onClick={onToggle}
          aria-expanded={open}
          className="flex min-w-0 flex-1 items-center gap-1.5 rounded-lg px-1 py-0.5 text-left"
          title={folder.name}
        >
          <ChevronRight
            className={cn("h-3 w-3 shrink-0 text-muted-foreground/70 transition-transform duration-200", open && "rotate-90")}
            aria-hidden
          />
          <Icon
            className={cn(
              "h-4 w-4 shrink-0 fill-amber-400/85 text-amber-500 drop-shadow-[0_1px_1px_rgba(0,0,0,0.25)] transition-transform duration-200",
              isDropTarget && "scale-110",
            )}
            aria-hidden
          />
          <span className="truncate font-medium">{folder.name}</span>
        </button>
        <span
          className="shrink-0 rounded-full bg-amber-400/10 px-1.5 text-[10.5px] font-semibold tabular-nums text-amber-600 dark:text-amber-300/90"
          title={t("sidebar.folders.count", { count: folder.conversation_count })}
        >
          {folder.conversation_count}
        </span>
        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation();
            setMenuOpen((v) => !v);
          }}
          className={cn(
            "rounded-lg p-1 transition-all",
            menuOpen
              ? "bg-muted/80 text-foreground opacity-100"
              : "text-muted-foreground opacity-0 hover:bg-muted/80 hover:text-foreground focus-visible:opacity-100 group-hover:opacity-100",
          )}
          title={t("sidebar.folders.options")}
          aria-label={t("sidebar.folders.options")}
        >
          <MoreHorizontal className="h-3.5 w-3.5" />
        </button>

        {menuOpen ? (
          <>
            <div
              className="fixed inset-0 z-40"
              aria-hidden
              onClick={(e) => {
                e.stopPropagation();
                setMenuOpen(false);
              }}
            />
            <div className="absolute right-0 top-full z-50 mt-1 w-44 rounded-2xl border border-border bg-popover p-1.5 text-popover-foreground shadow-2xl animate-in fade-in-0 zoom-in-95 duration-150">
              <button
                type="button"
                onClick={() => {
                  setMenuOpen(false);
                  setRenaming(true);
                }}
                className="flex w-full items-center gap-2 rounded-xl px-2.5 py-2 text-left text-xs font-medium text-muted-foreground transition-colors hover:bg-primary/10 hover:text-foreground dark:hover:bg-white/10"
              >
                <Edit3 size={13} className="shrink-0 opacity-80" />
                <span>{t("sidebar.rename")}</span>
              </button>
              <button
                type="button"
                onClick={() => {
                  setMenuOpen(false);
                  setConfirmDelete(true);
                }}
                className="flex w-full items-center gap-2 rounded-xl px-2.5 py-2 text-left text-xs font-medium text-rose-500 transition-colors hover:bg-rose-500/10 hover:text-rose-400"
              >
                <Trash2 size={13} className="shrink-0" />
                <span>{t("sidebar.folders.delete")}</span>
              </button>
            </div>
          </>
        ) : null}
      </div>

      {open ? (
        <div className="mb-1 ml-[18px] mt-0.5 space-y-0.5 border-l border-amber-400/25 pl-1.5">
          {hasChildren ? (
            children
          ) : (
            <p className="px-2 py-1 text-[11px] text-muted-foreground">
              {loaded ? t("sidebar.folders.empty") : "…"}
            </p>
          )}
        </div>
      ) : null}
    </div>
  );
}

/**
 * One chat row (title, dropdown toggle, "⋯" menu with rename, folder,
 * favorite and delete), then everything that hangs from the chat, opened and
 * closed together by one dropdown toggle (count = threads + branches):
 *
 * - its side threads, lazily loaded, small quote rows under a hairline guide;
 * - its branches (forks on message edit), full chat rows with a corner arrow.
 *
 * The dropdown opens on its own while it holds the open chat (`autoExpand`).
 * Exported for the project page chat tree.
 */
export function ConversationRow({
  userId,
  autoExpand = false,
  branches,
  branchCount = 0,
  ...props
}: ConversationRowProps & {
  userId: string;
  /** Open the dropdown by default: it holds the open chat (thread or branch). */
  autoExpand?: boolean;
  /** Rendered branch rows (`renderRow` recursion), drawn below the threads. */
  branches?: React.ReactNode;
  /** Number of direct branches (rows in `branches`), for the toggle count. */
  branchCount?: number;
}) {
  const t = useT();
  const token = useStoredToken();
  const { conv, currentId, onSelectConversation } = props;
  // True while this chat runs a turn (here, in another tab or from a channel).
  const processing = useConversationStreaming(conv.id, userId, token);
  const threadCount = conv.thread_count ?? 0;
  const total = threadCount + branchCount;
  // A click pins the user's choice, but only for the `autoExpand` value it was
  // made against: when the open chat moves in (e.g. a new branch was just
  // forked) or out, the row follows `autoExpand` again.
  const [choice, setChoice] = useState<{ open: boolean; auto: boolean } | null>(null);
  const expanded = choice && choice.auto === autoExpand ? choice.open : autoExpand;
  const [children, setChildren] = useState<SideThreadSummary[] | null>(null);

  // (Re)load when opened and whenever the parent's thread count or activity changes.
  useEffect(() => {
    if (!expanded || threadCount === 0) return;
    const ac = new AbortController();
    void listSideThreads(conv.id, userId, token, ac.signal).then((rows) => {
      if (!ac.signal.aborted) setChildren(rows);
    });
    return () => ac.abort();
  }, [expanded, threadCount, conv.id, conv.updated_at, userId, token]);

  // Labels name only what the dropdown holds (threads, branches or both).
  const toggleLabel =
    branchCount === 0
      ? t(expanded ? "sideThread.sidebar.collapse" : "sideThread.sidebar.expand")
      : threadCount === 0
        ? t(expanded ? "sidebar.branches_collapse" : "sidebar.branches_expand")
        : t(expanded ? "sidebar.nested_collapse" : "sidebar.nested_expand");
  const toggleTitle =
    branchCount === 0
      ? t("sideThread.sidebar.count", { count: threadCount })
      : threadCount === 0
        ? t("sidebar.branches_count", { count: branchCount })
        : t("sidebar.nested_count", { threads: threadCount, branches: branchCount });

  const toggle =
    total > 0 ? (
      <button
        type="button"
        onClick={(e) => {
          e.stopPropagation();
          setChoice({ open: !expanded, auto: autoExpand });
        }}
        aria-expanded={expanded}
        aria-label={toggleLabel}
        title={toggleTitle}
        className="flex shrink-0 items-center gap-0.5 rounded-md px-1 py-0.5 text-[11px] font-medium tabular-nums text-muted-foreground transition-colors hover:bg-muted/80 hover:text-foreground"
      >
        {total}
        <ChevronRight
          className={cn("h-3 w-3 transition-transform duration-200", expanded && "rotate-90")}
          aria-hidden
        />
      </button>
    ) : null;

  return (
    <div>
      <ConversationRowInner {...props} threadToggle={toggle} processing={processing} />
      {expanded && threadCount > 0 ? (
        <ul className="mb-1 ml-4 mt-0.5 space-y-0.5 border-l border-sidebar-border pl-2">
          {children === null ? (
            <li className="px-2 py-1 text-[11px] text-muted-foreground">…</li>
          ) : (
            children.map((th) => {
              const active = th.id === currentId;
              const label = th.title?.trim() || th.anchor.quote;
              return (
                <li key={th.id}>
                  <Link
                    href={`/c/${th.id}`}
                    onClick={(e) => {
                      if (onSelectConversation) {
                        e.preventDefault();
                        onSelectConversation(th.id);
                      }
                    }}
                    title={label}
                    aria-current={active ? "page" : undefined}
                    className={cn(
                      "flex items-center gap-1.5 rounded-lg px-2 py-1 text-xs transition-colors",
                      active
                        ? "bg-foreground/[0.07] font-medium text-foreground dark:bg-white/[0.09]"
                        : "text-foreground/70 hover:bg-muted/60 hover:text-foreground dark:hover:bg-white/[0.06]",
                    )}
                  >
                    <MessageSquareQuote className="h-3 w-3 shrink-0 opacity-70" aria-hidden />
                    <span className="truncate">{label}</span>
                  </Link>
                </li>
              );
            })
          )}
        </ul>
      ) : null}
      {expanded && branches ? (
        // Below the threads, indented under the parent's title; each branch
        // row carries its own corner arrow, so no guide line (that one
        // belongs to side threads).
        <div className="ml-3 mt-0.5 space-y-0.5">{branches}</div>
      ) : null}
    </div>
  );
}

/** A branch created this recently plays the fork entrance once when it appears. */
const FRESH_BRANCH_MS = 15_000;

function isFreshBranch(createdAt?: string | null): boolean {
  if (!createdAt) return false;
  const created = Date.parse(createdAt.endsWith("Z") || createdAt.includes("+") ? createdAt : `${createdAt}Z`);
  return Number.isFinite(created) && Date.now() - created < FRESH_BRANCH_MS;
}

function ConversationRowInner({
  conv,
  currentId,
  isFavorite: favorite,
  onSelectConversation,
  onDeleteConversation,
  onRenameConversation,
  onToggleFavorite,
  onRefresh,
  threadToggle,
  folderCtx,
  nestedBranch = false,
  processing = false,
}: ConversationRowProps & {
  threadToggle?: React.ReactNode;
  /** The chat is running a turn: shows the live beacon + light sweep (globals.css). */
  processing?: boolean;
}) {
  const t = useT();
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editTitle, setEditTitle] = useState("");
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [menuOpen, setMenuOpen] = useState(false);
  /** "Export as PDF" dialog opened from the row menu. */
  const [exportOpen, setExportOpen] = useState(false);
  /**
   * Bounding rect of the "Cartella" item while its folder submenu is open
   * (null = closed). Opened on hover like the other nested menus (composer "+"
   * menu), or on click/tap as a touch and keyboard fallback.
   */
  const [moveAnchor, setMoveAnchor] = useState<DOMRect | null>(null);
  const closeMenu = () => {
    setMenuOpen(false);
    setMoveAnchor(null);
  };
  /** Hovering any other menu item closes the folder submenu. */
  const closeMoveSub = () => setMoveAnchor(null);

  const isActive = conv.id === currentId;
  const displayTitle = conv.title?.trim() || conv.id.slice(0, 16);
  const isBranch = Boolean(conv.forked_from_id);
  // Read once at mount: a branch just created by editing a message grows out
  // of its parent; rows loaded later (reload, scroll back) appear still.
  const [freshBranch] = useState(() => isBranch && isFreshBranch(conv.created_at));
  const isEditing = editingId === conv.id;
  const isConfirmingDelete = confirmDeleteId === conv.id;

  if (isEditing) {
    return (
      <div className="flex items-center gap-1.5 rounded-xl border border-primary/30 bg-muted/40 px-2.5 py-1.5 shadow-[0_0_12px_rgba(var(--primary-rgb),0.08)]">
        <input
          type="text"
          value={editTitle}
          onChange={(e) => setEditTitle(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              if (editTitle.trim()) {
                onRenameConversation?.(conv.id, editTitle.trim());
                void onRefresh();
              }
              setEditingId(null);
            } else if (e.key === "Escape") {
              e.preventDefault();
              setEditingId(null);
            }
          }}
          className="min-w-0 flex-1 bg-transparent text-[0.929em] text-foreground focus:outline-none"
          autoFocus
        />
        <button
          type="button"
          onClick={() => {
            if (editTitle.trim()) {
              onRenameConversation?.(conv.id, editTitle.trim());
              void onRefresh();
            }
            setEditingId(null);
          }}
          className="rounded p-0.5 text-emerald-500 hover:text-emerald-400"
          title={t("btn.save")}
        >
          <Check size={14} />
        </button>
        <button
          type="button"
          onClick={() => setEditingId(null)}
          className="rounded p-0.5 text-muted-foreground hover:text-foreground"
          title={t("btn.cancel")}
        >
          <X size={14} />
        </button>
      </div>
    );
  }

  if (isConfirmingDelete) {
    return (
      <div className="flex items-center justify-between rounded-xl border border-rose-500/20 bg-rose-500/10 px-3 py-2 text-rose-200 animate-in fade-in zoom-in-95 duration-150">
        <span className="truncate pr-1 text-xs font-medium text-rose-400/90">
          {t("sidebar.delete_confirm")}
        </span>
        <div className="flex shrink-0 items-center gap-1">
          <button
            type="button"
            onClick={() => {
              onDeleteConversation?.(conv.id);
              setConfirmDeleteId(null);
              void onRefresh();
            }}
            className="rounded-lg bg-rose-500 px-2 py-0.5 text-[0.714em] font-semibold uppercase tracking-wider text-white shadow-sm transition-all duration-150 hover:bg-rose-600"
          >
            {t("btn.yes")}
          </button>
          <button
            type="button"
            onClick={() => setConfirmDeleteId(null)}
            className="rounded-lg bg-muted px-1.5 py-0.5 text-[0.714em] font-semibold uppercase tracking-wider text-foreground transition-all duration-150 hover:bg-muted/80"
          >
            {t("btn.no")}
          </button>
        </div>
      </div>
    );
  }

  return (
    <div
      // Drag source for moving the chat into a folder of its scope (or out of it).
      draggable={Boolean(folderCtx) && !menuOpen && !exportOpen}
      onDragStart={(e) => {
        if (!folderCtx) return;
        e.dataTransfer.setData(folderCtx.dragMime, conv.id);
        e.dataTransfer.effectAllowed = "move";
        folderCtx.onDragStart(conv.id);
      }}
      onDragEnd={() => folderCtx?.onDragEnd()}
      data-processing={processing ? "" : undefined}
      className={cn(
        "group relative flex items-center gap-2 rounded-xl px-2.5 py-1.5 text-xs sm:text-[13px] transition-colors duration-200 ease-out",
        freshBranch && "chat-branch-in",
        // Selected chat: a quiet neutral tint (no brand-red wash). The brand
        // colour is kept for the one state that needs attention: processing.
        isActive || menuOpen
          ? "bg-foreground/[0.07] font-medium text-foreground dark:bg-white/[0.09]"
          : "text-foreground/80 hover:text-foreground hover:bg-muted/60 dark:hover:bg-white/[0.06]",
        // Own stacking context so the sweep layer (-z-10) paints above the row tint.
        processing && "isolate",
      )}
    >
      {processing ? (
        // Faint band of light crossing the row while the chat works. A separate
        // clipped layer, so the row itself never clips its options menu.
        <span aria-hidden className="chat-row-sweep pointer-events-none absolute inset-0 -z-10 overflow-hidden rounded-[inherit]" />
      ) : null}
      <Link
        href={`/c/${conv.id}`}
        // The row is the drag source: without this the browser would drag the URL.
        draggable={false}
        onClick={(e) => {
          if (onSelectConversation) {
            e.preventDefault();
            onSelectConversation(conv.id);
          }
        }}
        className="flex min-w-0 flex-1 items-center gap-2 text-left"
        title={processing ? `${displayTitle} · ${t("sidebar.processing")}` : displayTitle}
      >
        {isBranch ? (
          // Fork connector: the branch leaves its parent chat down and to the right.
          <CornerDownRight
            className={cn(
              "h-3.5 w-3.5 shrink-0 text-muted-foreground/70",
              freshBranch && "chat-branch-arrow",
            )}
            aria-label={t("sidebar.branch")}
          />
        ) : null}
        {processing ? (
          // Live beacon: brand dot with a breathing halo (static under reduced motion).
          <span className="chat-live-dot" title={t("sidebar.processing")}>
            <span className="sr-only">{t("sidebar.processing")}</span>
          </span>
        ) : null}
        {favorite ? (
          <Pin className="h-3.5 w-3.5 shrink-0 -rotate-45 text-muted-foreground" aria-hidden />
        ) : null}
        {conv.metadata?.source === "whatsapp" ? (
          <span className="shrink-0" title={t("sidebar.from_whatsapp")}>
            <WhatsAppIcon label={t("sidebar.from_whatsapp")} />
          </span>
        ) : null}
        {conv.metadata?.source === "telegram" ? (
          <span className="shrink-0" title={t("sidebar.from_telegram")}>
            <TelegramIcon label={t("sidebar.from_telegram")} />
          </span>
        ) : null}
        {/* Run of an automation (project page list): clock icon + job name on hover. */}
        {conv.metadata?.source === "scheduled_job" ? (
          <span
            className="shrink-0 text-muted-foreground"
            title={
              conv.metadata?.cron_job_name
                ? t("sidebar.from_schedule_named", { name: String(conv.metadata.cron_job_name) })
                : t("sidebar.from_schedule")
            }
          >
            <CalendarClock
              className="h-3.5 w-3.5"
              aria-label={t("sidebar.from_schedule")}
            />
          </span>
        ) : null}
        <span className="truncate transition-transform duration-200 group-hover:translate-x-0.5">{displayTitle}</span>
      </Link>
      {threadToggle}

      <div className={cn("flex items-center gap-0.5 transition-opacity duration-200", menuOpen ? "opacity-100" : "opacity-0 group-hover:opacity-100")}>
        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation();
            if (menuOpen) closeMenu();
            else setMenuOpen(true);
          }}
          className={cn(
            "rounded-lg p-1 transition-colors",
            menuOpen ? "bg-muted/80 text-foreground" : "text-muted-foreground hover:bg-muted/80 hover:text-foreground"
          )}
          title={t("sidebar.chat_options")}
          aria-label={t("sidebar.chat_options")}
        >
          <MoreHorizontal className="h-3.5 w-3.5" />
        </button>
      </div>

      {menuOpen ? (
        <>
          <div
            className="fixed inset-0 z-40"
            aria-hidden
            onClick={(e) => {
              e.stopPropagation();
              closeMenu();
            }}
          />
          <div className="absolute right-0 top-full z-50 mt-1 w-52 rounded-2xl border border-border bg-popover p-1.5 text-popover-foreground shadow-2xl animate-in fade-in-0 zoom-in-95 duration-150">
            {/* Pin / unpin ("Fissate" section; stored as `metadata.favorite`).
                Project chats have no pinned list, so no entry there. */}
            {folderCtx?.hideFavorite || nestedBranch ? null : (
              <button
                type="button"
                onMouseEnter={closeMoveSub}
                onClick={(e) => {
                  e.stopPropagation();
                  onToggleFavorite?.(conv.id, favorite);
                  void onRefresh();
                  closeMenu();
                }}
                className="flex w-full items-center gap-2 rounded-xl px-2.5 py-2 text-left text-xs font-medium text-muted-foreground hover:bg-primary/10 hover:text-foreground dark:hover:bg-white/10 transition-colors"
              >
                {favorite ? (
                  <PinOff size={13} className="shrink-0 opacity-80" />
                ) : (
                  <Pin size={13} className="shrink-0 opacity-80" />
                )}
                <span>{favorite ? t("sidebar.remove_favorite") : t("sidebar.add_favorite")}</span>
              </button>
            )}
            <button
              type="button"
              onMouseEnter={closeMoveSub}
              onClick={(e) => {
                e.stopPropagation();
                setEditingId(conv.id);
                setEditTitle(conv.title || "");
                closeMenu();
              }}
              className="flex w-full items-center gap-2 rounded-xl px-2.5 py-2 text-left text-xs font-medium text-muted-foreground hover:bg-primary/10 hover:text-foreground dark:hover:bg-white/10 transition-colors"
            >
              <Edit3 size={13} className="shrink-0 opacity-80" />
              <span>{t("sidebar.rename")}</span>
            </button>
            {folderCtx ? (
              <button
                type="button"
                aria-haspopup="menu"
                aria-expanded={moveAnchor !== null}
                // Hover opens the folder submenu, as in the other nested menus.
                onMouseEnter={(e) => setMoveAnchor(e.currentTarget.getBoundingClientRect())}
                // Click/tap opens it too (touch and keyboard have no hover). It
                // never toggles closed: on desktop hover has already opened it.
                onClick={(e) => {
                  e.stopPropagation();
                  setMoveAnchor(e.currentTarget.getBoundingClientRect());
                }}
                className={cn(
                  "flex w-full items-center gap-2 rounded-xl px-2.5 py-2 text-left text-xs font-medium transition-colors hover:bg-primary/10 hover:text-foreground dark:hover:bg-white/10",
                  moveAnchor ? "bg-primary/10 text-foreground dark:bg-white/10" : "text-muted-foreground",
                )}
              >
                <Folder size={13} className="shrink-0 opacity-80" />
                <span className="flex-1">{t("sidebar.folders.menu_item")}</span>
                <ChevronRight size={12} className="shrink-0 opacity-60" />
              </button>
            ) : null}
            <button
              type="button"
              onMouseEnter={closeMoveSub}
              onClick={(e) => {
                e.stopPropagation();
                setExportOpen(true);
                closeMenu();
              }}
              className="flex w-full items-center gap-2 rounded-xl px-2.5 py-2 text-left text-xs font-medium text-muted-foreground hover:bg-primary/10 hover:text-foreground dark:hover:bg-white/10 transition-colors"
            >
              <FileDown size={13} className="shrink-0 opacity-80" />
              <span>{t("chat_export.action")}</span>
            </button>
            <button
              type="button"
              onMouseEnter={closeMoveSub}
              onClick={(e) => {
                e.stopPropagation();
                setConfirmDeleteId(conv.id);
                closeMenu();
              }}
              className="flex w-full items-center gap-2 rounded-xl px-2.5 py-2 text-left text-xs font-medium text-rose-500 hover:bg-rose-500/10 hover:text-rose-400 transition-colors"
            >
              <Trash2 size={13} className="shrink-0" />
              <span>{t("sidebar.delete")}</span>
            </button>
          </div>
          {folderCtx && moveAnchor ? (
            <FolderSubmenu
              anchor={moveAnchor}
              folders={folderCtx.folders}
              currentFolderId={folderCtx.folderId}
              onPick={(folderId) => {
                closeMenu();
                folderCtx.onMove(conv.id, folderId);
              }}
              onCreate={async (name) => {
                await folderCtx.onCreateAndMove(conv.id, name);
                closeMenu();
              }}
              onDismiss={closeMoveSub}
            />
          ) : null}
        </>
      ) : null}
      {exportOpen ? (
        <ExportChatDialog conversationId={conv.id} title={displayTitle} onClose={() => setExportOpen(false)} />
      ) : null}
    </div>
  );
}
