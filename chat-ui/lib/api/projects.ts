/**
 * Client of the project workspaces API (`/v1/projects*`, backend
 * `src/api/v1/projects.py`, PLAN_projects.md phase 2).
 *
 * Used by the "Progetti" section (`components/projects/*`): project list,
 * project page (instructions = SOUL.md, documents, members, own chats) and the creation
 * of a chat inside a project. Errors keep the backend `detail.code`
 * (`project_owner_only`, `project_soul_too_long`, `feature_not_allowed`, …)
 * so components can show a translated message.
 */

import { apiBase } from "@/lib/config";
import { baseUserHeaders, jsonHeaders, type ChatFolder } from "@/lib/api/aion";

/** Role in a project: one owner, any number of admins (co-managers), members. */
export type ProjectRole = "owner" | "admin" | "member";

/** Roles an invite or a role change can give (the owner changes only by transfer). */
export type AssignableProjectRole = "admin" | "member";

export type ProjectOwner = { user_id: string; identifier: string; display_name?: string | null };

export type Project = {
  id: number;
  slug: string;
  name: string;
  description?: string | null;
  owner: ProjectOwner | null;
  /** Role of the caller: "owner", "admin" (co-manager) or "member". */
  role: ProjectRole;
  /** Owner, project admin or super-admin: may edit the project, SOUL.md and members. */
  can_manage: boolean;
  /** Owner or super-admin: may delete the project or transfer it (not admins). */
  can_own?: boolean;
  members_count: number;
  has_soul: boolean;
  /** Context documents of the project (phase 3). */
  documents_count?: number;
  created_at?: string | null;
  updated_at?: string | null;
  /** Later of `updated_at` and the caller's latest chat in the project (list only):
   *  the sidebar shows the most recently used projects first. */
  last_activity_at?: string | null;
  /** The caller's own chats in the project (list only; chats are private). */
  chats_count?: number;
  /** Plain-text start of SOUL.md (list only): what the project is about. */
  soul_excerpt?: string | null;
  /** Up to 4 members, owner first (list only): avatar stack of the cards. */
  members_preview?: { name: string; is_owner: boolean }[];
  /** Default visibility of new chats of this project (`private` | `project`). */
  default_chat_visibility?: "private" | "project";
  /** Colour of its poster, id from `lib/look.ts`; null = never chosen, derived from the slug. */
  color?: string | null;
};

export type ProjectMember = {
  user_id: string;
  identifier: string;
  display_name?: string | null;
  role: ProjectRole;
  is_owner: boolean;
  is_me: boolean;
  added_at?: string | null;
};

export type InvitableUser = {
  user_id: string;
  identifier: string;
  display_name?: string | null;
  email?: string | null;
};

export type ProjectConversation = {
  id: string;
  title?: string | null;
  profile_slug?: string | null;
  /** Project folder of the chat (`/v1/projects/<slug>/folders`), null = none. */
  folder_id?: string | null;
  message_count: number;
  updated_at?: string | null;
  /** Origin of the chat: `scheduled_job` for runs of a project automation. */
  source?: string | null;
  /** Name of the automation that created the chat (scheduled runs only). */
  cron_job_name?: string | null;
  /** Branch of a project chat: the chat it was forked from (nested on the page). */
  forked_from_id?: string | null;
  created_at?: string | null;
  visibility?: "private" | "project";
  shared_at?: string | null;
  revision?: number;
  is_owner?: boolean;
  owner?: { display_name?: string | null } | null;
};

/** Error of the projects API: HTTP status + backend `detail.code`. */
export class ProjectsError extends Error {
  code: string;
  status: number;
  limit?: number;
  /** Whole backend `detail` object (e.g. `name` of `project_document_duplicate`). */
  details?: Record<string, unknown>;

  constructor(
    message: string,
    code: string,
    status: number,
    limit?: number,
    details?: Record<string, unknown>,
  ) {
    super(message);
    this.code = code;
    this.status = status;
    this.limit = limit;
    this.details = details;
  }
}

/**
 * JSON body of a successful response, else a `ProjectsError` with the backend
 * `detail.code`. Exported for the agent documents client (`agent-documents.ts`),
 * whose errors have the same shape.
 */
export async function check<T>(res: Response): Promise<T> {
  if (res.ok) return (await res.json()) as T;
  let code = `http_${res.status}`;
  let message = `HTTP ${res.status}`;
  let limit: number | undefined;
  let details: Record<string, unknown> | undefined;
  try {
    const body = (await res.json()) as { detail?: unknown };
    const detail = body.detail;
    if (detail && typeof detail === "object") {
      const d = detail as { code?: string; message?: string; limit?: number };
      code = d.code ?? code;
      message = d.message ?? code;
      limit = d.limit;
      details = detail as Record<string, unknown>;
    } else if (typeof detail === "string") {
      // Folder routes answer a bare code (`folder_name_taken`, …), as /chat-ui/folders.
      message = detail;
      code = detail;
    }
  } catch {
    /* non-JSON error body */
  }
  throw new ProjectsError(message, code, res.status, limit, details);
}

/**
 * Window event sent after every change to the project list or to a project's
 * own data (create, rename / description, delete, members joined / left).
 * The sidebar "Progetti" section (`useSidebarProjects`) reloads its list on
 * it, so a rename shows there at once instead of after a page reload.
 */
export const PROJECTS_CHANGED_EVENT = "aion-projects-changed";

/** Dispatches `PROJECTS_CHANGED_EVENT` (no-op on the server). */
export function notifyProjectsChanged(): void {
  if (typeof window === "undefined") return;
  window.dispatchEvent(new Event(PROJECTS_CHANGED_EVENT));
}

/** Resolves `promise`, then announces the change (only on success). */
async function announced<T>(promise: Promise<T>): Promise<T> {
  const out = await promise;
  notifyProjectsChanged();
  return out;
}

const base = () => `${apiBase()}/v1/projects`;
const one = (slug: string) => `${base()}/${encodeURIComponent(slug)}`;

export async function listProjects(userId: string, token?: string | null): Promise<Project[]> {
  return check(await fetch(base(), { headers: baseUserHeaders(userId, token) }));
}

export async function createProject(
  userId: string,
  body: { name: string; description?: string | null; color?: string | null },
  token?: string | null,
): Promise<Project> {
  return announced(
    check<Project>(
      await fetch(base(), { method: "POST", headers: jsonHeaders(userId, token), body: JSON.stringify(body) }),
    ),
  );
}

export async function getProject(userId: string, slug: string, token?: string | null): Promise<Project> {
  return check(await fetch(one(slug), { headers: baseUserHeaders(userId, token) }));
}

export async function updateProject(
  userId: string,
  slug: string,
  body: {
    name?: string;
    description?: string | null;
    default_chat_visibility?: "private" | "project";
    color?: string | null;
  },
  token?: string | null,
): Promise<Project> {
  return announced(
    check<Project>(
      await fetch(one(slug), { method: "PATCH", headers: jsonHeaders(userId, token), body: JSON.stringify(body) }),
    ),
  );
}

export async function deleteProject(userId: string, slug: string, token?: string | null): Promise<void> {
  await announced(check(await fetch(one(slug), { method: "DELETE", headers: baseUserHeaders(userId, token) })));
}

export async function getSoul(
  userId: string,
  slug: string,
  token?: string | null,
): Promise<{ content: string; max_chars: number }> {
  return check(await fetch(`${one(slug)}/soul`, { headers: baseUserHeaders(userId, token) }));
}

export async function putSoul(
  userId: string,
  slug: string,
  content: string,
  token?: string | null,
): Promise<{ content: string }> {
  return check(
    await fetch(`${one(slug)}/soul`, {
      method: "PUT",
      headers: jsonHeaders(userId, token),
      body: JSON.stringify({ content }),
    }),
  );
}

export async function listMembers(userId: string, slug: string, token?: string | null): Promise<ProjectMember[]> {
  return check(await fetch(`${one(slug)}/members`, { headers: baseUserHeaders(userId, token) }));
}

export async function listInvitableUsers(
  userId: string,
  slug: string,
  token?: string | null,
): Promise<InvitableUser[]> {
  return check(await fetch(`${one(slug)}/invitable-users`, { headers: baseUserHeaders(userId, token) }));
}

/** Invite a user (owner / admins) with the given project role (default "member"). */
export async function addMember(
  userId: string,
  slug: string,
  memberUserId: string,
  token?: string | null,
  role: AssignableProjectRole = "member",
): Promise<void> {
  await announced(
    check(
      await fetch(`${one(slug)}/members`, {
        method: "POST",
        headers: jsonHeaders(userId, token),
        body: JSON.stringify({ user_id: memberUserId, role }),
      }),
    ),
  );
}

/**
 * Promote a member to project admin or demote an admin (owner / admins).
 * The owner's role is never changed here (`cannot_change_owner_role`).
 */
export async function setMemberRole(
  userId: string,
  slug: string,
  memberUserId: string,
  role: AssignableProjectRole,
  token?: string | null,
): Promise<void> {
  await announced(
    check(
      await fetch(`${one(slug)}/members/${encodeURIComponent(memberUserId)}`, {
        method: "PATCH",
        headers: jsonHeaders(userId, token),
        body: JSON.stringify({ role }),
      }),
    ),
  );
}

/** Owner removes a member, or the caller leaves (`memberUserId` = own users.id). */
export async function removeMember(
  userId: string,
  slug: string,
  memberUserId: string,
  token?: string | null,
): Promise<void> {
  await announced(
    check(
      await fetch(`${one(slug)}/members/${encodeURIComponent(memberUserId)}`, {
        method: "DELETE",
        headers: baseUserHeaders(userId, token),
      }),
    ),
  );
}

export async function listProjectConversations(
  userId: string,
  slug: string,
  token?: string | null,
): Promise<ProjectConversation[]> {
  return check(await fetch(`${one(slug)}/conversations`, { headers: baseUserHeaders(userId, token) }));
}

/** Chats shared with every participant of the project (all members see the same list). */
export async function listSharedProjectConversations(
  userId: string,
  slug: string,
  token?: string | null,
): Promise<ProjectConversation[]> {
  return check(
    await fetch(`${one(slug)}/shared-conversations`, { headers: baseUserHeaders(userId, token) }),
  );
}

/**
 * Open a chat inside the project (created server-side with `project_id`).
 *
 * `profile` is only the starting profile: the user picks the real one inside
 * the chat (the first turn updates `conversations.profile_slug`). Without it
 * the backend uses the default profile, or the first one the user may use.
 */
export async function createProjectConversation(
  userId: string,
  slug: string,
  token?: string | null,
  profile?: string | null,
  /**
   * Client-chosen chat id (UUID). Repeating the call with the id of the
   * caller's own chat of this project is a no-op, so the composer can call it
   * before the first upload and again at send.
   */
  id?: string,
): Promise<{ id: string; project_slug: string; profile_slug: string }> {
  return check(
    await fetch(`${one(slug)}/conversations`, {
      method: "POST",
      headers: jsonHeaders(userId, token),
      body: JSON.stringify({ ...(profile ? { profile } : {}), ...(id ? { id } : {}) }),
    }),
  );
}

// --- folders of the caller's chats in a project (same model as the sidebar
// --- folders of classic chats, one level, private to each member) ----------------

/** The caller's folders of the project, in sidebar order, with chat counts. */
export async function listProjectFolders(
  userId: string,
  slug: string,
  token?: string | null,
  signal?: AbortSignal,
): Promise<ChatFolder[]> {
  return check(await fetch(`${one(slug)}/folders`, { headers: baseUserHeaders(userId, token), signal }));
}

/** Create a folder in the project; `ProjectsError.code` = `folder_name_taken` on duplicates. */
export async function createProjectFolder(
  userId: string,
  slug: string,
  name: string,
  token?: string | null,
): Promise<ChatFolder> {
  return check(
    await fetch(`${one(slug)}/folders`, {
      method: "POST",
      headers: jsonHeaders(userId, token),
      body: JSON.stringify({ name }),
    }),
  );
}

export async function renameProjectFolder(
  userId: string,
  slug: string,
  folderId: string,
  name: string,
  token?: string | null,
): Promise<ChatFolder> {
  return check(
    await fetch(`${one(slug)}/folders/${encodeURIComponent(folderId)}`, {
      method: "PATCH",
      headers: jsonHeaders(userId, token),
      body: JSON.stringify({ name }),
    }),
  );
}

/** Delete a project folder; its chats stay in the project without folder. */
export async function deleteProjectFolder(
  userId: string,
  slug: string,
  folderId: string,
  token?: string | null,
): Promise<void> {
  await check(
    await fetch(`${one(slug)}/folders/${encodeURIComponent(folderId)}`, {
      method: "DELETE",
      headers: baseUserHeaders(userId, token),
    }),
  );
}

/** File a project chat in a project folder, or take it out with `null`. */
export async function moveProjectConversation(
  userId: string,
  slug: string,
  conversationId: string,
  folderId: string | null,
  token?: string | null,
): Promise<void> {
  await check(
    await fetch(`${one(slug)}/conversations/${encodeURIComponent(conversationId)}/folder`, {
      method: "PUT",
      headers: jsonHeaders(userId, token),
      body: JSON.stringify({ folder_id: folderId }),
    }),
  );
}

// --- context documents of a project (phase 3): members list and download,
// --- the owner uploads, retries and deletes ---------------------------------

/** Extraction state of a document: text being extracted, readable, or not. */
export type ProjectDocumentStatus = "processing" | "ready" | "failed";

export type ProjectDocument = {
  id: number;
  /** Display name (as uploaded; "name (2).pdf" when the name was taken). */
  name: string;
  mime?: string | null;
  size_bytes: number;
  status: ProjectDocumentStatus;
  /** Extracted pages (PDF) or parts (other formats); null until ready. */
  page_count?: number | null;
  /** Pages of the source when known: more than `page_count` when the limit cut it.
   *  While `processing`: pages / parts the running extraction will write. */
  pages_total?: number | null;
  /** Progress of a running extraction (pages / parts written so far). */
  pages_done?: number | null;
  /** Failure reason, or a caveat when ready (`page_limit: …`, `no_text: …`). */
  message?: string | null;
  /** Path the agent uses (`project/docs/<file>`). */
  path: string;
  uploaded_at?: string | null;
};

export type ProjectDocumentsLimits = {
  max_document_mb: number;
  max_documents: number;
  max_storage_mb: number;
  max_pages: number;
  /** Allowed extensions, without the dot. */
  allowed_types: string[];
};

export type ProjectDocumentsList = {
  documents: ProjectDocument[];
  usage: { documents: number; bytes: number };
  limits: ProjectDocumentsLimits;
};

export async function listProjectDocuments(
  userId: string,
  slug: string,
  token?: string | null,
): Promise<ProjectDocumentsList> {
  return check(await fetch(`${one(slug)}/documents`, { headers: baseUserHeaders(userId, token) }));
}

/**
 * Upload one document (owner). Answers at once with `status: "processing"`;
 * the text is extracted in the background (poll `listProjectDocuments`).
 * Errors: `project_document_type_not_allowed` (415), `project_document_too_large`
 * (413), `project_documents_limit` / `project_storage_limit` /
 * `project_document_duplicate` (409), with `limit` when relevant.
 */
export async function uploadProjectDocument(
  userId: string,
  slug: string,
  file: File,
  token?: string | null,
): Promise<ProjectDocument> {
  const form = new FormData();
  form.append("file", file, file.name);
  // No Content-Type: the browser sets the multipart boundary.
  return check(
    await fetch(`${one(slug)}/documents`, {
      method: "POST",
      headers: baseUserHeaders(userId, token),
      body: form,
    }),
  );
}

/**
 * The original file as a Blob (members). A plain link cannot carry the
 * Bearer token, so the caller saves the Blob through an object URL.
 */
export async function downloadProjectDocument(
  userId: string,
  slug: string,
  documentId: number,
  token?: string | null,
): Promise<Blob> {
  const res = await fetch(`${one(slug)}/documents/${documentId}/download`, {
    headers: baseUserHeaders(userId, token),
  });
  if (!res.ok) await check(res);
  return res.blob();
}

/** Extract the text again (owner), e.g. after OCR was configured. */
export async function retryProjectDocument(
  userId: string,
  slug: string,
  documentId: number,
  token?: string | null,
): Promise<ProjectDocument> {
  return check(
    await fetch(`${one(slug)}/documents/${documentId}/retry`, {
      method: "POST",
      headers: baseUserHeaders(userId, token),
    }),
  );
}

/** Delete a document and its extracted text (owner). */
export async function deleteProjectDocument(
  userId: string,
  slug: string,
  documentId: number,
  token?: string | null,
): Promise<void> {
  await check(
    await fetch(`${one(slug)}/documents/${documentId}`, {
      method: "DELETE",
      headers: baseUserHeaders(userId, token),
    }),
  );
}
