/**
 * Shared API shapes and small formatting helpers of the admin Dataset page.
 *
 * Field names mirror `src/datasets/service.py` serializers (`dataset_out`,
 * `generation_out`, `document_out`, `page_out`) and the queue/retrieval
 * outputs, so components and backend stay easy to compare.
 */

export interface DatasetGeneration {
  id: string;
  dataset_id: string;
  generation: number;
  provider: string;
  base_url?: string | null;
  model: string;
  dimension: number;
  collection: string;
  chunk_size: number;
  chunk_overlap: number;
  language: string;
  status: string;
  documents_total: number;
  documents_done: number;
  documents_failed: number;
  created_by?: string | null;
  created_at?: string | null;
  activated_at?: string | null;
}

export interface DatasetLimits {
  tenant_id?: string;
  score_threshold: number;
  candidates_per_query: number;
  results_top_k: number;
  max_file_mb: number;
  max_documents_per_dataset: number;
  max_dataset_mb: number;
  max_pages_per_document: number;
  max_archive_files: number;
  max_archive_unpacked_mb: number;
  parse_concurrency: number;
}

export interface Dataset {
  id: string;
  name: string;
  slug: string;
  description?: string | null;
  documents_count?: number | null;
  size_bytes?: number | null;
  active_generation?: number | null;
  generation?: DatasetGeneration | null;
  agents?: string[];
  users_can_download?: boolean;
  show_original_documents?: boolean;
  language?: string;
  chunk_size?: number | null;
  chunk_overlap?: number | null;
  created_at?: string | null;
  updated_at?: string | null;
  manageable?: boolean;
  kind?: string;
  generations?: DatasetGeneration[];
  limits?: DatasetLimits;
}

export interface DatasetDocument {
  id: string;
  dataset_id: string;
  folder_path: string;
  original_name: string;
  name: string;
  mime?: string | null;
  size_bytes: number;
  version: number;
  status: string;
  sha256?: string | null;
  parser?: string | null;
  page_count?: number | null;
  pages_total?: number | null;
  pages_done?: number | null;
  pages_failed?: number | null;
  error_code?: string | null;
  error_message?: string | null;
  warning?: string | null;
  uploaded_at?: string | null;
  parsed_at?: string | null;
  path?: string;
}

export interface DatasetDocumentPage {
  page_no: number;
  kind?: string | null;
  status?: string;
  char_count?: number;
  section?: string | null;
  version?: number;
}

export interface DocumentSummary {
  total: number;
  indexed: number;
  partial: number;
  in_progress: number;
  errors: number;
  stored_only: number;
  bytes: number;
}

export interface FolderStat {
  path: string;
  files: number;
  bytes: number;
}

export interface DocumentsResponse {
  documents: DatasetDocument[];
  total: number;
  usage: { documents: number; bytes: number };
  summary: DocumentSummary;
  folders: FolderStat[];
  limits: DatasetLimits;
}

export interface DuplicateGroup {
  reason: "same_content" | "similar";
  count: number;
  bytes: number;
  members: DatasetDocument[];
}

export interface DatasetJob {
  id: string;
  dataset_id?: string | null;
  document_id?: string | null;
  generation?: number | null;
  type: string;
  status: string;
  priority?: number;
  attempts?: number;
  max_attempts?: number;
  next_run_at?: string | null;
  progress_done?: number | null;
  progress_total?: number | null;
  stage?: string | null;
  error_code?: string | null;
  error_message?: string | null;
  created_at?: string | null;
  finished_at?: string | null;
}

export interface SearchResult {
  document_id: string;
  file_name: string;
  folder_path?: string;
  page_start: number;
  page_end: number;
  section?: string | null;
  text: string;
  score: number;
  score_stage: string;
  rrf_score?: number;
  citation?: string;
}

export interface SearchResponse {
  results: SearchResult[];
  warnings: string[];
  notice?: string | null;
  reranked?: boolean;
  candidate_count?: number;
  elapsed_ms?: number;
}

export interface DatasetsHealth {
  datasets_enabled: boolean;
  qdrant: { ok?: boolean; url?: string; error?: string };
  embedding: { provider: string; model: string; builtin: boolean };
  reranker: { configured: boolean };
}

/** Per-dataset model override mode: global Settings or dataset-specific. */
export type ModelMode = "default" | "custom";

/** Providers accepted by the backend for custom dataset embeddings. */
export type EmbeddingProvider = "openai" | "vllm" | "ollama" | "google";

export interface DatasetEmbeddingSettings {
  mode: ModelMode;
  provider: string;
  base_url: string;
  model: string;
  /** Masked as `***` when a key is stored, otherwise empty. */
  api_key: string;
  has_api_key: boolean;
}

export interface DatasetEndpointSettings {
  mode: ModelMode;
  base_url: string;
  model: string;
  /** Masked as `***` when a key is stored, otherwise empty. */
  api_key: string;
  has_api_key: boolean;
}

export interface EffectiveEmbeddingSettings {
  source: ModelMode;
  provider: string;
  base_url: string;
  model: string;
  builtin: boolean;
}

export interface EffectiveRerankSettings {
  source: ModelMode;
  base_url: string;
  model: string;
  configured: boolean;
}

export interface EffectiveOcrSettings {
  source: ModelMode;
  base_url: string;
  model: string;
  configured: boolean;
  api_key_set: boolean;
}

export interface ModelSettingsActiveGeneration {
  generation: number;
  provider: string;
  base_url?: string | null;
  model: string;
  dimension: number;
  status: string;
}

/** `GET /admin/datasets/{id}/model-settings` payload. */
export interface DatasetModelSettings {
  embedding: DatasetEmbeddingSettings;
  rerank: DatasetEndpointSettings;
  ocr: DatasetEndpointSettings;
  effective_embedding: EffectiveEmbeddingSettings;
  effective_rerank: EffectiveRerankSettings;
  effective_ocr: EffectiveOcrSettings;
  embedding_outdated: boolean;
  active_generation: ModelSettingsActiveGeneration | null;
}

/** `PUT /admin/datasets/{id}/model-settings` response. */
export interface DatasetModelSettingsUpdateResponse extends DatasetModelSettings {
  reindex_started: boolean;
  reindex_generation: number | null;
  reindex_error: string | null;
}

export interface DatasetEmbeddingSettingsPut {
  mode: ModelMode;
  provider?: EmbeddingProvider | string;
  base_url?: string;
  model?: string;
  /** `***` keeps the stored key, `""` clears it, anything else replaces it. */
  api_key?: string;
}

export interface DatasetEndpointSettingsPut {
  mode: ModelMode;
  base_url?: string;
  model?: string;
  /** `***` keeps the stored key, `""` clears it, anything else replaces it. */
  api_key?: string;
}

/** `PUT /admin/datasets/{id}/model-settings` body (sections may be partial). */
export interface DatasetModelSettingsPut {
  embedding?: DatasetEmbeddingSettingsPut;
  rerank?: DatasetEndpointSettingsPut;
  ocr?: DatasetEndpointSettingsPut;
}

export interface MigrationStatus {
  finished: boolean;
  started_at?: string | null;
  updated_at?: string | null;
  documents_migrated: number;
  documents_failed: number;
  documents_missing_source: number;
  datasets: number;
  errors: (string | { key: string; code: string })[];
  configuration_missing: boolean;
}

/** Error payload with the stable backend `detail` fields. */
export interface ApiError extends Error {
  status: number;
  code: string;
  limit?: number;
  pending?: number;
  failed?: number;
  field?: string;
  ids?: string[];
}

/** Parses `{detail: {code, ...}}` / `{detail: "text"}` of a failed response. */
export async function readApiError(res: Response): Promise<ApiError> {
  let code = `http_${res.status}`;
  let message: string | undefined;
  let limit: number | undefined;
  let pending: number | undefined;
  let failed: number | undefined;
  let field: string | undefined;
  let ids: string[] | undefined;
  try {
    const body = (await res.json()) as {
      detail?:
        | string
        | {
            code?: string;
            message?: string;
            limit?: number;
            pending?: number;
            failed?: number;
            field?: string;
            ids?: string[];
          };
    };
    if (typeof body.detail === "string") {
      message = body.detail;
      code = body.detail;
    } else if (body.detail && typeof body.detail === "object") {
      code = body.detail.code || code;
      message = body.detail.message;
      limit = body.detail.limit;
      pending = body.detail.pending;
      failed = body.detail.failed;
      field = body.detail.field;
      ids = body.detail.ids;
    }
  } catch {
    /* non-JSON answer */
  }
  return Object.assign(new Error(message || code), { status: res.status, code, limit, pending, failed, field, ids });
}

/** Translates known stable backend error codes, falling back to the server message. */
export function apiErrorMessage(t: (key: string, vars?: Record<string, string | number>) => string, err: unknown): string {
  const e = err as Partial<ApiError> | undefined;
  const code = e?.code || "";
  const known: Record<string, string> = {
    file_too_large: "file_too_large",
    file_empty: "file_empty",
    file_type_not_allowed: "file_type_not_allowed",
    dataset_documents_limit: "dataset_documents_limit",
    dataset_storage_limit: "dataset_storage_limit",
    document_duplicate: "document_duplicate",
    document_busy: "document_busy",
    document_processing: "document_processing",
    invalid_folder_path: "invalid_folder_path",
    invalid_conflict_mode: "invalid_conflict_mode",
    parse_failed: "parse_failed",
    parse_timeout: "parse_timeout",
    unsupported_type: "unsupported_type",
    ocr_not_configured: "ocr_not_configured",
    ocr_failed: "ocr_failed",
    archive_corrupt: "archive_corrupt",
    archive_password_protected: "archive_password_protected",
    archive_limit_exceeded: "archive_limit_exceeded",
    archive_invalid_entry: "archive_invalid_entry",
    archive_nested_too_deep: "archive_nested_too_deep",
    embedding_not_configured: "embedding_not_configured",
    embedding_unavailable: "embedding_unavailable",
    embedding_auth_failed: "embedding_auth_failed",
    embedding_bad_response: "embedding_bad_response",
    qdrant_unavailable: "qdrant_unavailable",
    reindex_in_progress: "reindex_in_progress",
    generation_not_found: "generation_not_found",
    generation_not_building: "generation_not_building",
    generation_has_failures: "generation_has_failures",
    generation_not_ready: "generation_not_ready",
    no_active_generation: "no_active_generation",
    dataset_not_found: "dataset_not_found",
    document_not_found: "document_not_found",
    page_not_found: "page_not_found",
    dataset_invalid: "dataset_invalid",
    dataset_slug_exists: "dataset_slug_exists",
    invalid_model_settings: "invalid_model_settings",
    resource_not_manageable: "forbidden",
    resource_not_allowed: "forbidden",
    permission_denied: "forbidden",
    storage_error: "storage_error",
    datasets_disabled: "datasets_disabled",
  };
  const key = code ? known[code] : undefined;
  if (key) {
    return t(`admin_datasets.errors.${key}`, {
      limit: e?.limit ?? "",
      pending: e?.pending ?? "",
      failed: e?.failed ?? "",
      field: e?.field ?? code,
    });
  }
  const fallback = e?.message || code || "unknown";
  if (code) return t("admin_datasets.errors.unknown", { error: fallback });
  return fallback;
}

/** 1536 -> "1.5 KB" (binary units). */
export function formatBytes(n: number | null | undefined): string {
  if (!n) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  const i = Math.min(units.length - 1, Math.floor(Math.log(n) / Math.log(1024)));
  const v = n / 1024 ** i;
  return `${v >= 10 || i === 0 ? Math.round(v) : v.toFixed(1)} ${units[i]}`;
}

/** Localized date/time, or an em dash when missing. */
export function formatDate(iso?: string | null): string {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

/** Tailwind classes of a document status badge. */
export function docStatusTone(status: string): string {
  if (status === "ready") return "bg-success/12 text-success ring-success/25";
  if (status === "partial") return "bg-warning/12 text-warning ring-warning/30";
  if (status === "failed" || status === "deleting") return "bg-destructive/10 text-destructive ring-destructive/25";
  if (status === "stored_only") return "bg-secondary text-muted-foreground ring-border/70";
  return "bg-primary/10 text-primary ring-primary/20";
}

/** Tailwind classes of an index generation / job status badge. */
export function generationStatusTone(status: string): string {
  if (status === "active" || status === "succeeded") return "bg-success/12 text-success ring-success/25";
  if (status === "building" || status === "running" || status === "queued") return "bg-primary/10 text-primary ring-primary/20";
  if (status === "failed") return "bg-destructive/10 text-destructive ring-destructive/25";
  return "bg-secondary text-muted-foreground ring-border/70";
}
