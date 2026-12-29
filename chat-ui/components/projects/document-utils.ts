/**
 * Shared formatting / error helpers of the project and agent file panels.
 *
 * Backend error codes are stable (`src/datasets/errors.py`); the helpers map
 * them to the five translated locales. The word "dataset" is never displayed.
 */

import { ProjectsError } from "@/lib/api/projects";
import { isActiveDocumentStatus, type DatasetDocument } from "@/lib/api/datasets";
import type { useT } from "@/lib/i18n/use-t";

/** Poll interval while at least one file is queued / parsing / indexing / deleting. */
export const POLL_MS = 3000;

export type Translate = ReturnType<typeof useT>;

/** "1,2 MB" / "820 KB" in the UI language. */
export function formatSize(bytes: number): string {
  if (bytes >= 1024 * 1024) {
    return `${(bytes / (1024 * 1024)).toLocaleString(undefined, {
      maximumFractionDigits: 1,
    })} MB`;
  }
  return `${Math.max(1, Math.round(bytes / 1024))} KB`;
}

/** Whether any file of a list is still active (poll the list every 3s). */
export function hasActiveDocuments(docs: Array<{ status?: string | null }>): boolean {
  return docs.some((d) => isActiveDocumentStatus(d.status));
}

const ERROR_KEYS: Record<string, string> = {
  file_type_not_allowed: "projects_ws.docs_err_type",
  file_too_large: "projects_ws.docs_err_size",
  dataset_documents_limit: "projects_ws.docs_err_count",
  dataset_storage_limit: "projects_ws.docs_err_storage",
  document_duplicate: "projects_ws.docs_err_duplicate",
  document_name_conflict: "projects_ws.docs_err_conflict",
  file_empty: "projects_ws.docs_err_empty",
  invalid_folder_path: "projects_ws.docs_err_folder",
  invalid_conflict_mode: "projects_ws.docs_err_policy",
  document_processing: "projects_ws.docs_err_processing",
  document_busy: "projects_ws.docs_err_processing",
  document_not_found: "projects_ws.docs_err_missing",
  file_missing: "projects_ws.docs_err_missing",
  page_not_found: "projects_ws.docs_err_page",
  project_owner_only: "projects_ws.docs_err_owner",
  dataset_not_found: "projects_ws.docs_err_policy",
  dataset_invalid: "projects_ws.docs_err_policy",
  dataset_settings_invalid: "projects_ws.docs_err_policy",
  dataset_project_forbidden: "projects_ws.docs_err_policy",
  document_download_disabled: "artifacts.agent_files_download_disabled",
  invalid_slug: "projects_ws.docs_err_policy",
  ocr_not_configured: "projects_ws.docs_failed_ocr",
  parse_failed: "projects_ws.docs_failed",
  parse_timeout: "projects_ws.docs_failed",
  unsupported_type: "projects_ws.docs_failed_type",
  archive_corrupt: "projects_ws.docs_failed_archive",
  archive_password_protected: "projects_ws.docs_failed_archive",
  archive_limit_exceeded: "projects_ws.docs_failed_archive",
  archive_invalid_entry: "projects_ws.docs_failed_archive",
  archive_nested_too_deep: "projects_ws.docs_failed_archive",
  storage_error: "projects_ws.docs_failed",
  datasets_disabled: "projects_ws.docs_err_policy",
  // Legacy codes removed from the backend; kept for old stored messages.
  project_document_type_not_allowed: "projects_ws.docs_err_type",
  project_document_too_large: "projects_ws.docs_err_size",
  project_documents_limit: "projects_ws.docs_err_count",
  project_storage_limit: "projects_ws.docs_err_storage",
  project_document_duplicate: "projects_ws.docs_err_duplicate",
  project_document_empty: "projects_ws.docs_err_empty",
};

/** Translated text of an upload / action error (backend `detail.code`). */
export function errorText(t: Translate, err: unknown, fileName?: string): string {
  const prefix = fileName ? `${fileName}: ` : "";
  if (err instanceof ProjectsError) {
    const key = ERROR_KEYS[err.code];
    if (key) {
      return (
        prefix +
        t(key, {
          limit: String(err.limit ?? err.details?.limit ?? ""),
          name: String(err.details?.name ?? ""),
        })
      );
    }
  }
  return prefix + (err instanceof Error ? err.message : String(err));
}

/** Short, translated status label of a file (used in rows and cards). */
function statusLabel(t: Translate, d: DatasetDocument): string {
  const done = d.pages_done ?? null;
  const total = d.pages_total ?? d.page_count ?? null;
  switch (d.status) {
    case "queued":
      return t("projects_ws.docs_queued");
    case "parsing":
    case "processing":
      return done && total
        ? t("projects_ws.docs_progress", { done, total })
        : t("projects_ws.docs_processing");
    case "indexing":
      return t("projects_ws.docs_indexing");
    case "deleting":
      return t("projects_ws.docs_deleting");
    case "stored_only":
      return t("projects_ws.docs_stored_only");
    default:
      return "";
  }
}

/** Readable failure reason from stable error codes (old `message` strings too). */
function failureReason(t: Translate, d: DatasetDocument): string {
  const raw = `${d.error_code ?? ""} ${d.message ?? ""} ${d.error_message ?? ""}`;
  const code = (d.error_code || d.message || d.error_message || "").trim();
  if (raw.includes("ocr_not_configured") || raw.includes("OCR not configured") || raw.includes("ocr_failed")) {
    return t("projects_ws.docs_failed_ocr");
  }
  if (raw.includes("conversion_")) return t("projects_ws.docs_failed_conversion");
  if (raw.includes("archive_")) return t("projects_ws.docs_failed_archive");
  if (raw.includes("file_missing") || raw.includes("missing file")) return t("projects_ws.docs_failed_missing");
  if (raw.includes("unsupported_type") || raw.includes("file_type_not_allowed")) {
    return t("projects_ws.docs_failed_type");
  }
  if (raw.includes("file_empty")) return t("projects_ws.docs_err_empty");
  if (raw.includes("no_text")) return t("projects_ws.docs_failed_no_text");
  if (raw.includes("parse_failed") || raw.includes("parse_timeout") || !code) {
    return t("projects_ws.docs_failed");
  }
  return `${t("projects_ws.docs_failed")} (${code})`;
}

/**
 * Second line of a file row: size plus processing state / readable error.
 * `warn` highlights failures and partial results in amber.
 */
export function docMeta(t: Translate, d: DatasetDocument): { text: string; warn: boolean } {
  const size = formatSize(d.size_bytes ?? 0);
  if (isActiveDocumentStatus(d.status)) {
    return { text: `${size} · ${statusLabel(t, d)}`, warn: false };
  }
  if (d.status === "failed") {
    return { text: `${size} · ${failureReason(t, d)}`, warn: true };
  }
  if (d.status === "stored_only") {
    const reason = d.warning || d.error_message || "";
    return {
      text: `${size} · ${t("projects_ws.docs_stored_only")}${reason ? ` · ${reason}` : ""}`,
      warn: true,
    };
  }
  const pages = d.page_count ?? 0;
  const units =
    pages > 0
      ? t("projects_ws.docs_pages", { count: pages })
      : t("projects_ws.docs_no_pages");
  if (d.status === "partial" || (d.pages_failed ?? 0) > 0) {
    return {
      text: `${size} · ${units} · ${t("projects_ws.docs_note_no_text")}`,
      warn: true,
    };
  }
  const warning = d.warning ?? "";
  if (warning.includes("page_limit")) {
    return {
      text: `${size} · ${t("projects_ws.docs_note_limit", {
        count: d.page_count ?? 0,
        total: d.pages_total ?? 0,
      })}`,
      warn: true,
    };
  }
  if (warning.includes("no_text") || warning.includes("ocr")) {
    return {
      text: `${size} · ${units} · ${t("projects_ws.docs_note_no_text")}`,
      warn: true,
    };
  }
  return { text: `${size} · ${units}`, warn: false };
}

/** Whether a file can be downloaded (always true for project files). */
export function canDownload(d: DatasetDocument, usersCanDownload = true): boolean {
  return usersCanDownload && d.status !== "deleting";
}
