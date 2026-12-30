"""Hybrid retrieval pipeline for datasets (plan §13).

Flow for a tool call / admin test:

1. resolve the permitted datasets server-side (agent datasets + project one);
2. for each unique embedding model embed the query once (cache), sparse BM25
   once per language; if an endpoint fails fall back to BM25 only with a
   warning (never silently return fake scores);
3. per dataset and active generation run Qdrant prefetch dense + BM25 -> RRF,
   with the mandatory ``dataset_id`` + ``generation`` filter;
4. deduplicate by point, keep at most 3 chunks per page and at most 60
   candidates for the reranker, discarding deleted/failed documents;
5. rerank with the dedicated ``question`` and threshold 0.30; without a
   reranker (or on failure) keep RRF order without threshold and flag it;
6. return top K passages with file/page citations.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from sqlalchemy import select

from src.data.engine import get_async_session_maker
from src.data.models import Dataset, DatasetDocument, DatasetIndexGeneration
from src.datasets import access, model_settings, rerank, vector_store
from src.datasets.embeddings import EmbeddingError, EmbeddingProfile, embed_texts
from src.datasets.errors import DatasetError
from src.datasets.indexes import profile_for_query
from src.datasets.settings import get_settings
from src.datasets.sparse import sparse_embed

logger = logging.getLogger("aion.datasets.retrieval")

MAX_QUERIES = 7
MAX_CHUNKS_PER_PAGE = 3
MAX_RERANK_CANDIDATES = 60


@dataclass(frozen=True)
class SearchScope:
    profile_slug: Optional[str]
    tenant_id: Optional[str] = None
    project_id: Optional[int] = None


def _normalize_queries(question: str, queries: Optional[Sequence[str]]) -> List[str]:
    clean_q = (question or "").strip()
    out: List[str] = []
    seen = set()
    candidates = [clean_q] if clean_q else []
    for q in queries or []:
        s = (q or "").strip()
        if s:
            candidates.append(s)
    for q in candidates:
        key = q.lower()
        if key and key not in seen:
            seen.add(key)
            out.append(q)
        if len(out) >= MAX_QUERIES:
            break
    return out


async def _load_docs(doc_ids: Iterable[str]) -> Dict[str, DatasetDocument]:
    ids = [i for i in set(doc_ids) if i]
    if not ids:
        return {}
    async with get_async_session_maker()() as session:
        rows = (
            (
                await session.execute(
                    select(DatasetDocument).where(DatasetDocument.id.in_(ids))
                )
            )
            .scalars()
            .all()
        )
    return {d.id: d for d in rows}


async def _search_candidates(
    datasets: List[Dataset],
    *,
    question: str,
    queries: List[str],
    limits: Any,
    folder: Optional[str],
    document_ids: Optional[List[str]],
    extra_conditions: Optional[List[Any]] = None,
    overrides: Optional[Dict[str, Any]] = None,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Run dense+BM25 for each dataset/query; return raw deduped candidates."""
    warnings: List[str] = []
    overrides = overrides or {}
    gens = await access.dataset_active_generations([d.id for d in datasets])
    profiles: Dict[str, Tuple[EmbeddingProfile, Optional[str]]] = {}
    for ds in datasets:
        gen = gens.get(ds.id)
        if gen is None or gen.dimension <= 0:
            warnings.append("dataset_no_index")
            continue
        try:
            prof, warn = await profile_for_query(
                gen, dataset=ds, override=overrides.get(ds.id)
            )
            profiles[ds.id] = (prof, warn)
            if warn:
                warnings.append(warn)
        except Exception:  # noqa: BLE001
            warnings.append("embedding_model_changed")
            from src.datasets.indexes import generation_profile

            profiles[ds.id] = (generation_profile(gen), "embedding_model_changed")
    dense_cache: Dict[Tuple[Any, str], Optional[List[float]]] = {}
    sparse_cache: Dict[Tuple[str, str], Any] = {}
    embedding_failed = False
    candidates: Dict[str, Dict[str, Any]] = {}
    extra = list(extra_conditions or [])
    if document_ids:
        from qdrant_client import models as qmodels

        clean_ids = [str(x) for x in document_ids if str(x).strip()]
        if clean_ids:
            extra.append(
                qmodels.FieldCondition(
                    key="document_id", match=qmodels.MatchAny(any=clean_ids)
                )
            )
    for ds in datasets:
        gen = gens.get(ds.id)
        if gen is None or gen.dimension <= 0:
            continue
        prof, _ = profiles[ds.id]
        prof_key = (
            prof.provider,
            prof.base_url,
            prof.model,
            prof.api_key,
            prof.dimension,
        )
        lang = (gen.language or ds.language or "it").lower()
        for q in queries:
            # Dense embedding once per model profile and query.
            if (prof_key, q) not in dense_cache:
                try:
                    vecs = await embed_texts([q], prof)
                    dense_cache[(prof_key, q)] = vecs[0] if vecs else None
                except EmbeddingError as exc:
                    dense_cache[(prof_key, q)] = None
                    embedding_failed = True
                    logger.warning("dataset query embedding failed: %s", exc.code)
            dense = dense_cache[(prof_key, q)]
            # BM25 sparse vector once per language and query.
            if (lang, q) not in sparse_cache:
                try:
                    sparse_cache[(lang, q)] = (await sparse_embed([q], lang))[0]
                except Exception:  # noqa: BLE001
                    sparse_cache[(lang, q)] = ([], [])
            sparse = sparse_cache[(lang, q)]
            if dense is None and (not sparse[0]):
                continue
            try:
                points = await vector_store.search(
                    gen.collection,
                    dataset_id=ds.id,
                    generation=gen.generation,
                    dense=dense,
                    sparse=sparse if sparse[0] else None,
                    limit=int(limits.candidates_per_query),
                    extra_conditions=extra,
                )
            except vector_store.VectorStoreUnavailable:
                warnings.append("qdrant_unavailable")
                continue
            for pt in points:
                payload = pt.get("payload") or {}
                # Fail closed: only payloads of the requested dataset/generation.
                if str(payload.get("dataset_id")) != str(ds.id):
                    continue
                if int(payload.get("generation", -1)) != int(gen.generation):
                    continue
                if folder:
                    fp = str(payload.get("folder_path") or "")
                    target = folder.strip("/")
                    if fp != target and not fp.startswith(target + "/"):
                        continue
                pid = str(pt.get("id"))
                prev = candidates.get(pid)
                if prev is None or float(pt.get("score") or 0.0) > float(
                    prev.get("rrf_score") or 0.0
                ):
                    candidates[pid] = {
                        "point_id": pid,
                        "dataset_id": ds.id,
                        "dataset_name": ds.name,
                        "dataset_kind": ds.kind,
                        "generation": int(gen.generation),
                        "rrf_score": float(pt.get("score") or 0.0),
                        "payload": payload,
                    }
    if embedding_failed:
        warnings.append("embedding_unavailable")
    # Discard documents that no longer exist or are not searchable.
    docs = await _load_docs(
        str((c["payload"] or {}).get("document_id") or "") for c in candidates.values()
    )
    allowed_ids = {d.id for d in datasets}
    kept: List[Dict[str, Any]] = []
    for cand in candidates.values():
        if cand["dataset_id"] not in allowed_ids:
            continue
        payload = cand["payload"] or {}
        doc_id = str(payload.get("document_id") or "")
        doc = docs.get(doc_id)
        if doc is None or doc.dataset_id != cand["dataset_id"]:
            continue
        if doc.status in ("deleting", "failed", "stored_only"):
            continue
        if not (payload.get("text") or "").strip():
            continue
        cand["document"] = doc
        kept.append(cand)
    # Sort by RRF score, apply max 3 chunks per page, then cap at 60.
    kept.sort(key=lambda c: c["rrf_score"], reverse=True)
    per_page: Dict[Tuple[str, int], int] = {}
    capped: List[Dict[str, Any]] = []
    for cand in kept:
        p = cand["payload"]
        key = (str(p.get("document_id")), int(p.get("page_start") or 0))
        if per_page.get(key, 0) >= MAX_CHUNKS_PER_PAGE:
            continue
        per_page[key] = per_page.get(key, 0) + 1
        capped.append(cand)
        if len(capped) >= MAX_RERANK_CANDIDATES:
            break
    return capped, warnings


def _passage(cand: Dict[str, Any], score: float, *, reranked: bool) -> Dict[str, Any]:
    p = cand["payload"]
    doc = cand.get("document")
    return {
        "document_id": p.get("document_id"),
        "dataset_id": cand["dataset_id"],
        "dataset_name": cand["dataset_name"],
        "source_scope": "project" if cand.get("dataset_kind") == "project" else "agent",
        "file_name": p.get("file_name") or (doc.original_name if doc else ""),
        "folder_path": p.get("folder_path") or "",
        "page_start": int(p.get("page_start") or 0),
        "page_end": int(p.get("page_end") or p.get("page_start") or 0),
        "section": p.get("section") or "",
        "version": p.get("version"),
        "chunk_index": p.get("chunk_index"),
        "generation": cand.get("generation"),
        "text": p.get("text") or "",
        "score": float(score),
        "score_stage": "rerank" if reranked else "rrf",
        "rrf_score": float(cand.get("rrf_score") or 0.0),
    }


async def retrieve(
    *,
    question: str,
    queries: Optional[Sequence[str]] = None,
    profile_slug: Optional[str] = None,
    tenant_id: Optional[str] = None,
    project_id: Optional[int] = None,
    dataset_ids: Optional[Sequence[str]] = None,
    folder: Optional[str] = None,
    document_ids: Optional[Sequence[str]] = None,
    top_k: Optional[int] = None,
    explicit_datasets: Optional[List[Dataset]] = None,
) -> Dict[str, Any]:
    """Search the permitted datasets and return reranked passages + warnings.

    ``explicit_datasets`` is used by the admin "try search" endpoint (already
    authorized by the admin auth layer); tools use the session scope instead.
    """
    clean_q = (question or "").strip()
    if not clean_q:
        raise DatasetError("search_invalid", 422, field="question")
    qlist = _normalize_queries(clean_q, queries)
    if not qlist:
        return {"results": [], "warnings": ["empty_query"], "notice": "empty_query"}
    if explicit_datasets is not None:
        datasets = [d for d in explicit_datasets if d.deleted_at is None]
    else:
        datasets = await access.session_datasets(
            profile_slug, tenant_id=tenant_id, project_id=project_id
        )
    if dataset_ids:
        wanted = {str(x) for x in dataset_ids}
        datasets = [d for d in datasets if d.id in wanted]
    if not datasets:
        return {
            "results": [],
            "warnings": ["no_datasets"],
            "notice": "no_datasets",
        }
    limits = await get_settings(tenant_id or datasets[0].tenant_id)
    warnings: List[str] = []
    overrides = await model_settings.load_overrides([d.id for d in datasets])
    candidates, w = await _search_candidates(
        datasets,
        question=clean_q,
        queries=qlist,
        limits=limits,
        folder=folder,
        document_ids=list(document_ids) if document_ids else None,
        overrides=overrides,
    )
    warnings.extend(w)
    k = int(top_k or limits.results_top_k)
    k = max(1, min(k, 50))
    if not candidates:
        notice = "no_results"
        if "embedding_unavailable" in warnings:
            notice = "no_results_bm25"
        return {"results": [], "warnings": sorted(set(warnings)), "notice": notice}
    # Rerank per effective configuration: datasets with a custom reranker use
    # their own endpoint/model/key; the others share the global Settings (or
    # RRF if no reranker is configured). Results are merged by score.
    groups: Dict[Any, List[Dict[str, Any]]] = {}
    group_cfgs: Dict[Any, Any] = {}
    for c in candidates:
        ov = overrides.get(c["dataset_id"])
        cfg = model_settings.rerank_settings_for_override(ov)
        key = None if cfg is None else (cfg.base_url, cfg.model, cfg.api_key)
        groups.setdefault(key, []).append(c)
        group_cfgs[key] = cfg
    reranked_any = False
    results: List[Dict[str, Any]] = []
    threshold = float(limits.score_threshold)
    for key, group in groups.items():
        cfg = group_cfgs[key]
        if cfg is None:
            enabled = rerank.rerank_enabled()
        else:
            enabled = cfg.configured
        if not enabled:
            if cfg is None:
                warnings.append("reranker_not_configured")
            else:
                warnings.append("reranker_not_configured")
            results.extend(_passage(c, c["rrf_score"], reranked=False) for c in group)
            continue
        docs_text = []
        for c in group:
            p = c["payload"]
            label = "/".join(x for x in (p.get("folder_path"), p.get("file_name")) if x)
            section = p.get("section") or ""
            docs_text.append(
                f"{label}{' | ' + section if section else ''}\n{p.get('text') or ''}"
            )
        try:
            ranked = await rerank.rerank(
                clean_q, docs_text, top_n=len(docs_text), settings=cfg
            )
            reranked_any = True
            for idx, score in ranked:
                if score < threshold:
                    continue
                results.append(_passage(group[idx], score, reranked=True))
        except Exception as exc:  # noqa: BLE001
            logger.warning("reranker unavailable: %s", exc)
            reason = str(exc).lower()
            if "does not support rerank" in reason or "rerank_api_error" in reason:
                # Server reachable but the model cannot serve /rerank
                # (e.g. Qwen3-Reranker without vLLM sequence-classification
                # overrides): distinguish it from a network outage.
                warnings.append("reranker_incompatible")
            else:
                warnings.append("reranker_unavailable")
            results.extend(_passage(c, c["rrf_score"], reranked=False) for c in group)
    reranked = reranked_any
    if results:
        results.sort(
            key=lambda r: (float(r.get("score") or 0.0), int(r.get("page_start") or 0)),
            reverse=True,
        )
        # Keep the order within reranked groups (already sorted by rerank score)
        # and within RRF groups; limit to top_k globally.
        results = results[:k]
    elif reranked_any:
        warnings.append("below_score_threshold")
    notice = None
    if not results:
        notice = "below_score_threshold" if reranked_any else "no_results"
    logger.info(
        "dataset search datasets=%d candidates=%d results=%d reranked=%s warnings=%s",
        len(datasets),
        len(candidates),
        len(results),
        reranked,
        ",".join(sorted(set(warnings))) or "-",
    )
    return {
        "results": results,
        "warnings": sorted(set(warnings)),
        "notice": notice,
        "reranked": reranked,
        "candidate_count": len(candidates),
    }
