"use client";

/**
 * Notes panel of the memory: personal memory ("Tu") or the shared memory of a
 * workspace project ("Progetto").
 *
 * Used by the memory dock (`components/memory/MemoryDockPanel.tsx`, both
 * scopes), by `UserMemoryNotesPanel` (personal scope re-export) and by the
 * "Memoria" dialog of the project page (`components/projects/MemorySection.tsx`).
 *
 * Decision D9 of PLAN_projects.md: the personal memory works as always (the
 * user adds, corrects and deletes their own notes). The project memory is
 * shared and mostly written by the agent: every member reads and corrects a
 * note (the correction supersedes it), only the owner or a super-admin adds
 * or deletes notes by hand. The right comes from `can_edit` of
 * `GET /v1/projects/{slug}/memory`; the backend re-checks every write
 * (`403 project_memory_owner_only`).
 */

import { useCallback, useEffect, useMemo, useState } from "react";
import { Loader2, Pencil, Plus, RefreshCw, Search, Star, Trash2, X } from "lucide-react";
import {
  createProjectNote,
  deleteProjectNote,
  fetchProjectMemoryOverview,
  fetchProjectNotes,
  NOTE_CATEGORIES,
  searchProjectNotes,
  updateProjectNote,
  type ProjectNote,
} from "@/lib/api/project-memory";
import {
  createUserNote,
  deleteUserNote,
  fetchUserMemoryStatus,
  fetchUserNotes,
  searchUserNotes,
  updateUserNote,
} from "@/lib/api/user-memory";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";

type Props = {
  userId: string;
  /** Chat the panel is opened from (recorded on hand-written notes); may be empty. */
  sessionId?: string;
  token?: string | null;
  /** Workspace project slug (required for `memoryScope="project"`). */
  projectSlug?: string;
  memoryScope?: "project" | "user";
  embedded?: boolean;
  /** Called after a note was added, corrected or deleted (e.g. to refresh a summary). */
  onChanged?: () => void;
};

type StatusFilter = "active" | "superseded" | "all";

/** Short date + time of a note in the browser locale. */
function formatWhen(iso?: string | null) {
  if (!iso) return "";
  try {
    return new Date(iso).toLocaleDateString(undefined, {
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    });
  } catch {
    return iso;
  }
}

/** Backend error codes of the memory APIs mapped to translated messages. */
const ERROR_KEYS: Record<string, string> = {
  project_memory_owner_only: "project_memory.err_owner_only",
  project_not_found: "project_memory.err_not_found",
  note_not_found: "project_memory.err_note_not_found",
};

/**
 * Notes list with search, category / status filters and the add / correct /
 * delete forms. See the module header for who may do what.
 */
export function ProjectMemoryNotesPanel({
  userId,
  sessionId = "",
  token,
  projectSlug = "",
  memoryScope = "project",
  embedded = false,
  onChanged,
}: Props) {
  const t = useT();
  // Manual add / delete (D9): always on the personal memory; on the project
  // memory only when the backend says so (`can_edit`: owner or super-admin).
  // Until the overview answers, the project buttons stay hidden.
  const [projectCanEdit, setProjectCanEdit] = useState(false);
  const isNoteAdmin = memoryScope === "user" || projectCanEdit;
  const [notes, setNotes] = useState<ProjectNote[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [category, setCategory] = useState<string>("");
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("active");
  const [searchQ, setSearchQ] = useState("");
  const [activeCount, setActiveCount] = useState<number | null>(null);
  const [totalCount, setTotalCount] = useState<number | null>(null);
  const [editing, setEditing] = useState<ProjectNote | null>(null);
  const [draft, setDraft] = useState("");
  const [draftCategory, setDraftCategory] = useState("fact");
  const [draftImportance, setDraftImportance] = useState(3);
  const [creating, setCreating] = useState(false);
  const [deletingNote, setDeletingNote] = useState<ProjectNote | null>(null);

  const categoryLabel = useCallback(
    (c: string) => t(`project_memory.categories.${c}`),
    [t]
  );

  /** Translated text of an API error (known backend codes), else the raw message. */
  const errorText = useCallback(
    (e: unknown) => {
      const msg = e instanceof Error ? e.message : String(e);
      const key = ERROR_KEYS[msg];
      return key ? t(key) : msg;
    },
    [t]
  );

  /** Load counters + notes (search when a query is typed) of the current scope. */
  const load = useCallback(async () => {
    if (memoryScope === "project" && !projectSlug.trim()) return;
    setLoading(true);
    setError(null);
    try {
      const q = searchQ.trim();
      if (memoryScope === "user") {
        const [st, list] = await Promise.all([
          fetchUserMemoryStatus(userId, token),
          q
            ? searchUserNotes(userId, q, token, { mode: "current" })
            : fetchUserNotes(userId, token, {
              category: category || undefined,
              status: statusFilter,
              limit: 200,
            }),
        ]);
        setActiveCount(st.notes_active);
        setTotalCount(st.notes_total);
        setNotes(list);
      } else {
        const [overview, list] = await Promise.all([
          fetchProjectMemoryOverview(userId, projectSlug, token),
          q
            ? searchProjectNotes(userId, projectSlug, q, token)
            : fetchProjectNotes(userId, projectSlug, token, {
              category: category || undefined,
              status: statusFilter,
              limit: 200,
            }),
        ]);
        setProjectCanEdit(overview.can_edit === true);
        // Counters may be missing when the Mnemos store is unavailable.
        setActiveCount(overview.notes_active ?? null);
        setTotalCount(overview.notes_total ?? null);
        setNotes(list);
      }
    } catch (e) {
      setError(errorText(e));
    } finally {
      setLoading(false);
    }
  }, [
    userId,
    projectSlug,
    token,
    category,
    statusFilter,
    searchQ,
    memoryScope,
    errorText,
  ]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- fetch on mount / filter change
    void load();
  }, [load]);

  const sorted = useMemo(
    () => [...notes].sort((a, b) => b.seq - a.seq),
    [notes]
  );

  const startCreate = () => {
    setCreating(true);
    setEditing(null);
    setDraft("");
    setDraftCategory("fact");
    setDraftImportance(3);
  };

  const startEdit = (n: ProjectNote) => {
    setEditing(n);
    setCreating(false);
    setDraft(n.content);
    setDraftCategory(n.category);
    setDraftImportance(n.importance ?? 3);
  };

  const cancelForm = () => {
    setCreating(false);
    setEditing(null);
    setDraft("");
  };

  /** Create (owner / personal) or correct (any member) a note, then reload. */
  const saveForm = async () => {
    const text = draft.trim();
    if (!text) return;
    setLoading(true);
    setError(null);
    // Hand-written project notes record the chat they come from, when any.
    const session = sessionId || undefined;
    try {
      if (editing) {
        if (memoryScope === "user") {
          await updateUserNote(userId, token, editing.id, {
            session_id: sessionId,
            content: text,
            category: draftCategory,
            importance: draftImportance,
          });
        } else {
          await updateProjectNote(userId, projectSlug, token, editing.id, {
            session_id: session,
            content: text,
            category: draftCategory,
            importance: draftImportance,
          });
        }
      } else {
        if (memoryScope === "user") {
          await createUserNote(userId, token, {
            session_id: sessionId,
            content: text,
            category: draftCategory,
            importance: draftImportance,
          });
        } else {
          await createProjectNote(userId, projectSlug, token, {
            session_id: session,
            content: text,
            category: draftCategory,
            importance: draftImportance,
          });
        }
      }
      cancelForm();
      onChanged?.();
      void load();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setLoading(false);
    }
  };

  /** Archive (`hard=false`) or permanently remove a note, then reload. */
  const executeDelete = async (note: ProjectNote, hard: boolean) => {
    setLoading(true);
    setError(null);
    try {
      if (memoryScope === "user") {
        await deleteUserNote(userId, token, note.id, sessionId, hard);
      } else {
        await deleteProjectNote(userId, projectSlug, token, note.id, hard);
      }
      setDeletingNote(null);
      onChanged?.();
      void load();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className={cn("flex h-full min-h-0 flex-col gap-3 text-sm", embedded ? "p-3.5" : "p-4")}>
      {/* 1. Search, Refresh and "+ Nuova Nota" (project memory: owner only, D9) */}
      <div className="flex items-center gap-1.5">
        <div className="relative min-w-0 flex-1">
          <Search size={13} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-muted-foreground/60" />
          <input
            className="focus-ring w-full rounded-xl border border-black/[0.08] dark:border-white/[0.08] bg-card/60 dark:bg-card/40 py-2 pl-8 pr-7 text-xs text-foreground placeholder:text-muted-foreground/60 transition-all focus:border-primary/40 focus:ring-2 focus:ring-primary/20"
            placeholder={
              memoryScope === "user"
                ? t("project_memory.search_personal_placeholder")
                : t("project_memory.search_placeholder")
            }
            value={searchQ}
            onChange={(e) => setSearchQ(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && void load()}
          />
          {searchQ && (
            <button
              type="button"
              onClick={() => setSearchQ("")}
              aria-label={t("project_memory.clear_search")}
              className="focus-ring absolute right-2 top-1/2 -translate-y-1/2 rounded-full p-0.5 text-muted-foreground hover:text-foreground"
            >
              <X size={12} aria-hidden />
            </button>
          )}
        </div>

        <button
          type="button"
          onClick={() => void load()}
          className="focus-ring shrink-0 rounded-xl border border-black/[0.06] dark:border-white/[0.08] bg-card/60 dark:bg-card/40 p-2 text-muted-foreground hover:bg-card/90 hover:text-foreground transition-all"
          title={t("query_memory.refresh")}
        >
          <RefreshCw size={14} className={cn(loading && "animate-spin text-primary")} />
        </button>

        {isNoteAdmin && (
          <button
            type="button"
            onClick={startCreate}
            className="focus-ring inline-flex shrink-0 items-center gap-1.5 rounded-2xl bg-gradient-to-r from-rose-500 to-brand-end hover:from-rose-600 hover:to-brand-end-hover py-2 px-3 text-xs font-bold text-white shadow-md shadow-rose-500/25 border border-rose-400/30 backdrop-blur-xl transition-all duration-200 hover:scale-[1.02] active:scale-[0.98] cursor-pointer"
          >
            <Plus size={14} className="shrink-0" />
            <span className="hidden sm:inline">{t("project_memory.new_note")}</span>
          </button>
        )}
      </div>
      {/* 2. Scrollable Category Micro-Pills & Discreet Stats */}
      <div className="flex items-center justify-between gap-2 border-b border-black/[0.05] pb-2.5 dark:border-white/[0.06]">
        <div className="no-scrollbar flex min-w-0 flex-1 items-center gap-1 overflow-x-auto py-0.5 pr-4 [mask-image:linear-gradient(to_right,black_calc(100%-1.5rem),transparent)]">
          <button
            type="button"
            className={cn(
              "rounded-full px-2.5 py-0.5 text-[11px] font-medium transition-all shrink-0 border cursor-pointer",
              !category
                ? "border-transparent bg-foreground text-background font-semibold shadow-xs"
                : "border-black/[0.06] dark:border-white/[0.08] bg-card/40 text-muted-foreground hover:bg-card/80 hover:text-foreground"
            )}
            onClick={() => setCategory("")}
          >
            {t("project_memory.filter_all")}
          </button>
          {NOTE_CATEGORIES.map((c) => {
            const isSelected = category === c;
            return (
              <button
                key={c}
                type="button"
                className={cn(
                  "rounded-full px-2.5 py-0.5 text-[11px] font-medium transition-all shrink-0 border cursor-pointer",
                  isSelected
                    ? "border-transparent bg-foreground text-background font-semibold shadow-xs"
                    : "border-black/[0.06] dark:border-white/[0.08] bg-card/40 text-muted-foreground hover:bg-card/80 hover:text-foreground"
                )}
                onClick={() => setCategory(c)}
              >
                {categoryLabel(c)}
              </button>
            );
          })}
        </div>

        {/* Discreet Stats + Active filter */}
        <div className="flex shrink-0 items-center gap-2 border-l border-black/[0.06] pl-2 dark:border-white/[0.08]">
          <button
            type="button"
            onClick={() => setStatusFilter((prev) => (prev === "active" ? "all" : "active"))}
            className={cn(
              "cursor-pointer rounded-full border px-2.5 py-0.5 text-[11px] font-semibold transition-colors",
              statusFilter === "active"
                ? "border-transparent bg-foreground text-background shadow-2xs"
                : "border-black/[0.06] dark:border-white/[0.08] bg-card/30 text-muted-foreground hover:text-foreground"
            )}
          >
            {statusFilter === "active" ? t("project_memory.filter_active") : t("project_memory.filter_all")}
          </button>

          {activeCount != null && totalCount != null && (
            <span className="hidden text-[11px] tabular-nums text-muted-foreground sm:inline">
              {activeCount}/{totalCount}
            </span>
          )}
        </div>
      </div>

      {/* Members of a project read and correct only (D9): say why "+" is missing. */}
      {memoryScope === "project" && !isNoteAdmin && !error ? (
        <p className="px-1 text-[11px] leading-relaxed text-muted-foreground">
          {t("project_memory.member_hint")}
        </p>
      ) : null}

      {error && (
        <p className="rounded-xl border border-destructive/30 bg-destructive/10 p-2.5 text-xs text-destructive">
          {error}
        </p>
      )}

      {/* 3. Note Creation / Editing Card */}
      {((creating && isNoteAdmin) || editing) && (
        <div className="rounded-2xl border border-primary/30 bg-card/95 dark:bg-card/85 p-3.5 shadow-xl backdrop-blur-2xl animate-in fade-in-0 zoom-in-95 duration-200">
          <div className="mb-2.5 flex items-center justify-between">
            <span className="text-xs font-bold uppercase tracking-wider text-foreground">
              {editing ? t("project_memory.edit_note") : t("project_memory.new_note")}
            </span>
            <button
              type="button"
              onClick={cancelForm}
              aria-label={t("btn.cancel")}
              className="focus-ring rounded-full p-1 text-muted-foreground hover:bg-muted hover:text-foreground"
            >
              <X size={14} />
            </button>
          </div>

          <div className="mb-2 flex flex-wrap gap-1">
            {NOTE_CATEGORIES.map((c) => (
              <button
                key={c}
                type="button"
                className={cn(
                  "rounded-full px-2.5 py-0.5 text-[11px] font-medium transition-all border",
                  draftCategory === c
                    ? "border-primary bg-primary/15 text-primary font-semibold"
                    : "border-border/60 bg-muted/30 text-muted-foreground hover:text-foreground"
                )}
                onClick={() => setDraftCategory(c)}
              >
                {categoryLabel(c)}
              </button>
            ))}
          </div>

          <div className="mb-2.5 flex items-center justify-between rounded-xl border border-black/[0.06] dark:border-white/[0.08] bg-muted/20 px-3 py-1.5 text-xs text-muted-foreground">
            <span>{t("project_memory.importance")}</span>
            <div className="flex items-center gap-1">
              {[1, 2, 3, 4, 5].map((lvl) => (
                <button
                  key={lvl}
                  type="button"
                  onClick={() => setDraftImportance(lvl)}
                  className={cn(
                    "h-5 w-5 rounded-md text-xs font-bold transition-all",
                    draftImportance >= lvl
                      ? "bg-amber-500/20 text-amber-500 font-bold"
                      : "bg-muted/40 text-muted-foreground/40"
                  )}
                >
                  <Star size={12} aria-hidden className="mx-auto" />
                </button>
              ))}
            </div>
          </div>

          <textarea
            className="focus-ring mb-3 min-h-[90px] w-full resize-none rounded-xl border border-black/[0.08] dark:border-white/[0.08] bg-background/80 p-2.5 text-xs text-foreground placeholder:text-muted-foreground/60 transition-all focus:border-primary/40 focus:ring-2 focus:ring-primary/20"
            maxLength={500}
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            placeholder={t("project_memory.note_placeholder")}
          />

          <div className="flex items-center justify-end gap-2">
            <button
              type="button"
              onClick={cancelForm}
              className="focus-ring rounded-xl px-3 py-1.5 text-xs font-medium text-muted-foreground hover:bg-muted/60 hover:text-foreground transition-all"
            >
              {t("btn.cancel")}
            </button>
            <button
              type="button"
              className="focus-ring rounded-2xl bg-gradient-to-r from-rose-500 to-brand-end hover:from-rose-600 hover:to-brand-end-hover px-4 py-1.5 text-xs font-bold text-white shadow-md shadow-rose-500/25 border border-rose-400/30 backdrop-blur-xl transition-all duration-200 hover:scale-[1.01] active:scale-[0.98] disabled:opacity-50 cursor-pointer"
              onClick={() => void saveForm()}
              disabled={loading || !draft.trim()}
            >
              {t("project_memory.save")}
            </button>
          </div>
        </div>
      )}

      {/* 4. Notes List with Floating Glassmorphic Cards */}
      <div className="min-h-0 flex-1 overflow-y-auto custom-scrollbar">
        {loading && notes.length === 0 ? (
          <div className="flex justify-center py-12 text-muted-foreground">
            <Loader2 className="h-6 w-6 animate-spin text-primary" />
          </div>
        ) : sorted.length === 0 ? (
          <div className="py-2">
            <div className="rounded-2xl border border-dashed border-border/80 bg-muted/20 px-6 py-8 text-center">
              <p className="mx-auto max-w-[34ch] text-xs leading-relaxed text-muted-foreground">
                {memoryScope === "user" ? t("user_memory.empty") : t("project_memory.empty")}
              </p>
            </div>

          </div>
        ) : (
          <ul className="space-y-2.5">
            {sorted.map((note) => {
              const catClass =
                note.category === "decision"
                  ? "bg-indigo-500/10 text-indigo-500 dark:text-indigo-400 border-indigo-500/20"
                  : note.category === "constraint"
                    ? "bg-amber-500/10 text-amber-500 dark:text-amber-400 border-amber-500/20"
                    : note.category === "preference"
                      ? "bg-purple-500/10 text-purple-500 dark:text-purple-400 border-purple-500/20"
                      : "bg-blue-500/10 text-blue-500 dark:text-blue-400 border-blue-500/20";

              return (
                <li
                  key={note.id}
                  className={cn(
                    "group relative flex flex-col rounded-2xl border p-3.5 shadow-2xs backdrop-blur-xl transition-all duration-200 animate-in fade-in-0 slide-in-from-bottom-1",
                    note.status === "superseded"
                      ? "border-black/[0.04] dark:border-white/[0.04] bg-muted/20 opacity-70"
                      : "border-black/[0.06] dark:border-white/[0.08] bg-card/60 dark:bg-card/35 hover:bg-card/90 hover:shadow-md hover:-translate-y-0.5"
                  )}
                >
                  {/* Card Header: Soft Badge, Importance & Actions */}
                  <div className="mb-2 flex items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5">
                      <span className={cn("rounded-full border px-2 py-0.5 text-[10px] font-bold uppercase tracking-wide", catClass)}>
                        {categoryLabel(note.category)}
                      </span>
                      <span className="text-[10px] font-mono text-muted-foreground/60">
                        #{note.seq}
                      </span>
                      {note.importance ? (
                        <span className="inline-flex items-center gap-0.5 text-amber-500" aria-label={`Importanza ${note.importance}`}>
                          {Array.from({ length: note.importance }).map((_, i) => (
                            <Star key={i} size={10} className="fill-amber-400 text-amber-500" aria-hidden />
                          ))}
                        </span>
                      ) : null}
                    </div>

                    {/* Actions */}
                    <div className="flex items-center gap-1 opacity-0 group-hover:opacity-100 transition-opacity">
                      {note.status === "active" ? (
                        <>
                          <button
                            type="button"
                            className="focus-ring rounded-lg p-1 text-muted-foreground/60 hover:bg-muted/80 hover:text-foreground transition-colors"
                            onClick={() => startEdit(note)}
                            title={t("project_memory.edit_note")}
                          >
                            <Pencil size={13} />
                          </button>
                          {isNoteAdmin && (
                            <button
                              type="button"
                              className="focus-ring rounded-lg p-1 text-muted-foreground/60 hover:bg-destructive/10 hover:text-destructive transition-colors"
                              onClick={() => setDeletingNote(note)}
                              title={t("project_memory.delete_title_active")}
                            >
                              <Trash2 size={13} />
                            </button>
                          )}
                        </>
                      ) : isNoteAdmin ? (
                        <button
                          type="button"
                          className="focus-ring rounded-lg p-1 text-muted-foreground/60 hover:bg-destructive/10 hover:text-destructive transition-colors"
                          onClick={() => setDeletingNote(note)}
                          title={t("project_memory.delete_title_superseded")}
                        >
                          <Trash2 size={13} />
                        </button>
                      ) : null}
                    </div>
                  </div>

                  {/* Note Content */}
                  <p className="text-xs leading-relaxed text-foreground whitespace-pre-wrap break-words font-normal">
                    {note.content}
                  </p>

                  {/* Card Footer: author, agent profile and date (projects phase 4). */}
                  <NoteMeta note={note} showAuthor={memoryScope === "project"} />
                </li>
              );
            })}
          </ul>
        )}
      </div>

      {/* Delete Confirmation Modal */}
      {deletingNote && isNoteAdmin ? (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4 backdrop-blur-xs">
          <div className="w-full max-w-md rounded-2xl border border-border bg-card p-5 shadow-2xl animate-in fade-in zoom-in-95 duration-150">
            <div className="mb-3 flex items-start justify-between gap-2">
              <div className="flex items-center gap-2">
                <div className="rounded-full bg-destructive/10 p-2 text-destructive">
                  <Trash2 className="h-5 w-5" />
                </div>
                <h3 className="text-base font-semibold text-foreground">
                  {deletingNote.status === "active"
                    ? t("project_memory.delete_title_active")
                    : t("project_memory.delete_title_superseded")}
                </h3>
              </div>
              <button
                type="button"
                onClick={() => setDeletingNote(null)}
                className="rounded p-1 text-muted-foreground hover:bg-muted"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <p className="mb-3 text-xs text-muted-foreground">
              {deletingNote.status === "active"
                ? t("project_memory.delete_desc_active")
                : t("project_memory.delete_desc_superseded")}
            </p>

            <div className="mb-4 max-h-24 overflow-y-auto rounded-xl border border-border bg-muted/40 p-2.5 text-xs italic text-foreground">
              &ldquo;{deletingNote.content}&rdquo;
            </div>

            {deletingNote.status === "active" ? (
              <div className="space-y-2">
                <button
                  type="button"
                  className="flex w-full flex-col items-start rounded-xl border border-border bg-background p-3 text-left transition-colors hover:bg-muted"
                  onClick={() => void executeDelete(deletingNote, false)}
                >
                  <span className="text-sm font-medium text-foreground">
                    {t("project_memory.delete_soft_btn")}
                  </span>
                  <span className="text-[11px] text-muted-foreground">
                    {t("project_memory.delete_soft_desc")}
                  </span>
                </button>

                <button
                  type="button"
                  className="flex w-full flex-col items-start rounded-xl border border-destructive/30 bg-destructive/5 p-3 text-left transition-colors hover:border-destructive hover:bg-destructive/10"
                  onClick={() => void executeDelete(deletingNote, true)}
                >
                  <span className="text-sm font-medium text-destructive">
                    {t("project_memory.delete_hard_btn")}
                  </span>
                  <span className="text-[11px] text-muted-foreground">
                    {t("project_memory.delete_hard_desc")}
                  </span>
                </button>

                <div className="mt-2 flex justify-end">
                  <button
                    type="button"
                    className="rounded-xl border border-border px-4 py-1.5 text-xs text-muted-foreground hover:bg-muted"
                    onClick={() => setDeletingNote(null)}
                  >
                    {t("project_memory.cancel")}
                  </button>
                </div>
              </div>
            ) : (
              <div className="flex justify-end gap-2">
                <button
                  type="button"
                  className="rounded-xl border border-border px-4 py-1.5 text-xs text-muted-foreground hover:bg-muted"
                  onClick={() => setDeletingNote(null)}
                >
                  {t("project_memory.cancel")}
                </button>
                <button
                  type="button"
                  className="rounded-xl bg-destructive px-4 py-1.5 text-xs font-medium text-destructive-foreground hover:bg-destructive/90"
                  onClick={() => void executeDelete(deletingNote, true)}
                >
                  {t("project_memory.delete_confirm")}
                </button>
              </div>
            )}
          </div>
        </div>
      ) : null}
    </div>
  );
}

/**
 * Compact meta line of a note: author (project notes only, since personal
 * notes are always the user's own), the agent profile that wrote it and the
 * date. Older notes without author / profile show the date only.
 */
function NoteMeta({ note, showAuthor }: { note: ProjectNote; showAuthor: boolean }) {
  const t = useT();
  const author = showAuthor ? (note.author_name || note.author || "") : "";
  const when = formatWhen(note.created_at);
  if (!author && !note.source_profile && !when) return null;
  return (
    <div className="mt-2.5 flex min-w-0 items-center gap-1.5 border-t border-black/[0.04] dark:border-white/[0.04] pt-2 text-[10px] text-muted-foreground/70">
      {author ? (
        <span className="truncate font-medium text-muted-foreground" title={t("project_memory.meta_author")}>
          {author}
        </span>
      ) : null}
      {note.source_profile ? (
        <span
          className="max-w-[9rem] shrink-0 truncate rounded-md bg-muted/60 px-1.5 py-px font-mono"
          title={t("project_memory.meta_profile")}
        >
          {note.source_profile}
        </span>
      ) : null}
      {when ? <span className="ml-auto shrink-0 whitespace-nowrap">{when}</span> : null}
    </div>
  );
}

/** Personal memory ("Tu") variant of {@link ProjectMemoryNotesPanel}. */
export function UserMemoryNotesPanel(
  props: Omit<Props, "memoryScope" | "projectSlug">
) {
  return <ProjectMemoryNotesPanel {...props} memoryScope="user" />;
}
