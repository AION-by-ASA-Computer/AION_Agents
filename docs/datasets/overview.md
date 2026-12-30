---
title: Datasets (knowledge base)
sidebar_position: 1
description: "Datasets replace agent and project documents: upload files, hybrid search with citations, embedding models, reindexing and the hidden project dataset."
---

# Datasets (knowledge base)

Datasets are the document knowledge base of AION (plan `PLAN_datasets.md`).
They replace the old agent and project **documents** (removed in this release,
migrated automatically on the first start).

- An administrator creates a dataset in **Admin → Dataset**, uploads files
  (also folders and ZIP archives) and links it to one or more global agents.
- Every project has a hidden dataset with the same logic, managed from the
  project **File** panel in chat-ui (the word "dataset" never appears there).
- Files are parsed page by page (PDF native/OCR, Office converted to PDF,
  spreadsheets with repeated headers, text, HTML, email, P7M, images, audio
  when STT is configured), chunked inside each page and indexed in **Qdrant**
  with a dense vector + BM25 sparse vector.
- The agent uses native tools (`dataset_search`, `dataset_read_pages`,
  `dataset_list_documents`, `dataset_grep`, `dataset_fetch_file`) and cites
  documents as `[full document path, p. N]` (`folder/file`, copied from the
  tool result's `citation`/`path` field).
- Searching datasets is a **mandatory step** for document, test, report and
  project-file questions: `core_protocol`, `memory_protocol`,
  `filesystem_tools_protocol`, the dataset prompt block and a per-turn reminder
  require `dataset_search` (plus `dataset_grep` / `dataset_list_documents`)
  before answering. Mnemos notes and the session workspace are not substitutes;
  an empty workspace or a memory note saying data is missing does not prove
  absence.

## Models and settings

Models are configured once in **Admin → Settings → Modelli di ricerca**
(plan §6.1):

| Model | Keys | Fallback when missing |
|---|---|---|
| Embedding | `AION_EMBEDDINGS_PROVIDER`, `AION_EMBEDDING_URL`, `AION_EMBEDDING_MODEL`, `AION_EMBEDDINGS_API_KEY` | built-in `paraphrase-multilingual-MiniLM-L12-v2` (384 dims, fastembed) |
| OCR | `AION_OCR_BASE_URL`, `AION_OCR_MODEL`, `AION_OCR_API_KEY` | local Tesseract |
| Reranker | `AION_RERANK_BASE_URL`, `AION_RERANK_MODEL`, `AION_RERANK_API_KEY` | RRF order, no threshold, warning in tool output |

The embedding model is captured **per index generation**. Changing the
embedding model or the dataset chunking/language requires a reindex; it runs
**blue/green**: a new generation is built while the active one keeps serving
search, then the active generation is swapped. If the external embedding
endpoint is configured but unreachable, jobs wait/retry and the admin sees the
error; AION never silently switches to the built-in model.

Dataset limits and retrieval parameters live in **Admin → Dataset → Impostazioni**
(`GET/PUT /admin/dataset-settings`): score threshold (0.30), candidates per
query (20), top results (8), max file size (200 MB), documents per dataset
(5000), dataset storage (10 GB), pages per document (3000), archive files
(2000), unpacked archive size (2 GB), parse concurrency (2).

## Per-dataset model overrides (Default / Custom)

Each dataset (including the hidden dataset of a project) can override the
global models only for itself from **Admin → Dataset → Impostazioni → Modelli
ed endpoint** (`GET/PUT /admin/datasets/{id}/model-settings`) or from the
project File panel (`GET/PUT /v1/projects/{slug}/files/model-settings`):

| Section | Default | Custom |
|---|---|---|
| Embedding | `AION_EMBEDDING*` / builtin MiniLM | provider (`openai`/`vllm`/`ollama`/`google`), base URL, model, API key |
| Reranking | `AION_RERANK_*` (or RRF) | base URL, model, API key |
| OCR | `AION_OCR_*` (or Tesseract) | base URL, model, optional API key |

- API keys are stored encrypted (`dataset_model_settings`) and returned masked
  as `***`; sending `***` keeps the stored key, an empty value clears it.
  The API key is optional for self-hosted endpoints.
- Embedding, reranking and OCR custom cards use the same model-discovery flow
  as the global Settings page: enter URL + optional API key, press **Test
  connection & discover models** (`GET <base>/models`, e.g.
  `http://vllm.example.local:8000/reranker/v1/models`) and pick the model from the
  list (manual id only when the endpoint lists none). The same flow is in the
  first-setup wizard for the optional reranker.
- Changing the embedding model/endpoint starts a blue/green reindex
  automatically (the new generation stores the custom provider/model/URL/key
  and dimension; the active one keeps answering until the swap).
- Reranking overrides apply immediately at query time (datasets with a custom
  reranker use their own endpoint; the others use the global one).
- OCR overrides apply to new parses, retries and new email/archive children
  (the parse child receives the custom config through an environment variable,
  never argv); existing pages keep their extracted text until retried.
- The default `AION_*` Settings are never modified by a dataset override.

## Storage, Qdrant and backup

Originals and extracted pages live in `data/datasets/<dataset_id>/` (by ID,
never by user name) and are covered by the normal `data/` backup. Qdrant is a
sidecar (`qdrant` service, no public ports, `AION_QDRANT_API_KEY`) and is
**rebuildable**: if the collection is missing or its point count does not
match, startup reconciliation queues a reindex from the pages on disk (no new
OCR for PDF/images). Qdrant being down never blocks backend startup; parsing
and reading pages still work and `/health` reports `datasets.qdrant.ok=false`.

Environment variables: `AION_QDRANT_URL` (default `http://qdrant:6333`),
`AION_QDRANT_API_KEY`, `AION_DATASETS_ENABLED` (default `1`),
`AION_DATASET_PARSE_CONCURRENCY`, `AION_DATASET_PARSE_TIMEOUT_SEC`,
`AION_DATASET_ARCHIVE_TIMEOUT_SEC`, `AION_RERANK_*`.
For local development without the full Docker stack run
`docker compose -f docker-compose.vector.yml up -d`.

## Migration from agent/project documents

At startup the backend runs an idempotent, resumable migration
(`src/datasets/migration.py`):

- each agent with documents gets a dataset **Documenti di \<agente\>** linked
  to that agent; each project with documents gets its hidden dataset;
- originals are copied with SHA-256 verification;
- PDFs and images reuse the pages already extracted (no new OCR); other
  formats are parsed again for real pages;
- indexing goes through the normal queue with the current embedding settings.

The old tables and files stay on disk for one release for rollback and are no
longer read. The admin Dataset page shows a banner with migrated/failed/missing
counts and a retry button (`GET /admin/dataset-migration`,
`POST /admin/dataset-migration/retry`).

## Removed legacy surface (breaking)

The old document endpoints, UI panels and background extractor were removed
with no alias: `/admin/profiles/{slug}/documents*`, `/v1/agents/{slug}/documents*`
(old shape) and `/v1/projects/{slug}/documents*`. Use the Dataset admin API,
`/v1/projects/{slug}/files*` and `/v1/agents/{slug}/datasets*`
(see [API contract](api-contract.md)).
