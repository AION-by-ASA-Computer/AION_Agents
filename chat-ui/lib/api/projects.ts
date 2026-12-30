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
import type {
  DatasetDocument,
  DatasetDocumentPage,
  DatasetDocumentPageText,
  DatasetLimits,
} from "@/lib/api/datasets";

/**
 * Role in a project: one owner, admins (managers), maintainers (manage files
 * only) and members (read/download only).
 */
export type ProjectRole = "owner" | "admin" | "maintainer" | "member";

/** Roles an invite or a role change can give (the owner changes only by transfer). */
export type AssignableProjectRole = "admin" | "maintainer" | "member";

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
  /** Owner, admin, maintainer or super-admin: may upload/retry/move/delete files. */
  can_manage_files?: boolean;
  /** Owner or super-admin: may delete the project or transfer it (not admins). */
  can_own?: boolean;
  members_count: number;
  has_soul: boolean;
  /** Files of the project hidden dataset. */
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
 * `detail.code`. Exported for the agent datasets client (`datasets.ts`),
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

/**
 * The caller's private "ask the project" chat (created on first use). `reset`
 * archives the current one and returns a new, empty chat.
 */
export async function openProjectOverviewChat(
  userId: string,
  slug: string,
  token?: string | null,
  reset = false,
): Promise<{ id: string; profile_slug: string }> {
  return check(
    await fetch(`${one(slug)}/overview-chat`, {
      method: "POST",
      headers: jsonHeaders(userId, token),
      body: JSON.stringify({ reset }),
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

// --- project files (hidden project dataset, PLAN_datasets.md §15.2/F4.1) ----
//
// Every member lists and downloads; owner, admin, maintainer and super-admin
// upload, retry, move/rename and delete (`can_manage_files`). The UI never
// shows the word "dataset": these are the project's "File".

export type ProjectFile = DatasetDocument;

export type ProjectFilesList = {
  files: ProjectFile[];
  /** Compatibility alias returned by the backend. */
  documents?: ProjectFile[];
  total: number;
  usage: { documents: number; bytes: number };
  limits: DatasetLimits;
  can_manage_files: boolean;
};

export type ProjectFilesQuery = {
  folder?: string;
  q?: string;
  offset?: number;
  limit?: number;
};

/** List the project's files (paginated, optional folder / name filter). */
export async function listProjectFiles(
  userId: string,
  slug: string,
  opts: ProjectFilesQuery = {},
  token?: string | null,
): Promise<ProjectFilesList> {
  const params = new URLSearchParams();
  if (opts.folder) params.set("folder", opts.folder);
  if (opts.q?.trim()) params.set("q", opts.q.trim());
  if (opts.offset) params.set("offset", String(opts.offset));
  if (opts.limit) params.set("limit", String(opts.limit));
  const qs = params.toString();
  return check(
    await fetch(`${one(slug)}/files${qs ? `?${qs}` : ""}`, {
      headers: baseUserHeaders(userId, token),
    }),
  );
}

/**
 * Upload one file (owner/admin/maintainer). Answers at once with a queued /
 * parsing status; the file is processed in the background (poll the list).
 * `onConflict`: `"rename"` keeps both files (suffix "(2)"), `"replace"`
 * replaces the existing file in the same folder.
 */
export async function uploadProjectFile(
  userId: string,
  slug: string,
  file: File,
  opts: { folderPath?: string; onConflict?: "rename" | "replace" } = {},
  token?: string | null,
): Promise<ProjectFile> {
  const form = new FormData();
  form.append("file", file, file.name);
  if (opts.folderPath) form.append("folder_path", opts.folderPath);
  if (opts.onConflict) form.append("on_conflict", opts.onConflict);
  // No Content-Type: the browser sets the multipart boundary.
  return check(
    await fetch(`${one(slug)}/files`, {
      method: "POST",
      headers: baseUserHeaders(userId, token),
      body: form,
    }),
  );
}

/** One file with its pages metadata (every member). */
export async function getProjectFile(
  userId: string,
  slug: string,
  documentId: string,
  token?: string | null,
): Promise<ProjectFile> {
  return check(
    await fetch(`${one(slug)}/files/${encodeURIComponent(documentId)}`, {
      headers: baseUserHeaders(userId, token),
    }),
  );
}

/** Move to another folder and/or rename (owner/admin/maintainer). */
export async function patchProjectFile(
  userId: string,
  slug: string,
  documentId: string,
  body: { folder_path?: string; original_name?: string },
  token?: string | null,
): Promise<ProjectFile> {
  return check(
    await fetch(`${one(slug)}/files/${encodeURIComponent(documentId)}`, {
      method: "PATCH",
      headers: jsonHeaders(userId, token),
      body: JSON.stringify(body),
    }),
  );
}

/** Delete a file (owner/admin/maintainer). */
export async function deleteProjectFile(
  userId: string,
  slug: string,
  documentId: string,
  token?: string | null,
): Promise<{ ok: boolean; document: ProjectFile }> {
  return check(
    await fetch(`${one(slug)}/files/${encodeURIComponent(documentId)}`, {
      method: "DELETE",
      headers: baseUserHeaders(userId, token),
    }),
  );
}

/** Process the file again (owner/admin/maintainer), e.g. after configuring OCR. */
export async function retryProjectFile(
  userId: string,
  slug: string,
  documentId: string,
  token?: string | null,
): Promise<ProjectFile> {
  return check(
    await fetch(`${one(slug)}/files/${encodeURIComponent(documentId)}/retry`, {
      method: "POST",
      headers: baseUserHeaders(userId, token),
    }),
  );
}

/**
 * The original file as a Blob (every member). A plain link cannot carry the
 * Bearer token, so the caller saves the Blob through an object URL.
 */
export async function downloadProjectFile(
  userId: string,
  slug: string,
  documentId: string,
  token?: string | null,
): Promise<Blob> {
  const res = await fetch(
    `${one(slug)}/files/${encodeURIComponent(documentId)}/download`,
    { headers: baseUserHeaders(userId, token) },
  );
  if (!res.ok) await check(res);
  return res.blob();
}

/** Inline PDF preview (original PDF or normalized Office PDF). */
export async function getProjectFilePreviewBlob(
  userId: string,
  slug: string,
  documentId: string,
  token?: string | null,
): Promise<Blob> {
  const res = await fetch(
    `${one(slug)}/files/${encodeURIComponent(documentId)}/preview.pdf`,
    { headers: baseUserHeaders(userId, token) },
  );
  if (!res.ok) await check(res);
  return res.blob();
}

/** Extracted pages metadata of a file. */
export async function listProjectFilePages(
  userId: string,
  slug: string,
  documentId: string,
  token?: string | null,
): Promise<{ pages: DatasetDocumentPage[]; version?: number }> {
  return check(
    await fetch(`${one(slug)}/files/${encodeURIComponent(documentId)}/pages`, {
      headers: baseUserHeaders(userId, token),
    }),
  );
}

// --- per-project model overrides (embedding / rerank / OCR) ------------------
//
// Same contract as the admin dataset model settings, scoped to the project's
// hidden store. Any member can read them; owner / admin / maintainer can
// change them. `api_key` is masked as "***" when stored: sending it back
// unchanged keeps the secret, "" clears it.

export type ProjectModelMode = "default" | "custom";

export type ProjectEmbeddingProvider = "openai" | "vllm" | "ollama" | "google";

export type ProjectEmbeddingSettings = {
  mode: ProjectModelMode;
  provider: ProjectEmbeddingProvider | string;
  base_url: string;
  model: string;
  /** Stored secret masked as "***", or "" when none is stored. */
  api_key: string;
  has_api_key: boolean;
};

export type ProjectRerankSettings = {
  mode: ProjectModelMode;
  base_url: string;
  model: string;
  api_key: string;
  has_api_key: boolean;
};

export type ProjectOcrSettings = {
  mode: ProjectModelMode;
  base_url: string;
  model: string;
  api_key: string;
  has_api_key: boolean;
};

export type EffectiveProjectEmbedding = {
  source?: ProjectModelMode;
  provider?: string;
  base_url?: string;
  model?: string;
  builtin?: boolean;
};

export type EffectiveProjectRerank = {
  source?: ProjectModelMode;
  base_url?: string;
  model?: string;
  configured?: boolean;
};

export type EffectiveProjectOcr = {
  source?: ProjectModelMode;
  base_url?: string;
  model?: string;
  configured?: boolean;
  api_key_set?: boolean;
};

export type ProjectActiveGeneration = {
  generation: number;
  provider: string;
  base_url?: string;
  model: string;
  dimension?: number;
  status?: string;
};

export type ProjectModelSettings = {
  embedding: ProjectEmbeddingSettings;
  rerank: ProjectRerankSettings;
  ocr: ProjectOcrSettings;
  effective_embedding: EffectiveProjectEmbedding;
  effective_rerank: EffectiveProjectRerank;
  effective_ocr: EffectiveProjectOcr;
  embedding_outdated: boolean;
  active_generation: ProjectActiveGeneration | null;
};

export type ProjectModelSettingsPut = {
  embedding?: {
    mode: ProjectModelMode;
    provider?: string;
    base_url?: string;
    model?: string;
    api_key?: string;
  };
  rerank?: {
    mode: ProjectModelMode;
    base_url?: string;
    model?: string;
    api_key?: string;
  };
  ocr?: {
    mode: ProjectModelMode;
    base_url?: string;
    model?: string;
    api_key?: string;
  };
};

export type ProjectModelSettingsUpdateResponse = ProjectModelSettings & {
  reindex_started?: boolean;
  reindex_generation?: number | null;
  reindex_error?: string | null;
};

/** Model overrides of the project's files (any member can read). */
export async function getProjectModelSettings(
  userId: string,
  slug: string,
  token?: string | null,
): Promise<ProjectModelSettings> {
  return check(
    await fetch(`${one(slug)}/files/model-settings`, {
      headers: baseUserHeaders(userId, token),
    }),
  );
}

/**
 * Save the project's model overrides (owner / admin / maintainer). Changing
 * the effective embedding starts a blue/green reindex; the response may carry
 * `reindex_started` / `reindex_error`.
 */
export async function updateProjectModelSettings(
  userId: string,
  slug: string,
  body: ProjectModelSettingsPut,
  token?: string | null,
): Promise<ProjectModelSettingsUpdateResponse> {
  return check(
    await fetch(`${one(slug)}/files/model-settings`, {
      method: "PUT",
      headers: jsonHeaders(userId, token),
      body: JSON.stringify(body),
    }),
  );
}

/** Probe GET /models for one project override card (stored key when masked). */
export type ProjectModelProbeRequest = {
  section: "embedding" | "rerank" | "ocr";
  base_url: string;
  provider?: string;
  api_key?: string;
};

export type ProjectModelProbeResponse = {
  base_url: string;
  latency_ms: number;
  warning?: string | null;
  models: { data: { id: string }[] };
};

export async function probeProjectModelSettings(
  userId: string,
  slug: string,
  body: ProjectModelProbeRequest,
  token?: string | null,
): Promise<ProjectModelProbeResponse> {
  return check(
    await fetch(`${one(slug)}/files/model-settings/probe`, {
      method: "POST",
      headers: jsonHeaders(userId, token),
      body: JSON.stringify(body),
    }),
  );
}

/** Extracted text of one page of a file. */
export async function getProjectFilePage(
  userId: string,
  slug: string,
  documentId: string,
  pageNo: number,
  token?: string | null,
): Promise<DatasetDocumentPageText> {
  return check(
    await fetch(
      `${one(slug)}/files/${encodeURIComponent(documentId)}/pages/${encodeURIComponent(String(pageNo))}`,
      { headers: baseUserHeaders(userId, token) },
    ),
  );
}
