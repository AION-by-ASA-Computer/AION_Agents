---
title: Datasets API and tool contract (F0.4)
sidebar_position: 3
description: Stable API routes, schemas, native tool signatures, Qdrant payload and error codes for datasets.
---

# Datasets API and tool contract (F0.4)

The Python contract lives in `src/datasets/schemas.py` (Pydantic request
bodies, tool signatures, payload keys) and `src/datasets/errors.py` (stable
error codes). Responses always use `detail: {"code": "...", ...details}` on
errors.

## Admin API (`/admin/datasets`, admin area `datasets`)

| Method & path | Purpose |
|---|---|
| `GET, POST /admin/datasets` | list (filter `q=`) / create (`name`, `description`, `language`, `chunk_size`, `chunk_overlap`, `users_can_download`, `show_original_documents`) |
| `GET, PATCH, DELETE /admin/datasets/{id}` | detail (counts, generations, limits, `show_original_documents`) / update / soft-delete + purge job |
| `GET, POST /admin/datasets/{id}/documents` | paginated list (`folder`, `status`, `q`, `offset`, `limit`) / upload one file (multipart `file`, `folder_path`, `on_conflict=rename` or `replace`) |
| `GET, PATCH, DELETE /admin/datasets/{id}/documents/{doc}` | detail / move or rename / delete |
| `GET .../documents/{doc}/download` | original as attachment with `nosniff` |
| `GET .../documents/{doc}/pages` and `/pages/{n}` | page metadata / extracted text |
| `POST .../documents/{doc}/retry`, `POST .../documents/bulk` | retry one / bulk `{action, document_ids[], folder_path?}` (`action`: `retry` / `delete` / `move`) |
| `POST /admin/datasets/{id}/reindex` | start blue/green generation n+1 (409 `reindex_in_progress`) |
| `GET /admin/datasets/{id}/generations` | generation list |
| `POST .../reindex/{gen}/cancel`, `.../activate` (`{force?: bool}`) | cancel a building generation / activate (409 `generation_has_failures` without `force`) |
| `GET /admin/datasets/{id}/jobs` | queue state |
| `POST /admin/datasets/{id}/search` | try search (`question`, `queries[]`, `top_k`, `folder`, `document_ids[]`) with scores per stage |
| `GET, PUT /admin/profiles/{slug}/datasets` | dataset links of an agent (`dataset_ids[]`), needs managing agent + datasets |
| `GET, PUT /admin/dataset-settings` | tenant limits/retrieval parameters (settings area) |
| `GET /admin/dataset-migration`, `POST .../retry` | migration banner data / rerun migration |
| `GET, PUT /admin/datasets/{id}/model-settings` | per-dataset Default/Custom overrides for embedding, rerank and OCR (`mode`, `provider?`, `base_url`, `model`, `api_key`; keys masked `***`); PUT starts a reindex when the embedding changes |
| `POST /admin/datasets/{id}/model-settings/probe` | probe `GET <base>/models` for one override card (`section`, `base_url`, `provider?`, `api_key?`; `***` reuses the stored key); writes never persist the key |
| `POST /admin/settings/rerank-probe` | probe the global reranker `GET /models` (`base_url`, optional `api_key`; accepts URLs with `/rerank` or `/models`) |
| `GET /admin/datasets/health` | Qdrant/embedding/reranker status |
| `POST /admin/datasets/reindex-all` | start reindex for every library dataset |

Reranker test: `POST /admin/settings/rerank-test` (`{query?, documents?}`) ->
`{ok, latency_ms, endpoint, model, results:[{index, score, text}]}`.

## User API (`/v1`)

- Project files (hidden project dataset): `GET/POST /v1/projects/{slug}/files`,
  `GET/PATCH/DELETE /v1/projects/{slug}/files/{doc}`,
  `POST .../retry`, `GET .../download`, `GET .../preview.pdf` (inline PDF
  preview for the chat viewer: original PDF or normalized Office PDF),
  `GET .../pages[/{n}]`,
  `GET/PUT .../files/model-settings` (per-project Default/Custom overrides for
  embedding, rerank and OCR; PUT requires owner/admin/maintainer),
  `POST .../files/model-settings/probe` (same GET /models probe, stored key
  reused when masked).
  Every member reads/downloads; owner, project admin, **maintainer** and
  super-admin write (`can_manage_files` in the project JSON).
- Agent files (read-only): `GET /v1/agents/{slug}/datasets`,
  `GET /v1/agents/{slug}/datasets/{dataset_id}/documents`,
  `GET /v1/agents/{slug}/datasets/{dataset_id}/documents/{doc}/download`,
  plus flat `GET /v1/agents/{slug}/documents?q=`,
  `GET /v1/agents/{slug}/documents/{doc}` (metadata),
  `GET .../documents/{doc}/pages[/{n}]` (extracted page text),
  `GET .../documents/{doc}/preview.pdf` (inline PDF preview; 403
  `original_documents_disabled` when the dataset's `show_original_documents`
  is false) and
  `GET /v1/agents/{slug}/documents/{doc}/download`.
  Requires `resolve_profile_for` access; downloads blocked with 403
  `document_download_disabled` when `datasets.users_can_download` is false.

## Native tools (`src/runtime/dataset_tools.py`)

- `dataset_search(question, queries[]?, datasets[]?, folder?, document_ids[]?, top_k?)`
  -> `passages[]` with `document_id`, `file_name`, `folder_path`,
  `page_start/page_end`, `section`, `text` wrapped in
  `<untrusted_document_content>`, `score`, `score_stage`, `rrf_score`,
  `citation` (`[folder/file, p. N]`, or `[file, p. N]` when the document is at
  the dataset root), `warnings[]`, `notice`. The system prompt asks the model
  to cite sources with that exact full document path (`[full document path, p. N]`),
  not an abbreviated title; chat-ui turns markers and common variants
  (`*file.pdf*, cap. 2 (p. 4)`) into clickable links that open the right-dock
  document viewer at that page with the relevant passage highlighted.
- `dataset_read_pages(document_id, pages: [[from, to], ...])` -> `pages[]`
  (max 20 pages, ~60,000 chars, `next_hint` to continue), citation metadata.
- `dataset_list_documents(dataset?, folder?, name_contains?, offset?, limit?)`
  -> documents include `path` (`folder/name`).
- `dataset_grep(pattern, document_ids[]?)` -> matches with `page_no`, `line`,
  `snippet`, `path`, `citation`; max 100 matches.
- `dataset_fetch_file(document_id)` -> copies the original to
  `workspace/dataset_files/` and returns `relative_path`.

Scope is resolved server-side on every call: datasets linked to the session's
agent + the hidden dataset of `conversations.project_id` (never a tool
argument). Ids outside that set answer `document_not_found` / `dataset_not_found`.

## Qdrant payload and error codes

Point payload keys: `tenant_id`, `dataset_id`, `generation`, `document_id`,
`version`, `chunk_index`, `page_start`, `page_end`, `file_name`, `folder_path`,
`section`, `text`. IDs are deterministic `uuid5(document_id, generation, chunk_index)`.
`vector_store.search` fails closed (`ValueError`) without `dataset_id` and
`generation`.

Stable error codes include: `dataset_not_found`, `document_not_found`,
`page_not_found`, `dataset_slug_exists`, `file_too_large`, `file_empty`,
`file_type_not_allowed`, `dataset_documents_limit`, `dataset_storage_limit`,
`document_duplicate`, `document_processing`, `invalid_folder_path`,
`document_name_conflict`, `archive_corrupt`, `archive_password_protected`,
`archive_limit_exceeded`, `parse_failed`, `parse_timeout`, `ocr_failed`,
`ocr_not_configured`, `embedding_not_configured`, `embedding_unavailable`,
`embedding_auth_failed`, `qdrant_unavailable`, `reindex_in_progress`,
`generation_not_found`, `generation_not_building`,
`generation_has_failures`, `generation_not_ready`, `no_active_generation`,
`rerank_not_configured`, `rerank_unavailable`, `document_download_disabled`.
