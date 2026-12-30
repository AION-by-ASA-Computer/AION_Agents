"""Stable error codes and exception types of the datasets subsystem (plan §15).

APIs translate these to ``HTTPException(status, detail={"code": ...})``; the
admin-ui / chat-ui map the codes to translated messages, so the strings are
part of the contract (F0.4) and must stay stable.
"""

from __future__ import annotations

from typing import Any, Dict


class DatasetError(ValueError):
    """Refused dataset operation with a stable code and HTTP status."""

    def __init__(self, code: str, status: int = 400, **details: Any):
        super().__init__(code)
        self.code = code
        self.status = status
        self.details = dict(details)

    def detail(self) -> Dict[str, Any]:
        return {"code": self.code, **self.details}


# --- admin RBAC / feature flag -------------------------------------------------------
ERR_DATASET_NOT_FOUND = "dataset_not_found"
ERR_DOCUMENT_NOT_FOUND = "document_not_found"
ERR_PAGE_NOT_FOUND = "page_not_found"
ERR_DATASET_SLUG_EXISTS = "dataset_slug_exists"
ERR_DATASET_INVALID = "dataset_invalid"
ERR_DATASET_PROJECT_FORBIDDEN = "dataset_project_forbidden"
ERR_DATASET_SETTINGS_INVALID = "dataset_settings_invalid"
ERR_INVALID_MODEL_SETTINGS = "invalid_model_settings"
ERR_MODEL_PROBE_FAILED = "model_probe_failed"
ERR_DATASETS_DISABLED = "datasets_disabled"

# --- uploads / storage ---------------------------------------------------------------
ERR_FILE_TOO_LARGE = "file_too_large"
ERR_FILE_EMPTY = "file_empty"
ERR_FILE_TYPE_NOT_ALLOWED = "file_type_not_allowed"
ERR_DATASET_DOCUMENTS_LIMIT = "dataset_documents_limit"
ERR_DATASET_STORAGE_LIMIT = "dataset_storage_limit"
ERR_DOCUMENT_DUPLICATE = "document_duplicate"
ERR_DOCUMENT_PROCESSING = "document_processing"
ERR_INVALID_FOLDER_PATH = "invalid_folder_path"
ERR_INVALID_CONFLICT_MODE = "invalid_conflict_mode"
ERR_DOCUMENT_BUSY = "document_busy"

# --- parsing / archives --------------------------------------------------------------
ERR_PARSE_FAILED = "parse_failed"
ERR_PARSE_TIMEOUT = "parse_timeout"
ERR_PARSE_UNSUPPORTED = "unsupported_type"
ERR_OCR_NOT_CONFIGURED = "ocr_not_configured"
ERR_OCR_FAILED = "ocr_failed"
ERR_ARCHIVE_CORRUPT = "archive_corrupt"
ERR_ARCHIVE_PASSWORD = "archive_password_protected"
ERR_ARCHIVE_LIMIT = "archive_limit_exceeded"
ERR_ARCHIVE_PATH = "archive_invalid_entry"
ERR_ARCHIVE_NESTED = "archive_nested_too_deep"

# --- embeddings / vector store / rerank ----------------------------------------------
ERR_EMBEDDING_NOT_CONFIGURED = "embedding_not_configured"
ERR_EMBEDDING_UNAVAILABLE = "embedding_unavailable"
ERR_EMBEDDING_AUTH = "embedding_auth_failed"
ERR_EMBEDDING_BAD_RESPONSE = "embedding_bad_response"
ERR_QDRANT_UNAVAILABLE = "qdrant_unavailable"

# --- generations ---------------------------------------------------------------------
ERR_REINDEX_IN_PROGRESS = "reindex_in_progress"
ERR_GENERATION_NOT_FOUND = "generation_not_found"
ERR_GENERATION_NOT_BUILDING = "generation_not_building"
ERR_GENERATION_HAS_FAILURES = "generation_has_failures"
ERR_NO_ACTIVE_GENERATION = "no_active_generation"

# --- retrieval / tools ---------------------------------------------------------------
ERR_SEARCH_INVALID = "search_invalid"
ERR_DOCUMENT_OUT_OF_SCOPE = "document_not_found"
