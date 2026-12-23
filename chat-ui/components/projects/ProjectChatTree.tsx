"use client";

/**
 * "Le tue chat" of the project page (`ProjectWorkspace`): the caller's chats
 * of the project with their project folders, rendered with the very same
 * tree as the sidebar's "Progetti" section (`ProjectTreeBody` +
 * `ConversationRow` from ThreadSidebar). So everything done in the sidebar can
 * be done here too: create / rename / delete folders, drag chats between
 * folders or file them from the "⋯" menu, rename and delete chats.
 *
 * Data: `useProjectChatTree` (reloads when the shell's conversation list
 * changes, and exchanges an in-page event with the sidebar on every folder
 * change or chat move, so page and sidebar stay in sync both ways). Chat delete / rename go through the shell actions, exactly like in
 * the sidebar. Chats stay private (D3): each member sees only their own.
 */

import { useCallback, useState } from "react";
import { FolderPlus, MessageSquarePlus, Search } from "lucide-react";

import { ConversationRow, ProjectTreeBody, type RenderRow } from "@/components/layout/ThreadSidebar";
import type { ConversationSummary } from "@/lib/api/aion";
import { useStoredToken, useStoredUserId } from "@/lib/auth/use-stored-auth";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";
import { useShellActions } from "@/lib/shell/shell-context";
import { useProjectChatTree } from "@/lib/shell/use-sidebar-projects";
import { secondaryBtn, sectionCls } from "./project-ui";

/** Search box appears once the list is long enough to need it. */
const SEARCH_FROM = 6;

export function ProjectChatTree({
  slug,
  onNewChat,
}: {
  slug: string;
  /** Empty-state CTA: moves the focus to the composer at the top. */
  onNewChat: () => void;
}) {
  const t = useT();
  const userId = useStoredUserId();
  const token = useStoredToken();
  const actions = useShellActions();
  const tree = useProjectChatTree({
    userId,
    token,
    slug,
    items: actions.threads,
  });

  const [query, setQuery] = useState("");
  const [creating, setCreating] = useState(false);
  const [rowError, setRowError] = useState<string | null>(null);
  const [dropTarget, setDropTarget] = useState<string | undefined>(undefined);

  const q = query.trim().toLowerCase();
  const matches = useCallback(
    (c: ConversationSummary) => !q || (c.title || t("projects_ws.untitled_chat")).toLowerCase().includes(q),
    [q, t],
  );

  /**
   * Same row as the sidebar, wired to the same shell actions, with the
   * chat's branches nested below it (`tree` comes from ProjectTreeBody).
   */
  const renderRow: RenderRow = (c, _favorite, ctx, tree) => {
    const branches = tree?.branchesOf(c.id) ?? [];
    return (
      <ConversationRow
        key={c.id}
        conv={c}
        currentId={actions.currentId}
        isFavorite={false}
        onSelectConversation={actions.handleSelectConversation}
        onDeleteConversation={actions.handleDeleteConversation}
        onRenameConversation={actions.handleRenameConversation}
        onRefresh={actions.refreshThreads}
        userId={userId}
        folderCtx={ctx}
        nestedBranch={tree?.isNested(c) ?? false}
        // Open the dropdown on its own when the open chat is one of its branches.
        autoExpand={tree?.holds(c.id, [actions.currentId]) ?? false}
        branchCount={branches.length}
        branches={
          branches.length > 0 ? branches.map((br) => renderRow(br, false, null, tree)) : undefined
        }
      />
    );
  };

  const data = tree.content;
  const chatsCount = data?.chats.length ?? 0;
  const isEmpty = data !== undefined && chatsCount === 0 && data.folders.length === 0 && !creating;

  return (
    <section className="space-y-3" aria-labelledby="project-chats-title">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 id="project-chats-title" className="text-lg font-semibold tracking-tight text-foreground">
          {t("projects_ws.my_chats")}
          {chatsCount > 0 ? (
            <span className="ml-2 text-sm font-normal tabular-nums text-muted-foreground">{chatsCount}</span>
          ) : null}
        </h2>
        {!isEmpty ? (
          <button
            type="button"
            className={cn(secondaryBtn, "py-1.5")}
            onClick={() => {
              setRowError(null);
              setCreating(true);
            }}
          >
            <FolderPlus className="h-4 w-4" aria-hidden />
            {t("sidebar.folders.new")}
          </button>
        ) : null}
      </div>

      {tree.error ? (
        <div className="rounded-2xl border border-destructive/40 bg-destructive/10 px-4 py-3 text-xs text-destructive sm:text-sm">
          {tree.error}
        </div>
      ) : null}

      {isEmpty ? (
        <div className="flex flex-col items-center rounded-3xl border border-dashed border-border px-6 py-16 text-center dark:border-white/15">
          <div className="mb-4 flex h-12 w-12 items-center justify-center rounded-2xl border border-primary/20 bg-primary/10 text-primary">
            <MessageSquarePlus className="h-5 w-5" aria-hidden />
          </div>
          <h3 className="text-base font-semibold text-foreground">{t("projects_ws.chats_empty_title")}</h3>
          <p className="mt-1.5 max-w-[46ch] text-sm text-muted-foreground">{t("projects_ws.chats_empty_body")}</p>
          <button type="button" className={cn(secondaryBtn, "mt-6")} onClick={onNewChat}>
            <MessageSquarePlus className="h-4 w-4" aria-hidden />
            {t("projects_ws.start_first_chat")}
          </button>
        </div>
      ) : (
        <>
          {chatsCount >= SEARCH_FROM ? (
            <label className="flex items-center gap-2 rounded-xl border border-border/80 bg-background px-3 py-2 transition focus-within:border-zinc-400 focus-within:ring-2 focus-within:ring-zinc-400/20 dark:border-white/10 dark:bg-zinc-900/60">
              <Search className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden />
              <input
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder={t("projects_ws.search_chats")}
                aria-label={t("projects_ws.search_chats")}
                className="min-w-0 flex-1 bg-transparent text-sm outline-none placeholder:text-muted-foreground/80"
              />
            </label>
          ) : null}
          {/* The sidebar tree, on a page-sized surface. */}
          <div className={cn(sectionCls, "p-2")}>
            <ProjectTreeBody
              slug={slug}
              data={data}
              ops={tree}
              query={q}
              matches={matches}
              dropTarget={dropTarget}
              setDropTarget={setDropTarget}
              renderRow={renderRow}
              creating={creating}
              onCreatingChange={setCreating}
              error={rowError}
              onError={setRowError}
              className="min-h-10 rounded-2xl p-1"
              showShared={false}
            />
          </div>
        </>
      )}
      <p className="px-1 text-[11px] text-muted-foreground">{t("projects_ws.my_chats_private")}</p>
    </section>
  );
}
