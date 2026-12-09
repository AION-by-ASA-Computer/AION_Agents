/**
 * Client of a workspace project's shared memory (projects phase 4, backend
 * `src/api/v1/project_workspace_memory.py`, routes `/v1/projects/{slug}/memory*`).
 *
 * Used by the "Progetto" tab of the memory dock in project chats and by the
 * "Memoria" section of the project page. Access rule (D9): every member reads
 * and corrects notes (a PATCH creates a new note superseding the old one);
 * only the owner or a super-admin adds or deletes notes by hand
 * (`can_edit` of the overview, else `403 project_memory_owner_only`).
 * Non-members get `404 project_not_found`.
 *
 * The note / status types are shared with the personal memory client
 * (`lib/api/user-memory.ts`), whose notes have the same shape.
 */

import { apiBase } from "../config";
import { jsonHeaders } from "./aion";

export type ProjectNote = {
  id: number;
  seq: number;
  content: string;
  category: string;
  importance: number;
  status: string;
  created_at?: string | null;
  superseded_by?: number | null;
  source_session_id?: string | null;
  /** Chat identifier of who wrote the note (user or agent on their behalf). */
  author?: string | null;
  /** Display name of the author (project notes only; falls back to `author`). */
  author_name?: string | null;
  /** Agent profile that wrote the note, when written during a chat. */
  source_profile?: string | null;
};

/** `GET /v1/projects/{slug}/memory`: counters plus the caller's edit right. */
export type ProjectMemoryOverview = Partial<ProjectMemoryStatus> & {
  project: string;
  /** Owner or super-admin: may add and delete notes by hand (D9). */
  can_edit: boolean;
};

export type ProjectMemoryStatus = {
  project: string;
  tenant_id: string;
  scope_type?: string;
  scope_key?: string;
  notes_total: number;
  notes_active: number;
  notes_superseded?: number;
  digests_ready: number;
  digests_total?: number;
  digests_stale?: number;
  seq_count?: number;
  digest_levels?: Record<string, number>;
};

export const NOTE_CATEGORIES = [
  "preference",
  "fact",
  "event",
  "decision",
  "pitfall",
  "task",
] as const;

/**
 * Error text of a failed call: the backend `detail.code` when present (e.g.
 * `project_memory_owner_only`, `project_not_found`) so callers can translate
 * it, else the string detail or the HTTP status.
 */
async function parseError(r: Response): Promise<string> {
  try {
    const j = (await r.json()) as { detail?: unknown };
    if (typeof j.detail === "string") return j.detail;
    if (j.detail && typeof j.detail === "object") {
      const code = (j.detail as { code?: unknown }).code;
      if (typeof code === "string") return code;
    }
  } catch {
    /* ignore */
  }
  return `HTTP ${r.status}`;
}

/** Base URL of a project's memory routes. */
const memoryUrl = (slug: string) =>
  `${apiBase()}/v1/projects/${encodeURIComponent(slug)}/memory`;

/** Counters of the project memory and whether the caller may edit it by hand. */
export async function fetchProjectMemoryOverview(
  userId: string,
  slug: string,
  token?: string | null
): Promise<ProjectMemoryOverview> {
  const r = await fetch(memoryUrl(slug), { headers: jsonHeaders(userId, token) });
  if (!r.ok) throw new Error(await parseError(r));
  return r.json();
}

/** Notes of the project, newest first (`status: "all"` includes superseded ones). */
export async function fetchProjectNotes(
  userId: string,
  slug: string,
  token?: string | null,
  opts?: { category?: string; status?: string; limit?: number; offset?: number }
): Promise<ProjectNote[]> {
  const params = new URLSearchParams({
    status: opts?.status === "" || opts?.status === "all" ? "all" : (opts?.status ?? "active"),
  });
  if (opts?.category) params.set("category", opts.category);
  if (opts?.limit != null) params.set("limit", String(opts.limit));
  if (opts?.offset != null) params.set("offset", String(opts.offset));
  const r = await fetch(`${memoryUrl(slug)}/notes?${params}`, {
    headers: jsonHeaders(userId, token),
  });
  if (!r.ok) throw new Error(await parseError(r));
  return r.json();
}

/** Full-text / semantic search in the project notes. */
export async function searchProjectNotes(
  userId: string,
  slug: string,
  q: string,
  token?: string | null,
  opts?: { limit?: number }
): Promise<ProjectNote[]> {
  const params = new URLSearchParams({ q });
  if (opts?.limit != null) params.set("limit", String(opts.limit));
  const r = await fetch(`${memoryUrl(slug)}/notes/search?${params}`, {
    headers: jsonHeaders(userId, token),
  });
  if (!r.ok) throw new Error(await parseError(r));
  return r.json();
}

/** Add a note by hand (owner / super-admin only, else `project_memory_owner_only`). */
export async function createProjectNote(
  userId: string,
  slug: string,
  token: string | null | undefined,
  body: { content: string; category?: string; importance?: number; session_id?: string }
): Promise<ProjectNote> {
  const r = await fetch(`${memoryUrl(slug)}/notes`, {
    method: "POST",
    headers: jsonHeaders(userId, token),
    body: JSON.stringify(body),
  });
  if (!r.ok) throw new Error(await parseError(r));
  return r.json();
}

/** Correct a note (any member): returns the new note that supersedes it. */
export async function updateProjectNote(
  userId: string,
  slug: string,
  token: string | null | undefined,
  noteId: number,
  body: { content: string; category?: string; importance?: number; session_id?: string }
): Promise<ProjectNote> {
  const r = await fetch(`${memoryUrl(slug)}/notes/${noteId}`, {
    method: "PATCH",
    headers: jsonHeaders(userId, token),
    body: JSON.stringify(body),
  });
  if (!r.ok) throw new Error(await parseError(r));
  return r.json();
}

/**
 * Delete a note (owner / super-admin only): `hard=false` archives it
 * (superseded, kept in history), `hard=true` removes it for good.
 */
export async function deleteProjectNote(
  userId: string,
  slug: string,
  token: string | null | undefined,
  noteId: number,
  hard: boolean = false
): Promise<void> {
  const params = new URLSearchParams({ hard: hard ? "true" : "false" });
  const r = await fetch(`${memoryUrl(slug)}/notes/${noteId}?${params}`, {
    method: "DELETE",
    headers: jsonHeaders(userId, token),
  });
  if (!r.ok) throw new Error(await parseError(r));
}
