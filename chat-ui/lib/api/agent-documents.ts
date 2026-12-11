/**
 * Client of the read-only agent knowledge documents API
 * (`/v1/agents/{slug}/documents*`, backend `src/api/v1/agent_documents.py`).
 *
 * An admin attaches company documents to a global agent from admin-ui →
 * Agents → Documents; every user allowed to use that agent sees them in the
 * chat's right-hand files panel (`AgentFilesSection`) and can download the
 * originals. Upload / retry / delete are admin-only and not exposed here.
 * Documents have the same shape as project documents (`ProjectDocument`).
 */

import { apiBase } from "@/lib/config";
import { baseUserHeaders } from "@/lib/api/aion";
import { check, type ProjectDocument } from "@/lib/api/projects";

/** Same fields as a project document; `path` is `agent/docs/<file>`. */
export type AgentDocument = ProjectDocument;

const one = (slug: string) => `${apiBase()}/v1/agents/${encodeURIComponent(slug)}/documents`;

/**
 * Documents of an agent the caller may use. Answers 404 (`ProjectsError`)
 * for unknown agents, personal agents and agents the caller cannot use.
 */
export async function listAgentDocuments(
  userId: string,
  slug: string,
  token?: string | null,
): Promise<{ documents: AgentDocument[] }> {
  return check(await fetch(one(slug), { headers: baseUserHeaders(userId, token) }));
}

/**
 * The original file as a Blob. A plain link cannot carry the Bearer token,
 * so the caller saves the Blob through an object URL.
 */
export async function downloadAgentDocument(
  userId: string,
  slug: string,
  documentId: number,
  token?: string | null,
): Promise<Blob> {
  const res = await fetch(`${one(slug)}/${documentId}/download`, {
    headers: baseUserHeaders(userId, token),
  });
  if (!res.ok) await check(res);
  return res.blob();
}
