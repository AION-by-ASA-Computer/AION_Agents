"use client";

/**
 * "Progetti" section of the chat-ui sidebar: data and mutations for
 * ThreadSidebar.
 *
 * - The project list (`GET /v1/projects`) is reloaded whenever the main
 *   conversation list changes (`items` identity): sending a message in a
 *   project chat refreshes the threads, so the order follows the activity.
 *   Projects are sorted by `last_activity_at` (the caller's latest chat or the
 *   project's own update); the sidebar shows the first `RECENT_PROJECTS`.
 * - A project's content (the caller's own chats + their project folders) is
 *   fetched only while the project is expanded, and again on every `items`
 *   change or mutation, exactly like the classic folders (use-chat-folders.ts).
 * - Expanded projects and expanded project folders are per-browser
 *   conveniences kept in localStorage.
 *
 * Disabled (no requests) without the `projects` chat feature.
 */

import { useCallback, useEffect, useId, useMemo, useState } from "react";

import type { ChatFolder, ConversationSummary } from "@/lib/api/aion";
import { randomUUID } from "@/lib/uuid";
import {
  createProjectConversation,
  createProjectFolder,
  deleteProjectFolder,
  listProjectConversations,
  listProjectFolders,
  listSharedProjectConversations,
  listProjects,
  moveProjectConversation,
  PROJECTS_CHANGED_EVENT,
  renameProjectFolder,
  ProjectsError,
  type Project,
} from "@/lib/api/projects";

/** How many projects the sidebar lists (the rest are on the /projects page). */
export const RECENT_PROJECTS = 3;

const EXPANDED_PROJECTS_KEY = "aion-sidebar-projects-expanded";
const EXPANDED_FOLDERS_KEY = "aion-sidebar-project-folders-expanded";

function readList(key: string): string[] {
  try {
    const raw = localStorage.getItem(key);
    const parsed: unknown = raw ? JSON.parse(raw) : [];
    return Array.isArray(parsed) ? parsed.filter((x): x is string => typeof x === "string") : [];
  } catch {
    return [];
  }
}

function writeList(key: string, ids: string[]): void {
  try {
    localStorage.setItem(key, JSON.stringify(ids));
  } catch {
    /* private mode / blocked storage: expansion just is not remembered */
  }
}

/** Toggle `id` in a remembered list; `open` forces a state. */
function toggled(prev: string[], id: string, open: boolean | undefined, key: string): string[] {
  const isOpen = prev.includes(id);
  const want = open ?? !isOpen;
  if (want === isOpen) return prev;
  const next = want ? [...prev, id] : prev.filter((x) => x !== id);
  writeList(key, next);
  return next;
}

/**
 * In-page sync between the two views of a project's chat tree: the sidebar
 * "Progetti" section (`useSidebarProjects`) and the project page
 * (`useProjectChatTree`). Folder changes and chat moves do not touch the main
 * conversation list, so without this the other view stayed stale until a
 * reload. Each hook instance tags its events with its own `source` and ignores
 * its own ones (it has already reloaded).
 */
const TREE_CHANGED_EVENT = "aion-project-tree-changed";

type TreeChangedDetail = {
  /** Hook instance that made the change. */
  source: string;
  /** "content": folders / chats changed; "expanded": a folder was opened or closed. */
  kind: "content" | "expanded";
  /** Project whose content changed (absent for "expanded"). */
  slug?: string;
};

function emitTreeChanged(detail: TreeChangedDetail): void {
  if (typeof window === "undefined") return;
  window.dispatchEvent(new CustomEvent<TreeChangedDetail>(TREE_CHANGED_EVENT, { detail }));
}

/**
 * Subscribes to the tree changes made by the *other* hook instances.
 * `onContent(slug)` reloads that project's content; `onExpanded` re-reads the
 * shared open-folders list from localStorage.
 */
function useTreeChangedListener(
  source: string,
  onContent: (slug: string) => void,
  onExpanded: () => void,
): void {
  useEffect(() => {
    const handler = (ev: Event) => {
      const detail = (ev as CustomEvent<TreeChangedDetail>).detail;
      if (!detail || detail.source === source) return;
      if (detail.kind === "expanded") onExpanded();
      else if (detail.slug) onContent(detail.slug);
    };
    window.addEventListener(TREE_CHANGED_EVENT, handler);
    return () => window.removeEventListener(TREE_CHANGED_EVENT, handler);
  }, [source, onContent, onExpanded]);
}

/** Loaded content of one expanded project. */
export type SidebarProjectContent = {
  folders: ChatFolder[];
  /** The caller's chats of the project, shaped like sidebar rows. */
  chats: ConversationSummary[];
  /** Chats shared with every member of the project (`visibility=project`). */
  sharedChats: ConversationSummary[];
};

/** Most recent first; projects never used fall back to their own update time. */
function activityKey(p: Project): string {
  return p.last_activity_at || p.updated_at || p.created_at || "";
}

export function useSidebarProjects({
  userId,
  token,
  enabled,
  items,
}: {
  userId: string;
  token?: string | null;
  /** The `projects` chat feature: false = no request, empty section. */
  enabled: boolean;
  /** Main sidebar list: its reloads drive the refresh of projects and contents. */
  items: ConversationSummary[];
}) {
  const [projects, setProjects] = useState<Project[]>([]);
  const [expanded, setExpanded] = useState<string[]>(() =>
    typeof window === "undefined" ? [] : readList(EXPANDED_PROJECTS_KEY),
  );
  const [expandedFolders, setExpandedFolders] = useState<string[]>(() =>
    typeof window === "undefined" ? [] : readList(EXPANDED_FOLDERS_KEY),
  );
  const [content, setContent] = useState<Record<string, SidebarProjectContent>>({});
  /** Bumped after each mutation to reload the expanded projects. */
  const [version, setVersion] = useState(0);
  /** Bumped when the project list itself must be reloaded (see below). */
  const [listVersion, setListVersion] = useState(0);
  const source = useId();

  // Reload the list when a project changes in this tab (rename, create,
  // delete, members: `PROJECTS_CHANGED_EVENT` from lib/api/projects) and when
  // the tab comes back to the foreground (changes made by other members or in
  // another tab while it was hidden).
  useEffect(() => {
    if (!enabled) return;
    const bump = () => {
      setListVersion((v) => v + 1);
      setVersion((v) => v + 1);
    };
    const onVisible = () => {
      if (document.visibilityState === "visible") bump();
    };
    window.addEventListener(PROJECTS_CHANGED_EVENT, bump);
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      window.removeEventListener(PROJECTS_CHANGED_EVENT, bump);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [enabled]);

  // Project list, refreshed with the main list (activity order changes) and
  // on the project changes above.
  useEffect(() => {
    if (!enabled || !userId) return;
    let cancelled = false;
    listProjects(userId, token)
      .then((rows) => {
        if (!cancelled) setProjects(rows);
      })
      .catch(() => undefined); // sidebar keeps working without the section
    return () => {
      cancelled = true;
    };
  }, [enabled, userId, token, items, listVersion]);

  // Content of expanded projects (chats + folders), refreshed like the list.
  // Each project is loaded on its own: one failure (a project deleted or left
  // while it was remembered as expanded in localStorage answers 404) must not
  // discard the others, which stayed stuck on the "…" placeholder otherwise.
  useEffect(() => {
    if (!enabled || !userId || expanded.length === 0) return;
    const ac = new AbortController();
    const loadOne = async (slug: string) => {
      const [folders, convs, shared] = await Promise.all([
        listProjectFolders(userId, slug, token, ac.signal),
        listProjectConversations(userId, slug, token),
        listSharedProjectConversations(userId, slug, token).catch(() => []),
      ]);
      // Chats never written to are skipped: they have no title yet (the
      // backend titles a chat from its first message) and only come from a
      // project-page launch abandoned after attaching a file. Runs of
      // automations stay on the project page only, like the classic
      // scheduled chats that the "Chat" section hides.
      return {
        folders,
        chats: toSidebarChats(convs).filter((c) => !isScheduledChat(c)),
        sharedChats: toSharedSidebarChats(shared),
      } satisfies SidebarProjectContent;
    };
    void Promise.allSettled(expanded.map(loadOne)).then((results) => {
      if (ac.signal.aborted) return;
      // Projects no longer visible to this user (deleted, or access lost).
      const gone = expanded.filter((_, i) => {
        const r = results[i];
        return (
          r.status === "rejected" &&
          r.reason instanceof ProjectsError &&
          (r.reason.status === 404 || r.reason.status === 403)
        );
      });
      setContent((prev) => {
        // Rebuild from the expanded projects only (collapsed ones drop their
        // cache); on a transient error keep the previous view of that project.
        const next: Record<string, SidebarProjectContent> = {};
        results.forEach((r, i) => {
          const slug = expanded[i];
          if (r.status === "fulfilled") next[slug] = r.value;
          else if (!gone.includes(slug) && prev[slug]) next[slug] = prev[slug];
        });
        return next;
      });
      // Forget projects that no longer exist for this user, so they are not
      // requested again at every refresh.
      if (gone.length > 0) {
        setExpanded((prev) => {
          const next = prev.filter((slug) => !gone.includes(slug));
          writeList(EXPANDED_PROJECTS_KEY, next);
          return next;
        });
      }
    });
    return () => ac.abort();
  }, [enabled, userId, token, expanded, items, version]);

  const sorted = useMemo(
    () => [...projects].sort((a, b) => activityKey(b).localeCompare(activityKey(a))),
    [projects],
  );

  const toggleProject = useCallback((slug: string, open?: boolean) => {
    setExpanded((prev) => toggled(prev, slug, open, EXPANDED_PROJECTS_KEY));
  }, []);

  const toggleFolder = useCallback(
    (folderId: string, open?: boolean) => {
      setExpandedFolders((prev) => toggled(prev, folderId, open, EXPANDED_FOLDERS_KEY));
      emitTreeChanged({ source, kind: "expanded" });
    },
    [source],
  );

  /** Reloads the expanded projects and tells the project page that `slug` changed. */
  const reload = useCallback(
    (slug: string) => {
      setVersion((v) => v + 1);
      emitTreeChanged({ source, kind: "content", slug });
    },
    [source],
  );

  // Changes made on the project page: reload if that project is shown here.
  const onExternalContent = useCallback(
    (slug: string) => {
      if (expanded.includes(slug)) setVersion((v) => v + 1);
    },
    [expanded],
  );
  const onExternalExpanded = useCallback(() => setExpandedFolders(readList(EXPANDED_FOLDERS_KEY)), []);
  useTreeChangedListener(source, onExternalContent, onExternalExpanded);

  /** Creates a folder in the project and opens it; rethrows API errors (`ProjectsError`). */
  const createFolder = useCallback(
    async (slug: string, name: string) => {
      const folder = await createProjectFolder(userId, slug, name, token);
      toggleFolder(folder.id, true);
      reload(slug);
      return folder;
    },
    [userId, token, toggleFolder, reload],
  );

  const renameFolder = useCallback(
    async (slug: string, folderId: string, name: string) => {
      await renameProjectFolder(userId, slug, folderId, name, token);
      reload(slug);
    },
    [userId, token, reload],
  );

  const removeFolder = useCallback(
    async (slug: string, folderId: string) => {
      await deleteProjectFolder(userId, slug, folderId, token);
      reload(slug);
    },
    [userId, token, reload],
  );

  /**
   * Files a project chat; the row moves at once (optimistic) and the content
   * is reloaded afterwards. On API errors the reload restores the server view
   * and the error is rethrown for the caller to show.
   */
  const moveChat = useCallback(
    async (slug: string, conversationId: string, folderId: string | null) => {
      setContent((prev) => {
        const cur = prev[slug];
        if (!cur) return prev;
        return {
          ...prev,
          [slug]: {
            ...cur,
            chats: cur.chats.map((c) => (c.id === conversationId ? { ...c, folder_id: folderId } : c)),
          },
        };
      });
      try {
        await moveProjectConversation(userId, slug, conversationId, folderId, token);
      } finally {
        reload(slug);
      }
    },
    [userId, token, reload],
  );

  /**
   * "+" of a project row: creates an empty chat of the project right away
   * (`POST /v1/projects/<slug>/conversations` with a browser-chosen id, the
   * project's default agent) and returns its id; the caller opens it like
   * "Nuova conversazione" opens a classic chat. The chat stays out of the
   * sidebar list until its first message (untitled chats are skipped), so an
   * abandoned "+" leaves no visible row. Creating it now also lets the agent
   * warm up while the user types.
   */
  const newChat = useCallback(
    async (slug: string): Promise<string> => {
      const id = randomUUID();
      await createProjectConversation(userId, slug, token, null, id);
      return id;
    },
    [userId, token],
  );

  return {
    /** Every project of the caller, most recently used first. */
    projects: sorted,
    newChat,
    expanded,
    expandedFolders,
    content,
    toggleProject,
    toggleFolder,
    createFolder,
    renameFolder,
    removeFolder,
    moveChat,
  };
}

export type SidebarProjectsApi = ReturnType<typeof useSidebarProjects>;

/**
 * Folder / move operations the project chat tree needs (`ProjectTreeBody` in
 * ThreadSidebar). `useSidebarProjects` and `useProjectChatTree` both provide
 * them, so the sidebar and the project page share one tree.
 */
export type ProjectTreeOps = Pick<
  SidebarProjectsApi,
  "expandedFolders" | "toggleFolder" | "createFolder" | "renameFolder" | "removeFolder" | "moveChat"
>;

/** True for the chats created by a scheduled job (automation run). */
export function isScheduledChat(c: ConversationSummary): boolean {
  return c.metadata?.source === "scheduled_job";
}

/**
 * Chats never written to are skipped (no title yet, abandoned launches).
 * The origin (`source`, e.g. `scheduled_job`) goes into `metadata`, where
 * `ConversationRow` reads it to show the automation icon.
 */
function toSidebarChats(convs: Awaited<ReturnType<typeof listProjectConversations>>): ConversationSummary[] {
  return convs
    .filter((c) => c.message_count > 0)
    .map((c) => ({
      id: c.id,
      title: c.title,
      profile_slug: c.profile_slug ?? "",
      message_count: c.message_count,
      updated_at: c.updated_at,
      folder_id: c.folder_id ?? null,
      forked_from_id: c.forked_from_id ?? null,
      created_at: c.created_at ?? null,
      metadata: c.source
        ? { source: c.source, ...(c.cron_job_name ? { cron_job_name: c.cron_job_name } : {}) }
        : undefined,
    }));
}

/** Shared chats of a project, shaped like sidebar rows (read-only list). */
function toSharedSidebarChats(
  convs: Awaited<ReturnType<typeof listSharedProjectConversations>>,
): ConversationSummary[] {
  return convs
    .filter((c) => c.message_count > 0)
    .map((c) => ({
      id: c.id,
      title: c.title,
      profile_slug: c.profile_slug ?? "",
      message_count: c.message_count,
      updated_at: c.updated_at,
      folder_id: null,
      created_at: c.created_at ?? null,
      visibility: "project",
      is_owner: Boolean(c.is_owner),
      owner: c.owner ?? undefined,
    }));
}

/**
 * Chats + folders of one project for the project page
 * (`components/projects/ProjectChatTree.tsx`), with the same operations as
 * the sidebar. Reloaded whenever the main conversation list changes (`items`:
 * a delete / rename from either place refreshes it), after each mutation, and
 * as soon as the sidebar changes this project (folders, chat moves) through
 * the in-page tree event; its own mutations emit the same event so the
 * sidebar follows the page. Folder open state is shared with the sidebar
 * through the same localStorage key and kept in step by the same event.
 */
export function useProjectChatTree({
  userId,
  token,
  slug,
  items,
}: {
  userId: string;
  token?: string | null;
  slug: string;
  items: ConversationSummary[];
}) {
  const [content, setContent] = useState<SidebarProjectContent | undefined>(undefined);
  const [error, setError] = useState<string | null>(null);
  const [expandedFolders, setExpandedFolders] = useState<string[]>(() =>
    typeof window === "undefined" ? [] : readList(EXPANDED_FOLDERS_KEY),
  );
  const [version, setVersion] = useState(0);
  const source = useId();

  useEffect(() => {
    if (!userId || !slug) return;
    const ac = new AbortController();
    Promise.all([
      listProjectFolders(userId, slug, token, ac.signal),
      listProjectConversations(userId, slug, token),
      listSharedProjectConversations(userId, slug, token).catch(() => []),
    ])
      .then(([folders, convs, shared]) => {
        if (ac.signal.aborted) return;
        setContent({
          folders,
          chats: toSidebarChats(convs),
          sharedChats: toSharedSidebarChats(shared),
        });
        setError(null);
      })
      .catch((err: unknown) => {
        if (!ac.signal.aborted) setError(err instanceof Error ? err.message : String(err));
      });
    return () => ac.abort();
  }, [userId, token, slug, items, version]);

  /** Reloads this tree and tells the sidebar that the project changed. */
  const changed = useCallback(() => {
    setVersion((v) => v + 1);
    emitTreeChanged({ source, kind: "content", slug });
  }, [source, slug]);

  const toggleFolder = useCallback(
    (folderId: string, open?: boolean) => {
      setExpandedFolders((prev) => toggled(prev, folderId, open, EXPANDED_FOLDERS_KEY));
      emitTreeChanged({ source, kind: "expanded" });
    },
    [source],
  );

  // Changes made from the sidebar to this project: reload at once.
  const onExternalContent = useCallback(
    (changedSlug: string) => {
      if (changedSlug === slug) setVersion((v) => v + 1);
    },
    [slug],
  );
  const onExternalExpanded = useCallback(() => setExpandedFolders(readList(EXPANDED_FOLDERS_KEY)), []);
  useTreeChangedListener(source, onExternalContent, onExternalExpanded);

  const createFolder = useCallback(
    async (s: string, name: string) => {
      const folder = await createProjectFolder(userId, s, name, token);
      toggleFolder(folder.id, true);
      changed();
      return folder;
    },
    [userId, token, toggleFolder, changed],
  );

  const renameFolder = useCallback(
    async (s: string, folderId: string, name: string) => {
      await renameProjectFolder(userId, s, folderId, name, token);
      changed();
    },
    [userId, token, changed],
  );

  const removeFolder = useCallback(
    async (s: string, folderId: string) => {
      await deleteProjectFolder(userId, s, folderId, token);
      changed();
    },
    [userId, token, changed],
  );

  /** Optimistic move, then reload (restores the server view on errors, which are rethrown). */
  const moveChat = useCallback(
    async (s: string, conversationId: string, folderId: string | null) => {
      setContent((cur) =>
        cur
          ? { ...cur, chats: cur.chats.map((c) => (c.id === conversationId ? { ...c, folder_id: folderId } : c)) }
          : cur,
      );
      try {
        await moveProjectConversation(userId, s, conversationId, folderId, token);
      } finally {
        changed();
      }
    },
    [userId, token, changed],
  );

  return {
    /** undefined while the first load runs. */
    content,
    error,
    expandedFolders,
    toggleFolder,
    createFolder,
    renameFolder,
    removeFolder,
    moveChat,
  };
}
