/**
 * Client of the personal Mnemos memory (`/v1/user-memory/*`): the "Tu" tab of
 * the memory dock. The user lists, searches, adds, corrects and deletes their
 * own notes; notes share the `ProjectNote` shape (with optional `author` and
 * `source_profile`).
 */
import { apiBase } from "../config";
import { jsonHeaders } from "./aion";
import type { ProjectMemoryStatus, ProjectNote } from "./project-memory";

export type { ProjectNote as UserNote };
export type UserMemoryStatus = ProjectMemoryStatus & { user_id?: string };

export { NOTE_CATEGORIES } from "./project-memory";

async function parseError(r: Response): Promise<string> {
  try {
    const j = (await r.json()) as { detail?: string };
    if (typeof j.detail === "string") return j.detail;
  } catch {
    /* ignore */
  }
  return `HTTP ${r.status}`;
}

export async function fetchUserMemoryStatus(
  userId: string,
  token?: string | null
): Promise<UserMemoryStatus> {
  const r = await fetch(`${apiBase()}/v1/user-memory/status`, {
    headers: jsonHeaders(userId, token),
  });
  if (!r.ok) throw new Error(await parseError(r));
  return r.json();
}

export async function fetchUserNotes(
  userId: string,
  token?: string | null,
  opts?: { category?: string; status?: string; limit?: number; offset?: number }
): Promise<ProjectNote[]> {
  const params = new URLSearchParams({
    status: opts?.status === "" || opts?.status === "all" ? "all" : (opts?.status ?? "active"),
  });
  if (opts?.category) params.set("category", opts.category);
  if (opts?.limit != null) params.set("limit", String(opts.limit));
  if (opts?.offset != null) params.set("offset", String(opts.offset));
  const r = await fetch(`${apiBase()}/v1/user-memory/notes?${params}`, {
    headers: jsonHeaders(userId, token),
  });
  if (!r.ok) throw new Error(await parseError(r));
  return r.json();
}

export async function searchUserNotes(
  userId: string,
  q: string,
  token?: string | null,
  opts?: { mode?: string; limit?: number }
): Promise<ProjectNote[]> {
  const params = new URLSearchParams({ q, mode: opts?.mode ?? "current" });
  if (opts?.limit != null) params.set("limit", String(opts.limit));
  const r = await fetch(`${apiBase()}/v1/user-memory/notes/search?${params}`, {
    headers: jsonHeaders(userId, token),
  });
  if (!r.ok) throw new Error(await parseError(r));
  return r.json();
}

export async function createUserNote(
  userId: string,
  token: string | null | undefined,
  body: {
    session_id: string;
    content: string;
    category: string;
    importance?: number;
  }
): Promise<ProjectNote> {
  const r = await fetch(`${apiBase()}/v1/user-memory/notes`, {
    method: "POST",
    headers: { ...jsonHeaders(userId, token), "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!r.ok) throw new Error(await parseError(r));
  return r.json();
}

export async function updateUserNote(
  userId: string,
  token: string | null | undefined,
  noteId: number,
  body: {
    session_id: string;
    content: string;
    category?: string;
    importance?: number;
  }
): Promise<ProjectNote> {
  const r = await fetch(`${apiBase()}/v1/user-memory/notes/${noteId}`, {
    method: "PATCH",
    headers: { ...jsonHeaders(userId, token), "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!r.ok) throw new Error(await parseError(r));
  return r.json();
}

export async function deleteUserNote(
  userId: string,
  token: string | null | undefined,
  noteId: number,
  sessionId: string,
  hard: boolean = false
): Promise<void> {
  const r = await fetch(`${apiBase()}/v1/user-memory/notes/${noteId}`, {
    method: "DELETE",
    headers: { ...jsonHeaders(userId, token), "Content-Type": "application/json" },
    body: JSON.stringify({ session_id: sessionId, note_id: noteId, hard }),
  });
  if (!r.ok) throw new Error(await parseError(r));
}
