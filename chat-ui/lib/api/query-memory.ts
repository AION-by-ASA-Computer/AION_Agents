/**
 * Client of the personal SQL QueryMemory API (`/v1/query-memory/queries*`).
 *
 * Saved SQL queries are personal (projects phase 4): each user sees, edits and
 * deletes only their own rows, listed per agent profile. Every row records the
 * database it ran against (`database_key`, e.g.
 * `toolbox-postgres:db.host/sales`; null when unknown). Used by the "Query
 * SQL" tab of the memory dock (`components/query-memory/QueryMemoryPanel.tsx`).
 * The legacy `/v1/query-memory/projects*` endpoints were removed (projects phase 6).
 */

import { apiBase } from "../config";
import { jsonHeaders } from "./aion";

/** One saved SQL query of the caller. */
export type SqlQueryRow = {
  id: number;
  user_request: string;
  sql_text: string;
  is_verified: boolean;
  success_count: number;
  last_used_at?: string | null;
  created_at?: string | null;
  /** Database the query ran against; null/absent = unknown database. */
  database_key?: string | null;
};

/** Backend `detail` as text (string detail, else `detail.code`, else HTTP status). */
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

/**
 * List the caller's saved queries.
 *
 * @param profile - agent profile slug the queries were saved with (omit = all).
 * @param opts.q - full-text filter on request / SQL.
 * @param opts.verified_only - only queries marked as verified.
 */
export async function fetchSqlQueries(
  userId: string,
  profile?: string,
  token?: string | null,
  opts?: { q?: string; verified_only?: boolean; limit?: number }
): Promise<SqlQueryRow[]> {
  const params = new URLSearchParams();
  if (profile) params.set("profile", profile);
  if (opts?.q) params.set("q", opts.q);
  if (opts?.verified_only) params.set("verified_only", "true");
  if (opts?.limit) params.set("limit", String(opts.limit));
  const qs = params.toString();
  const r = await fetch(`${apiBase()}/v1/query-memory/queries${qs ? `?${qs}` : ""}`, {
    headers: jsonHeaders(userId, token),
  });
  if (!r.ok) {
    throw new Error(await parseError(r));
  }
  return r.json();
}

/** Edit one of the caller's queries (request text, SQL, verified flag). */
export async function patchSqlQuery(
  userId: string,
  id: number,
  body: { user_request?: string; sql_text?: string; is_verified?: boolean },
  token?: string | null
): Promise<void> {
  const r = await fetch(`${apiBase()}/v1/query-memory/queries/${id}`, {
    method: "PATCH",
    headers: jsonHeaders(userId, token),
    body: JSON.stringify(body),
  });
  if (!r.ok) {
    throw new Error(await parseError(r));
  }
}

/** Delete one of the caller's queries. */
export async function deleteSqlQuery(
  userId: string,
  id: number,
  token?: string | null
): Promise<void> {
  const r = await fetch(`${apiBase()}/v1/query-memory/queries/${id}`, {
    method: "DELETE",
    headers: jsonHeaders(userId, token),
  });
  if (!r.ok) {
    throw new Error(await parseError(r));
  }
}
