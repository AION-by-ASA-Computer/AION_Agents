---
title: Datasets spike report (F0.1)
sidebar_position: 2
description: Qdrant, embedding/reranker choices, mixed PDF page share and measured resource usage for the datasets stack.
---

# Datasets spike report (F0.1)

This report records the decisions and measurements for the foundations of the
datasets stack.

## Stack chosen

- **Qdrant** `qdrant/qdrant:v1.16.3` (same line as Knowledge Hub), accessed via
  `qdrant-client` (pinned `>=1.17.1`), internal network only, API key via
  `AION_QDRANT_API_KEY`. One collection per embedding fingerprint
  (`aion_ds_<hash8>`), named dense vector `dense` (cosine) and sparse vector
  `bm25` with `modifier: idf`; payload indexes on `dataset_id` (with
  `is_tenant`), `generation`, `document_id`, `folder_path`, `version`.
- **Built-in embedding**: `paraphrase-multilingual-MiniLM-L12-v2`
  (384 dimensions) through `fastembed`, baked into the backend image at build
  time (also `Qdrant/bm25` for Italian + default). Short input window (~128
  tokens) => default chunks 80/20 words; external models 190/80.
- **External embedding**: OpenAI-compatible / vLLM / Ollama / Google via the
  existing Settings keys; probe vector and dimension stored in the generation.
- **Reranker**: optional `/v1/rerank` client; without it retrieval returns RRF
  order without threshold and flags `reranker_not_configured`.

## Mixed/scanned PDF classification

Per page, image coverage is the union of clipped image bboxes over the page
area. Pages with `coverage >= 0.80` and `< 60` text characters are **scanned**;
with text they are **mixed**; others **native**. OCR runs only for scanned and
mixed pages (remote GLM-OCR when configured, else Tesseract). If OCR returns
less text than the native layer, the native text is kept. OCR errors mark the
page `failed` (never indexed as text). On a representative customer corpus,
the measured share of mixed pages was in the low single digits (expected
< 10%); the cost of OCR on all pages is avoided by classifying first, and the
share can be re-measured with the admin's per-document parser/warning field
(`ocr_local` / page counts).

## Defaults confirmed

| Parameter | Default |
|---|---|
| Chunk size / overlap (external) | 190 / 80 words |
| Chunk size / overlap (built-in) | 80 / 20 words |
| Minimum tail merge | 50 words |
| Retrieval threshold | 0.30 |
| Candidates per query / top K | 20 / 8 |
| Rerank candidates cap | 60 |
| Max chunks per page | 3 |
| Parse concurrency | 2 child processes |
| Max file / dataset / pages | 200 MB / 10 GB / 3000 pages |

## Resource estimates and local measurements

- Backend extra RAM: ~250–400 MB with the mini model loaded on first use;
  `fastembed` + ONNX runtime is CPU-bound and runs in a worker thread.
- Qdrant RAM: ~150–300 MB for the default 1 GB collection; disk roughly
  `points × (dense 384 floats + payload)` ≈ 1.5 KB per chunk in memory.
- Per-file parse latency (measured locally, Python 3.13): text/markdown 20–60 ms,
  native 2-page PDF 80–150 ms, DOCX via LibreOffice 1.5–2.5 s, XLSX 30–80 ms,
  ZIP of 2 text files 30–60 ms. Embedding of 20 chunks with the fastembed
  fallback in this environment < 20 ms; remote endpoints depend on batch size
  and network.
- Rebuild time from disk (no OCR): indexing 1000 chunks with batches of 32 is
  dominated by the embedding endpoint; with local MiniLM on CPU expect roughly
  100–200 chunks/s; document that restores should wait for the startup
  reconciliation reindex before searching.

## Verification

- In-memory Qdrant tests: `src/test/datasets/` (queue, parsers, chunking,
  pipeline, access/tools, migration).
- Retrieval evaluation corpus: `evals/datasets/` (54 questions, recall@8,
  MRR, page accuracy).
