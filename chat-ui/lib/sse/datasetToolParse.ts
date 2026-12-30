/**
 * Parsing helpers for the native dataset tools (`dataset_search`,
 * `dataset_read_pages`, `dataset_list_documents`, `dataset_grep`,
 * `dataset_fetch_file`) used by the chat tool cards, citation previews and
 * compact activity trail.
 *
 * Tool output is JSON (`src/runtime/dataset_tools.py`); document excerpts are
 * wrapped in `<untrusted_document_content>` tags and stripped for display.
 */

export const DATASET_TOOL_NAMES = new Set([
  "dataset_search",
  "dataset_read_pages",
  "dataset_list_documents",
  "dataset_grep",
  "dataset_fetch_file",
  "dataset_view_page",
]);

export function isDatasetTool(name: string): boolean {
  const base = (name || "").split("-").pop()?.toLowerCase() ?? "";
  return DATASET_TOOL_NAMES.has(base);
}

export type DatasetSearchPassage = {
  document_id?: string;
  dataset_id?: string;
  file_name?: string;
  folder_path?: string;
  page_start?: number;
  page_end?: number;
  score?: number;
  citation?: string;
  text?: string;
  section?: string;
};

export type DatasetReadPage = {
  page_no: number;
  kind?: string | null;
  status?: string | null;
  section?: string | null;
  text?: string;
  truncated?: boolean;
};

export type DatasetListDocument = {
  id?: string;
  dataset_id?: string;
  dataset_name?: string;
  name?: string;
  folder_path?: string;
  path?: string;
  status?: string;
  page_count?: number | null;
  pages_failed?: number | null;
  error_code?: string | null;
};

export type DatasetGrepMatch = {
  document_id?: string;
  dataset_id?: string;
  file_name?: string;
  folder_path?: string;
  path?: string;
  citation?: string;
  page_no?: number;
  line?: number;
  snippet?: string;
};

export type ParsedDatasetTool =
  | {
      kind: "search";
      ok: boolean;
      error?: string;
      message?: string;
      passages: DatasetSearchPassage[];
      warnings: string[];
      notice?: string | null;
      candidate_count?: number;
    }
  | {
      kind: "read_pages";
      ok: boolean;
      error?: string;
      message?: string;
      document_id?: string;
      dataset_id?: string;
      file_name?: string;
      folder_path?: string;
      pages: DatasetReadPage[];
      truncated?: boolean;
      next_hint?: string | null;
      citation?: string;
    }
  | {
      kind: "list";
      ok: boolean;
      error?: string;
      message?: string;
      documents: DatasetListDocument[];
      total: number;
      offset?: number;
      limit?: number;
    }
  | {
      kind: "grep";
      ok: boolean;
      error?: string;
      message?: string;
      matches: DatasetGrepMatch[];
      truncated?: boolean;
    }
  | {
      kind: "fetch";
      ok: boolean;
      error?: string;
      message?: string;
      document_id?: string;
      dataset_id?: string;
      file_name?: string;
      folder_path?: string;
      relative_path?: string;
      size_bytes?: number;
      citation?: string;
    };

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

function asArray(value: unknown): unknown[] {
  return Array.isArray(value) ? value : [];
}

function asString(value: unknown): string | undefined {
  return typeof value === "string" ? value : value == null ? undefined : String(value);
}

function asNumber(value: unknown): number | undefined {
  const n = typeof value === "number" ? value : Number(value);
  return Number.isFinite(n) ? n : undefined;
}

/** Remove the untrusted-data wrapper added by the backend before display. */
export function sanitizeDatasetExcerpt(text?: string | null): string {
  if (!text) return "";
  return String(text)
    .replace(/<\/?untrusted_document_content[^>]*>/gi, "")
    .trim();
}

/** Parse a dataset tool JSON output; returns null for malformed output. */
export function parseDatasetToolOutput(
  name: string,
  output?: string | null,
): ParsedDatasetTool | null {
  if (!output) return null;
  const raw = output.trim();
  if (!raw.startsWith("{")) return null;
  let parsed: Record<string, unknown>;
  try {
    parsed = asRecord(JSON.parse(raw));
  } catch {
    return null;
  }
  const ok = parsed.ok !== false;
  const error = asString(parsed.error);
  const message = asString(parsed.message);
  const base = (name || "").split("-").pop()?.toLowerCase() ?? "";
  if (base === "dataset_search") {
    const passages = asArray(parsed.passages).map((p) => {
      const r = asRecord(p);
      return {
        document_id: asString(r.document_id),
        dataset_id: asString(r.dataset_id),
        file_name: asString(r.file_name),
        folder_path: asString(r.folder_path),
        page_start: asNumber(r.page_start),
        page_end: asNumber(r.page_end),
        score: asNumber(r.score),
        citation: asString(r.citation),
        text: asString(r.text),
        section: asString(r.section),
      };
    });
    return {
      kind: "search",
      ok,
      error,
      message,
      passages,
      warnings: asArray(parsed.warnings).map((w) => String(w)),
      notice: parsed.notice == null ? null : asString(parsed.notice),
      candidate_count: asNumber(parsed.candidate_count),
    };
  }
  if (base === "dataset_read_pages") {
    return {
      kind: "read_pages",
      ok,
      error,
      message,
      document_id: asString(parsed.document_id),
      dataset_id: asString(parsed.dataset_id),
      file_name: asString(parsed.file_name),
      folder_path: asString(parsed.folder_path),
      pages: asArray(parsed.pages).map((p) => {
        const r = asRecord(p);
        return {
          page_no: asNumber(r.page_no) ?? 0,
          kind: asString(r.kind) ?? null,
          status: asString(r.status) ?? null,
          section: asString(r.section) ?? null,
          text: asString(r.text),
          truncated: Boolean(r.truncated),
        };
      }),
      truncated: Boolean(parsed.truncated),
      next_hint: parsed.next_hint == null ? null : asString(parsed.next_hint),
      citation: asString(parsed.citation),
    };
  }
  if (base === "dataset_list_documents") {
    return {
      kind: "list",
      ok,
      error,
      message,
      documents: asArray(parsed.documents).map((d) => {
        const r = asRecord(d);
        return {
          id: asString(r.id),
          dataset_id: asString(r.dataset_id),
          dataset_name: asString(r.dataset_name),
          name: asString(r.name),
          folder_path: asString(r.folder_path),
          path: asString(r.path),
          status: asString(r.status),
          page_count: asNumber(r.page_count) ?? null,
          pages_failed: asNumber(r.pages_failed) ?? null,
          error_code: asString(r.error_code) ?? null,
        };
      }),
      total: asNumber(parsed.total) ?? asArray(parsed.documents).length,
      offset: asNumber(parsed.offset),
      limit: asNumber(parsed.limit),
    };
  }
  if (base === "dataset_grep") {
    return {
      kind: "grep",
      ok,
      error,
      message,
      matches: asArray(parsed.matches).map((m) => {
        const r = asRecord(m);
        return {
          document_id: asString(r.document_id),
          dataset_id: asString(r.dataset_id),
          file_name: asString(r.file_name),
          folder_path: asString(r.folder_path),
          path: asString(r.path),
          citation: asString(r.citation),
          page_no: asNumber(r.page_no),
          line: asNumber(r.line),
          snippet: asString(r.snippet),
        };
      }),
      truncated: Boolean(parsed.truncated),
    };
  }
  if (base === "dataset_fetch_file") {
    return {
      kind: "fetch",
      ok,
      error,
      message,
      document_id: asString(parsed.document_id),
      dataset_id: asString(parsed.dataset_id),
      file_name: asString(parsed.file_name),
      folder_path: asString(parsed.folder_path),
      relative_path: asString(parsed.relative_path),
      size_bytes: asNumber(parsed.size_bytes),
      citation: asString(parsed.citation),
    };
  }
  return null;
}

/** Friendly i18n key of a dataset tool name (fallback to raw name). */
export function datasetToolLabelKey(name: string): string | null {
  const base = (name || "").split("-").pop()?.toLowerCase() ?? "";
  if (base === "dataset_search") return "chat.tool.dataset_search";
  if (base === "dataset_read_pages") return "chat.tool.dataset_read_pages";
  if (base === "dataset_list_documents") return "chat.tool.dataset_list";
  if (base === "dataset_grep") return "chat.tool.dataset_grep";
  if (base === "dataset_fetch_file") return "chat.tool.dataset_fetch";
  if (base === "dataset_view_page") return "chat.tool.dataset_view";
  return null;
}

/** Concise input preview for compact rows and running labels. */
export function datasetToolInputPreview(input: unknown): string {
  if (!input || typeof input !== "object") return "";
  const obj = input as Record<string, unknown>;
  const parts: string[] = [];
  if (typeof obj.question === "string" && obj.question.trim()) {
    parts.push(`"${obj.question.trim().slice(0, 70)}"`);
  }
  if (Array.isArray(obj.queries) && obj.queries.length > 1) {
    parts.push(`+${obj.queries.length - 1} query`);
  }
  if (typeof obj.pattern === "string" && obj.pattern.trim()) {
    parts.push(`/${obj.pattern.trim().slice(0, 60)}/`);
  }
  if (typeof obj.name_contains === "string" && obj.name_contains.trim()) {
    parts.push(obj.name_contains.trim().slice(0, 60));
  }
  if (typeof obj.folder === "string" && obj.folder.trim()) {
    parts.push(`📁 ${obj.folder.trim().slice(0, 40)}`);
  }
  if (typeof obj.dataset === "string" && obj.dataset.trim()) {
    parts.push(obj.dataset.trim().slice(0, 40));
  }
  if (Array.isArray(obj.pages) && obj.pages.length > 0) {
    const first = obj.pages[0];
    if (Array.isArray(first)) {
      parts.push(
        first.length > 1 && first[0] !== first[1]
          ? `p. ${first[0]}–${first[1]}`
          : `p. ${first[0]}`,
      );
    }
  }
  if (typeof obj.document_id === "string" && obj.document_id) {
    parts.push(obj.document_id.slice(0, 10));
  }
  return parts.join(" · ");
}

type ToolEntryLike = { kind?: string; name?: string; output?: string };

export type CitationMessageLike = {
  id?: string;
  role?: string;
  segments?: ToolEntryLike[];
  timeline?: ToolEntryLike[];
  steps?: Array<{ name?: string; output?: string | null }>;
};

/** Tool name/output pairs of a message (segments/timeline or legacy steps). */
export function messageToolEntries(
  msg: CitationMessageLike,
): Array<{ name: string; output?: string }> {
  const saved = msg.segments ?? msg.timeline;
  if (saved && saved.length > 0) {
    return saved
      .filter((seg) => seg.kind === "tool" && seg.name)
      .map((seg) => ({ name: String(seg.name), output: seg.output }));
  }
  if (msg.steps && msg.steps.length > 0) {
    return msg.steps
      .filter((step) => step.name)
      .map((step) => ({
        name: String(step.name),
        output: step.output ?? undefined,
      }));
  }
  return [];
}

export type CitationToolContext = {
  documentId?: string;
  datasetId?: string;
  excerpts: string[];
};

/**
 * Find matching tool output metadata / excerpts for a citation in a message
 * (or across the conversation as fallback when the file is not accessible).
 */
export function findCitationToolContext(
  messages: CitationMessageLike[] | undefined,
  filename: string,
  page: number,
  messageId?: string,
  folderPath?: string,
): CitationToolContext {
  const target = (filename || "").trim().toLowerCase();
  if (!target) return { excerpts: [] };
  const normFolder = (value?: string | null) =>
    String(value || "")
      .replace(/\\/g, "/")
      .replace(/^\/+|\/+$/g, "")
      .toLowerCase();
  const hasFolderTarget = folderPath !== undefined;
  const targetFolder = normFolder(folderPath);
  const ordered = messageId
    ? [
        ...(messages ?? []).filter((m) => (m as { id?: string }).id === messageId),
        ...(messages ?? []).filter((m) => (m as { id?: string }).id !== messageId),
      ]
    : messages ?? [];
  let documentId: string | undefined;
  let datasetId: string | undefined;
  const excerpts: string[] = [];
  const sameFolder = (folder?: string | null) => {
    if (!hasFolderTarget) return true;
    return normFolder(folder) === targetFolder;
  };
  const sameFile = (name?: string, folder?: string | null) =>
    Boolean(name && name.trim().toLowerCase() === target && sameFolder(folder));
  for (const msg of ordered) {
    for (const entry of messageToolEntries(msg)) {
      if (!isDatasetTool(entry.name)) continue;
      const parsed = parseDatasetToolOutput(entry.name, entry.output);
      if (!parsed || !parsed.ok) continue;
      if (parsed.kind === "search") {
        for (const p of parsed.passages) {
          if (!sameFile(p.file_name, p.folder_path)) continue;
          const from = p.page_start ?? page;
          const to = p.page_end ?? from;
          if (page < from || page > to) continue;
          if (!documentId && p.document_id) documentId = p.document_id;
          if (!datasetId && p.dataset_id) datasetId = p.dataset_id;
          const text = sanitizeDatasetExcerpt(p.text);
          if (text) excerpts.push(text.slice(0, 1200));
        }
      } else if (parsed.kind === "read_pages") {
        if (!sameFile(parsed.file_name, parsed.folder_path)) continue;
        if (!documentId && parsed.document_id) documentId = parsed.document_id;
        for (const p of parsed.pages) {
          if (p.page_no !== page) continue;
          const text = sanitizeDatasetExcerpt(p.text);
          if (text) excerpts.push(text.slice(0, 1200));
        }
        if (parsed.pages.length && !parsed.pages.some((p) => p.page_no === page)) {
          const first = sanitizeDatasetExcerpt(parsed.pages[0]?.text);
          if (first) excerpts.push(first.slice(0, 1200));
        }
      } else if (parsed.kind === "grep") {
        for (const m of parsed.matches) {
          if (!sameFile(m.file_name, m.folder_path) || (m.page_no ?? page) !== page) continue;
          if (!documentId && m.document_id) documentId = m.document_id;
          if (!datasetId && m.dataset_id) datasetId = m.dataset_id;
          if (m.snippet) excerpts.push(m.snippet.slice(0, 800));
        }
      } else if (parsed.kind === "fetch") {
        if (!sameFile(parsed.file_name, parsed.folder_path)) continue;
        if (!documentId && parsed.document_id) documentId = parsed.document_id;
      } else if (parsed.kind === "list") {
        for (const d of parsed.documents) {
          if (!sameFile(d.name, d.folder_path)) continue;
          if (!documentId && d.id) documentId = d.id;
          if (!datasetId && d.dataset_id) datasetId = d.dataset_id;
        }
      }
      if (excerpts.length >= 3) break;
    }
  }
  return { documentId, datasetId, excerpts: Array.from(new Set(excerpts)).slice(0, 3) };
}
