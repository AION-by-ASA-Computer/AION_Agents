"""Embedding client (built-in/external), reranker client and Qdrant fail-closed."""

from __future__ import annotations

import pytest
from src.test.datasets.helpers import dataset_env


@pytest.mark.anyio
async def test_builtin_embedding_and_external_provider(monkeypatch):
    """Without an external endpoint a 384-dim vector is returned; with an
    OpenAI-compatible endpoint the async client batches and parses vectors."""
    import httpx

    from src.datasets import embeddings as emb

    monkeypatch.delenv("AION_EMBEDDING_URL", raising=False)
    monkeypatch.delenv("AION_EMBEDDING_MODEL", raising=False)
    monkeypatch.setenv("AION_EMBEDDINGS_PROVIDER", "builtin")
    profile = emb.current_settings_profile()
    assert profile.provider == "builtin"
    vecs = await emb.embed_texts(["ferie 25 giorni", "ferie 25 giorni"])
    assert len(vecs) == 2 and len(vecs[0]) == 384 and vecs[0] == vecs[1]

    calls = []

    class FakeResponse:
        status_code = 200

        def json(self):
            return {
                "data": [
                    {"index": i, "embedding": [1.0, 0.0, 2.0]} for i in range(self.n)
                ]
            }

        def __init__(self, n):
            self.n = n

    class FakeClient:
        def __init__(self, timeout=None):
            self.timeout = timeout

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, json=None, headers=None):
            calls.append((url, json, headers))
            return FakeResponse(len(json["input"]))

    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    monkeypatch.setenv("AION_EMBEDDINGS_PROVIDER", "vllm")
    monkeypatch.setenv("AION_EMBEDDING_URL", "http://embed.local/v1/embeddings")
    monkeypatch.setenv("AION_EMBEDDING_MODEL", "bge-m3")
    monkeypatch.setenv("AION_EMBEDDINGS_API_KEY", "sk-secret")
    profile = emb.current_settings_profile()
    vecs = await emb.embed_texts(["a", "b"], profile)
    assert vecs == [[1.0, 0.0, 2.0], [1.0, 0.0, 2.0]]
    assert calls and calls[0][0] == "http://embed.local/v1/embeddings"
    assert calls[0][1] == {"input": ["a", "b"], "model": "bge-m3"}
    assert calls[0][2]["Authorization"] == "Bearer sk-secret"

    # HTTP 503 is a retryable EmbeddingError; 401 is not retryable.
    class BadClient(FakeClient):
        def __init__(self, timeout=None, status=503):
            super().__init__(timeout)
            self.status = status

        async def post(self, url, json=None, headers=None):
            class R:
                def __init__(self, code):
                    self.status_code = code

            return R(self.status)

    status = {"code": 503}

    class BadStatusClient(FakeClient):
        async def post(self, url, json=None, headers=None):
            class R:
                status_code = status["code"]

            return R()

    monkeypatch.setattr(httpx, "AsyncClient", BadStatusClient)
    with pytest.raises(emb.EmbeddingError) as ei:
        await emb.embed_texts(["x"], profile)
    assert ei.value.code == "embedding_unavailable" and ei.value.retryable is True
    status["code"] = 401
    with pytest.raises(emb.EmbeddingError) as ei:
        await emb.embed_texts(["x"], profile)
    assert ei.value.code == "embedding_auth_failed" and ei.value.retryable is False


@pytest.mark.anyio
async def test_rerank_client_parses_scores_and_falls_back_on_error(monkeypatch):
    """Reranker posts query+documents and sorts by relevance; non-configured
    and errors raise RerankError so retrieval falls back to RRF."""
    import httpx

    from src.datasets import rerank

    monkeypatch.delenv("AION_RERANK_BASE_URL", raising=False)
    monkeypatch.delenv("AION_RERANK_MODEL", raising=False)
    assert not rerank.rerank_enabled()
    with pytest.raises(rerank.RerankError):
        await rerank.rerank("q", ["a"])

    monkeypatch.setenv("AION_RERANK_BASE_URL", "http://rerank.local")
    monkeypatch.setenv("AION_RERANK_MODEL", "bge-reranker")
    monkeypatch.setenv("AION_RERANK_API_KEY", "rk")
    assert rerank.rerank_enabled()
    seen = {}

    class Resp:
        status_code = 200

        def json(self):
            return {
                "results": [
                    {"index": 1, "relevance_score": 0.9},
                    {"index": 0, "relevance_score": 0.2},
                ]
            }

    class FakeClient:
        def __init__(self, timeout=None):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, json=None, headers=None):
            seen.update({"url": url, "json": json, "headers": headers})
            return Resp()

    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    ranked = await rerank.rerank("domanda", ["doc a", "doc b"], top_n=2)
    assert ranked == [(1, 0.9), (0, 0.2)]
    assert seen["url"] == "http://rerank.local/v1/rerank"
    assert seen["json"]["query"] == "domanda" and seen["json"]["documents"] == [
        "doc a",
        "doc b",
    ]
    assert seen["headers"]["Authorization"] == "Bearer rk"

    class FailingClient(FakeClient):
        async def post(self, url, json=None, headers=None):
            class R:
                status_code = 500

            return R()

    monkeypatch.setattr(httpx, "AsyncClient", FailingClient)
    with pytest.raises(rerank.RerankError):
        await rerank.rerank("q", ["a"])

    class ErrorBodyClient(FakeClient):
        async def post(self, url, json=None, headers=None):
            class R:
                status_code = 200

                def json(self):
                    return {
                        "error": {
                            "message": "The model does not support Rerank (Score) API",
                            "code": 400,
                        }
                    }

            return R()

    monkeypatch.setattr(httpx, "AsyncClient", ErrorBodyClient)
    with pytest.raises(rerank.RerankError) as ei:
        await rerank.rerank("q", ["a"])
    assert "rerank_api_error" in str(ei.value)
    assert "does not support Rerank" in str(ei.value)


@pytest.mark.anyio
async def test_vector_store_fails_closed_without_scope(monkeypatch, tmp_path):
    """search() refuses missing dataset_id/generation; point ids are deterministic."""
    from src.datasets import vector_store

    async with dataset_env(monkeypatch, tmp_path):
        with pytest.raises(ValueError):
            await vector_store.search(
                "aion_ds_x", dataset_id=None, generation=1, dense=[1.0], sparse=None
            )
        with pytest.raises(ValueError):
            await vector_store.search(
                "aion_ds_x", dataset_id="ds", generation=None, dense=[1.0], sparse=None
            )
        a = vector_store.point_id("doc-1", 2, 7)
        assert a == vector_store.point_id("doc-1", 2, 7)
        assert a != vector_store.point_id("doc-1", 3, 7)


@pytest.mark.anyio
async def test_settings_rerank_test_endpoint_uses_saved_or_override_settings(
    monkeypatch,
):
    """POST /admin/settings/rerank-test uses saved env or unsaved wizard values."""
    from fastapi import HTTPException

    from src.api import settings_api
    from src.datasets import rerank

    monkeypatch.delenv("AION_RERANK_BASE_URL", raising=False)
    monkeypatch.delenv("AION_RERANK_MODEL", raising=False)
    with pytest.raises(HTTPException) as ei:
        await settings_api.test_reranker(None)
    assert ei.value.status_code == 400

    monkeypatch.setenv("AION_RERANK_BASE_URL", "http://rerank.local")
    monkeypatch.setenv("AION_RERANK_MODEL", "m1")
    captured = {}

    async def fake_rerank(question, docs, top_n=None, settings=None):
        captured["question"] = question
        captured["docs"] = docs
        captured["model"] = settings.model
        return [(0, 0.8)]

    monkeypatch.setattr(rerank, "rerank", fake_rerank)
    out = await settings_api.test_reranker(
        settings_api.RerankTestRequest(
            query="domanda", documents=["doc"], base_url="http://other", model="m2"
        )
    )
    assert out["ok"] is True and out["model"] == "m2"
    assert captured["question"] == "domanda" and captured["docs"] == ["doc"]
    assert out["results"][0]["index"] == 0 and out["results"][0]["score"] == 0.8
