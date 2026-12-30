"""Request / response schemas and tool signatures of datasets (F0.4 contract).

The Pydantic models validate HTTP bodies; serializers of ORM rows live in
``src/datasets/service.py`` (``dataset_out``, ``document_out``, ...) so the
admin API, project API, agent tools and migration all emit the same shape.
"""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field


# --- datasets ------------------------------------------------------------------------


class DatasetCreate(BaseModel):
    """``POST /admin/datasets`` body."""

    name: str = Field(..., min_length=1, max_length=256)
    description: Optional[str] = Field(default=None, max_length=4000)
    language: str = Field(default="it", min_length=2, max_length=8)
    chunk_size: Optional[int] = Field(default=None, ge=16, le=4000)
    chunk_overlap: Optional[int] = Field(default=None, ge=0, le=2000)
    users_can_download: bool = True
    show_original_documents: bool = True
    # Keep the library list explicit: project datasets are created on upload.
    kind: Literal["library"] = "library"


class DatasetPatch(BaseModel):
    """``PATCH /admin/datasets/{id}`` body (all fields optional)."""

    name: Optional[str] = Field(default=None, min_length=1, max_length=256)
    description: Optional[str] = Field(default=None, max_length=4000)
    language: Optional[str] = Field(default=None, min_length=2, max_length=8)
    chunk_size: Optional[int] = Field(default=None, ge=16, le=4000)
    chunk_overlap: Optional[int] = Field(default=None, ge=0, le=2000)
    users_can_download: Optional[bool] = None
    show_original_documents: Optional[bool] = None


class DocumentPatch(BaseModel):
    """``PATCH /admin/datasets/{id}/documents/{doc}``: move / rename."""

    folder_path: Optional[str] = Field(default=None, max_length=1024)
    original_name: Optional[str] = Field(default=None, min_length=1, max_length=512)


class DocumentBulkAction(BaseModel):
    """``POST .../documents/bulk``: apply one action to several documents."""

    action: Literal["retry", "delete", "move"]
    document_ids: List[str] = Field(default_factory=list, max_length=500)
    folder_path: Optional[str] = Field(default=None, max_length=1024)


class ReindexRequest(BaseModel):
    """``POST /admin/datasets/{id}/reindex``."""

    activate_when_done: bool = True


class ActivateRequest(BaseModel):
    """``POST /admin/datasets/{id}/reindex/{gen}/activate``."""

    force: bool = False


class SearchRequest(BaseModel):
    """Admin "try search" and native tool request contract."""

    question: str = Field(..., min_length=1, max_length=4000)
    queries: List[str] = Field(default_factory=list, max_length=7)
    top_k: Optional[int] = Field(default=None, ge=1, le=50)
    folder: Optional[str] = Field(default=None, max_length=1024)
    document_ids: Optional[List[str]] = None
    dataset_ids: Optional[List[str]] = None


class ModelOverrideIn(BaseModel):
    """One per-dataset override section (embedding / rerank / OCR).

    ``mode=default`` uses the global Settings; ``mode=custom`` requires an
    endpoint URL and model (the API key is optional and ``***`` keeps the
    stored secret unchanged when the UI re-sends a masked value).
    """

    mode: Literal["default", "custom"] = "default"
    provider: Optional[str] = Field(default=None, max_length=32)
    base_url: Optional[str] = Field(default=None, max_length=512)
    model: Optional[str] = Field(default=None, max_length=256)
    api_key: Optional[str] = Field(default=None, max_length=1024)


class ModelSettingsProbeRequest(BaseModel):
    """Body of ``POST .../model-settings/probe`` (discover models from /models).

    ``api_key`` omitted or ``***`` reuses the stored encrypted key of the
    section; an empty string explicitly probes without a key. Keys typed in
    the form are sent only for this request and never persisted.
    """

    section: Literal["embedding", "rerank", "ocr"]
    base_url: str = Field(..., min_length=1, max_length=512)
    provider: Optional[str] = Field(default=None, max_length=32)
    api_key: Optional[str] = Field(default=None, max_length=1024)


class DatasetModelSettingsPut(BaseModel):
    """Body of ``PUT /admin/datasets/{id}/model-settings`` (partial sections allowed)."""

    embedding: Optional[ModelOverrideIn] = None
    rerank: Optional[ModelOverrideIn] = None
    ocr: Optional[ModelOverrideIn] = None


class DatasetSettingsPatch(BaseModel):
    """``PUT /admin/dataset-settings`` body."""

    score_threshold: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    candidates_per_query: Optional[int] = Field(default=None, ge=1, le=200)
    results_top_k: Optional[int] = Field(default=None, ge=1, le=100)
    max_file_mb: Optional[int] = Field(default=None, ge=1)
    max_documents_per_dataset: Optional[int] = Field(default=None, ge=1)
    max_dataset_mb: Optional[int] = Field(default=None, ge=1)
    max_pages_per_document: Optional[int] = Field(default=None, ge=1)
    max_archive_files: Optional[int] = Field(default=None, ge=1)
    max_archive_unpacked_mb: Optional[int] = Field(default=None, ge=1)
    parse_concurrency: Optional[int] = Field(default=None, ge=1, le=16)


class AgentDatasetsPut(BaseModel):
    """``PUT /admin/profiles/{slug}/datasets``: ordered dataset ids."""

    dataset_ids: List[str] = Field(default_factory=list, max_length=200)


# --- agent tool payloads (documented contract for chat-ui cards) --------------------


TOOL_SIGNATURES: Dict[str, Dict[str, Any]] = {
    "dataset_search": {
        "params": [
            "question",
            "queries[]",
            "datasets[]?",
            "folder?",
            "document_ids[]?",
            "top_k?",
        ],
        "returns": [
            "passages[] (document_id, file_name, folder_path, page_start, page_end, score, text)",
            "warning?",
            "notice?",
        ],
    },
    "dataset_read_pages": {
        "params": ["document_id", "pages: [[from, to]]"],
        "returns": ["pages[] (page_no, section, text, truncated?)", "next_hint?"],
        "limits": {"max_pages": 20, "max_chars": 60000},
    },
    "dataset_list_documents": {
        "params": ["dataset?", "folder?", "name_contains?", "offset?", "limit?"],
        "returns": [
            "documents[] (id, dataset_id, name, folder_path, status, page_count, error_code)",
            "total",
        ],
    },
    "dataset_grep": {
        "params": ["pattern", "document_ids[]?"],
        "returns": [
            "matches[] (document_id, file_name, page_no, line, snippet)",
            "truncated?",
        ],
    },
    "dataset_fetch_file": {
        "params": ["document_id"],
        "returns": ["relative_path (in session workspace)", "file_name", "size_bytes"],
    },
    "dataset_view_page": {
        "params": ["document_id", "page"],
        "returns": ["image_path", "width", "height"],
        "phase": 6,
    },
}


# Qdrant point payload contract (plan §12).
POINT_PAYLOAD_KEYS = (
    "tenant_id",
    "dataset_id",
    "generation",
    "document_id",
    "version",
    "chunk_index",
    "page_start",
    "page_end",
    "file_name",
    "folder_path",
    "section",
    "text",
)
