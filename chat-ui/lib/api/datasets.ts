/**
 * Shared document types and read-only agent dataset API client.
 *
 * Backend contracts:
 * - project files: `src/api/v1/projects.py` `/v1/projects/{slug}/files*`
 * - agent datasets: `src/api/v1/agent_datasets.py` `/v1/agents/{slug}/datasets*`
 *
 * The dataset terminology stays in this module (API layer): the chat UI calls
 * them "files" / "documents" and never shows the word "dataset".
 */

import { apiBase } from "@/lib/config";
import { baseUserHeaders } from "@/lib/api/aion";
import { check } from "@/lib/api/projects";

/** Lifecycle of an uploaded file (plan §8.1). */
export type DocumentStatus =
  | "queued"
  | "parsing"
  | "indexing"
  | "ready"
  | "partial"
  | "failed"
  | "stored_only"
  | "deleting"
  /** Legacy status still returned by old rows during migration. */
  | "processing";

/** Statuses for which the list should keep polling every 3 seconds. */
export const ACTIVE_DOCUMENT_STATUSES: ReadonlySet<string> = new Set([
  "queued",
  "parsing",
  "indexing",
  "deleting",
  "processing",
]);

export function isActiveDocumentStatus(status?: string | null): boolean {
  return Boolean(status && ACTIVE_DOCUMENT_STATUSES.has(status));
}

export type DatasetDocument = {
  id: string;
  dataset_id: string;
  folder_path: string;
  original_name: string;
  /** Compatibility alias of `original_name` returned by the backend. */
  name: string;
  stored_name?: string;
  mime?: string | null;
  size_bytes: number;
  version: number;
  status: DocumentStatus | string;
  parser?: string | null;
  page_count?: number | null;
  pages_total?: number | null;
  pages_done?: number | null;
  pages_failed?: number | null;
  error_code?: string | null;
  error_message?: string | null;
  message?: string | null;
  warning?: string | null;
  uploaded_at?: string | null;
  parsed_at?: string | null;
  /** `folder/name` (empty folder → just the name). */
  path?: string;
  /** Upload answer only: duplicate of a previous upload and replacement flag. */
  duplicate_of?: string | null;
  replaced?: boolean;
};

export type DatasetDocumentPage = {
  page_no: number;
  kind?: string | null;
  status?: string | null;
  char_count?: number | null;
  section?: string | null;
  version?: number | null;
};

/** Limits returned by `GET /v1/projects/{slug}/files` (`limits`). */
export type DatasetLimits = {
  max_file_mb?: number;
  max_documents_per_dataset?: number;
  max_dataset_mb?: number;
  max_pages_per_document?: number;
  max_archive_files?: number;
  max_archive_unpacked_mb?: number;
  parse_concurrency?: number;
  /** Optional, not returned by the new settings shape. */
  allowed_types?: string[];
};

export type DatasetDocumentPageText = {
  page: DatasetDocumentPage;
  text: string;
};

// --- read-only agent datasets ---------------------------------------------------------

export type AgentDataset = {
  id: string;
  name: string;
  description?: string | null;
  documents_count: number;
  users_can_download: boolean;
  show_original_documents?: boolean;
  language?: string | null;
};

export type AgentDocument = DatasetDocument & {
  dataset_name?: string;
  users_can_download?: boolean;
  show_original_documents?: boolean;
};

const agentsBase = () => `${apiBase()}/v1/agents`;

/** Datasets linked to a global agent the caller may use (404 if denied). */
export async function listAgentDatasets(
  userId: string,
  slug: string,
  token?: string | null,
): Promise<AgentDataset[]> {
  const res = await check<{ datasets?: AgentDataset[] }>(
    await fetch(`${agentsBase()}/${encodeURIComponent(slug)}/datasets`, {
      headers: baseUserHeaders(userId, token),
    }),
  );
  return res.datasets ?? [];
}

/**
 * Flat document list across the agent's linked datasets, with optional name
 * search and pagination (`GET /v1/agents/{slug}/documents`).
 */
export async function listAgentDocuments(
  userId: string,
  slug: string,
  opts: { q?: string; offset?: number; limit?: number } = {},
  token?: string | null,
): Promise<{ documents: AgentDocument[]; total: number }> {
  const params = new URLSearchParams();
  if (opts.q?.trim()) params.set("q", opts.q.trim());
  if (opts.offset) params.set("offset", String(opts.offset));
  if (opts.limit) params.set("limit", String(opts.limit));
  const qs = params.toString();
  const url = `${agentsBase()}/${encodeURIComponent(slug)}/documents${qs ? `?${qs}` : ""}`;
  const res = await check<{ documents?: AgentDocument[]; total?: number }>(
    await fetch(url, { headers: baseUserHeaders(userId, token) }),
  );
  return { documents: res.documents ?? [], total: res.total ?? 0 };
}

/** Documents of one linked agent dataset (nested route). */
export async function listAgentDatasetDocuments(
  userId: string,
  slug: string,
  datasetId: string,
  opts: { folder?: string; q?: string; offset?: number; limit?: number } = {},
  token?: string | null,
): Promise<{
  dataset_id: string;
  documents: DatasetDocument[];
  total: number;
  users_can_download: boolean;
}> {
  const params = new URLSearchParams();
  if (opts.folder) params.set("folder", opts.folder);
  if (opts.q?.trim()) params.set("q", opts.q.trim());
  if (opts.offset) params.set("offset", String(opts.offset));
  if (opts.limit) params.set("limit", String(opts.limit));
  const qs = params.toString();
  const url = `${agentsBase()}/${encodeURIComponent(slug)}/datasets/${encodeURIComponent(datasetId)}/documents${qs ? `?${qs}` : ""}`;
  return check(
    await fetch(url, { headers: baseUserHeaders(userId, token) }),
  );
}

/** Metadata of one linked document (viewer resolution by id). */
export async function getAgentDocument(
  userId: string,
  slug: string,
  documentId: string,
  token?: string | null,
): Promise<AgentDocument> {
  return check(
    await fetch(
      `${agentsBase()}/${encodeURIComponent(slug)}/documents/${encodeURIComponent(documentId)}`,
      { headers: baseUserHeaders(userId, token) },
    ),
  );
}

/** Extracted pages metadata of a linked document. */
export async function listAgentDocumentPages(
  userId: string,
  slug: string,
  documentId: string,
  token?: string | null,
): Promise<{ pages: DatasetDocumentPage[]; version?: number }> {
  return check(
    await fetch(
      `${agentsBase()}/${encodeURIComponent(slug)}/documents/${encodeURIComponent(documentId)}/pages`,
      { headers: baseUserHeaders(userId, token) },
    ),
  );
}

/** Extracted text of one page of a linked document. */
export async function getAgentDocumentPage(
  userId: string,
  slug: string,
  documentId: string,
  pageNo: number,
  token?: string | null,
): Promise<DatasetDocumentPageText> {
  return check(
    await fetch(
      `${agentsBase()}/${encodeURIComponent(slug)}/documents/${encodeURIComponent(documentId)}/pages/${encodeURIComponent(String(pageNo))}`,
      { headers: baseUserHeaders(userId, token) },
    ),
  );
}

/** Inline PDF preview of a linked document (403 when downloads are disabled). */
export async function getAgentDocumentPreviewBlob(
  userId: string,
  slug: string,
  documentId: string,
  token?: string | null,
): Promise<Blob> {
  const res = await fetch(
    `${agentsBase()}/${encodeURIComponent(slug)}/documents/${encodeURIComponent(documentId)}/preview.pdf`,
    { headers: baseUserHeaders(userId, token) },
  );
  if (!res.ok) await check(res);
  return res.blob();
}

/**
 * Original file as a Blob. A plain link cannot carry the Bearer token, so the
 * caller saves/opens the Blob through an object URL. Throws
 * `document_download_disabled` (403) when downloads are off for the dataset.
 */
export async function downloadAgentDocument(
  userId: string,
  slug: string,
  documentId: string,
  datasetId?: string | null,
  token?: string | null,
): Promise<Blob> {
  const url = datasetId
    ? `${agentsBase()}/${encodeURIComponent(slug)}/datasets/${encodeURIComponent(datasetId)}/documents/${encodeURIComponent(documentId)}/download`
    : `${agentsBase()}/${encodeURIComponent(slug)}/documents/${encodeURIComponent(documentId)}/download`;
  const res = await fetch(url, { headers: baseUserHeaders(userId, token) });
  if (!res.ok) await check(res);
  return res.blob();
}
