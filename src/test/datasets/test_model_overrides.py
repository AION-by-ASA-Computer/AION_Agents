"""Per-dataset model overrides: embedding, reranking and OCR default/custom."""

from __future__ import annotations

import hashlib
import json

import pytest
from sqlalchemy import select

from src.test.test_access_groups import ADMIN, ANNA, BRUNO, _group
from src.test.datasets.helpers import (
    client,
    dataset_env,
    grant_projects,
    headers,
    upload,
)


@pytest.mark.anyio
async def test_dataset_model_settings_embedding_rerank_ocr(monkeypatch, tmp_path):
    """Custom endpoints override the global Settings only for one dataset;
    keys stay encrypted/masked; embedding changes trigger a blue/green reindex;
    reranking uses the dataset endpoint; OCR is passed to the parse child."""
    from src.datasets import embeddings as emb_mod
    from src.datasets import (
        indexes,
        model_settings,
        retrieval,
        service,
        worker as worker_mod,
    )
    from src.datasets import rerank as rerank_mod
    from src.datasets.embeddings import EmbeddingProfile
    from src.datasets.parsers import base as parser_base
    from src.data.engine import get_async_session_maker
    from src.data.models import DatasetModelSettings

    async with dataset_env(monkeypatch, tmp_path, start_worker=True) as env:
        ds = await service.create_dataset(name="Overrides", description="Test")
        doc, _ = await upload(ds, "ferie.txt", b"Le ferie annuali sono 25 giorni.")
        await env.worker.wait_idle(60)
        ds = await service.get_dataset(ds.id)
        assert ds.active_generation == 0

        boss = headers(ADMIN, "boss", ["admin"])
        async with client() as c:
            r = await c.get(f"/admin/datasets/{ds.id}/model-settings", headers=boss)
            assert r.status_code == 200, r.text
            data = r.json()
            assert data["embedding"]["mode"] == "default"
            assert data["rerank"]["mode"] == "default"
            assert data["ocr"]["mode"] == "default"
            assert data["effective_embedding"]["provider"] == "builtin"
            assert data["embedding_outdated"] is False

            # Custom reranker only for this dataset.
            r = await c.put(
                f"/admin/datasets/{ds.id}/model-settings",
                json={
                    "rerank": {
                        "mode": "custom",
                        "base_url": "http://rerank.dataset/v1/rerank",
                        "model": "my-reranker",
                        "api_key": "top-secret-rerank",
                    }
                },
                headers=boss,
            )
            assert r.status_code == 200, r.text
            out = r.json()
            assert out["rerank"]["mode"] == "custom"
            assert out["rerank"]["api_key"] == "***"
            assert out["effective_rerank"]["source"] == "custom"
            assert out["effective_rerank"]["model"] == "my-reranker"

            # Custom OCR endpoint (key optional) is passed to parse children.
            r = await c.put(
                f"/admin/datasets/{ds.id}/model-settings",
                json={
                    "ocr": {
                        "mode": "custom",
                        "base_url": "http://ocr.dataset/v1",
                        "model": "glm-custom",
                    }
                },
                headers=boss,
            )
            assert r.status_code == 200, r.text
            assert r.json()["effective_ocr"]["source"] == "custom"
            assert r.json()["effective_ocr"]["configured"] is True
            child_env = await model_settings.parse_child_env(ds.id)
            assert "AION_DATASET_OCR_OVERRIDE" in child_env
            ocr_cfg = json.loads(child_env["AION_DATASET_OCR_OVERRIDE"])
            assert ocr_cfg["base_url"] == "http://ocr.dataset/v1"
            assert ocr_cfg["model"] == "glm-custom"

            # Validation: custom requires base_url and model.
            r = await c.put(
                f"/admin/datasets/{ds.id}/model-settings",
                json={"rerank": {"mode": "custom", "base_url": "", "model": ""}},
                headers=boss,
            )
            assert r.status_code == 422
            assert r.json()["detail"]["code"] == "invalid_model_settings"

            # Keys are encrypted in the DB (never plaintext).
            async with get_async_session_maker()() as session:
                row = await session.get(DatasetModelSettings, ds.id)
                assert row is not None
                assert row.rerank_api_key_encrypted != "top-secret-rerank"
                assert row.rerank_mode == "custom"

        # Retrieval uses the custom reranker of the dataset.
        captured = {}

        async def fake_rerank(question, documents, top_n=None, settings=None):
            captured["settings"] = settings
            return [(i, 0.9 - i * 0.01) for i in range(len(documents))]

        monkeypatch.setattr(rerank_mod, "rerank", fake_rerank)
        res = await retrieval.retrieve(question="ferie", explicit_datasets=[ds])
        assert res["results"]
        assert captured["settings"] is not None
        assert captured["settings"].base_url == "http://rerank.dataset/v1/rerank"
        assert captured["settings"].model == "my-reranker"
        assert captured["settings"].api_key == "top-secret-rerank"
        assert res["results"][0]["score_stage"] == "rerank"

        # OCR override is honoured by the parser helper.
        captured_ocr = {}

        async def fake_ocr(image_bytes, mime, instruction, **kwargs):
            captured_ocr.update(kwargs)
            return "testo custom"

        from src.tools import ocr_client

        monkeypatch.setattr(ocr_client, "ocr_image", fake_ocr)
        monkeypatch.setenv(
            "AION_DATASET_OCR_OVERRIDE", child_env["AION_DATASET_OCR_OVERRIDE"]
        )
        try:
            txt = await parser_base.ocr_image_bytes(b"x", "image/png", "it")
        finally:
            monkeypatch.delenv("AION_DATASET_OCR_OVERRIDE", raising=False)
        assert txt == "testo custom"
        assert captured_ocr["base_url"] == "http://ocr.dataset/v1"
        assert captured_ocr["model"] == "glm-custom"

        # Custom embedding: reindex is started automatically and the new
        # generation stores provider/model/encrypted key with its dimension.
        async def fake_probe(profile: EmbeddingProfile):
            if profile.provider == "builtin":
                vec = (await emb_mod.embed_texts(["probe"], profile))[0]
                return profile, vec
            return (
                EmbeddingProfile(
                    provider=profile.provider,
                    base_url=profile.base_url,
                    model=profile.model,
                    api_key=profile.api_key,
                    dimension=4,
                ),
                [0.1, 0.2, 0.3, 0.4],
            )

        original_worker_embed = worker_mod.embed_texts

        async def fake_worker_embed(texts, profile=None, **kwargs):
            if profile is not None and profile.provider != "builtin":
                return [[0.1, 0.2, 0.3, 0.4] for _ in texts]
            return await original_worker_embed(texts, profile, **kwargs)

        async def fake_indexes_embed(texts, profile=None, **kwargs):
            if profile is not None and profile.provider != "builtin":
                return [[0.1, 0.2, 0.3, 0.4] for _ in texts]
            return await emb_mod.embed_texts(texts, profile, **kwargs)

        monkeypatch.setattr(indexes, "_probe_or_fill", fake_probe)
        monkeypatch.setattr(worker_mod, "embed_texts", fake_worker_embed)
        monkeypatch.setattr(indexes, "embed_texts", fake_indexes_embed)

        async with client() as c:
            r = await c.put(
                f"/admin/datasets/{ds.id}/model-settings",
                json={
                    "embedding": {
                        "mode": "custom",
                        "provider": "vllm",
                        "base_url": "http://embed.dataset/v1/embeddings",
                        "model": "custom-embed",
                        "api_key": "embed-secret",
                    }
                },
                headers=boss,
            )
            assert r.status_code == 200, r.text
            out = r.json()
            assert out["embedding"]["mode"] == "custom"
            assert out["embedding"]["api_key"] == "***"
            assert out["reindex_started"] is True
            assert out["reindex_generation"] == 1
            assert out["embedding_outdated"] is True  # active gen still old until swap
        await env.worker.wait_idle(90)
        ds = await service.get_dataset(ds.id)
        assert ds.active_generation == 1
        gens = await service.list_generations(ds.id)
        gen1 = next(g for g in gens if g.generation == 1)
        assert gen1.provider == "vllm" and gen1.model == "custom-embed"
        assert gen1.base_url == "http://embed.dataset/v1/embeddings"
        assert gen1.dimension == 4
        assert gen1.status == "active"
        async with get_async_session_maker()() as session:
            row = await get_async_session_get(session, DatasetModelSettings, ds.id)
            assert row.embedding_api_key_encrypted != "embed-secret"
        async with client() as c:
            r = await c.get(f"/admin/datasets/{ds.id}/model-settings", headers=boss)
            assert r.json()["embedding_outdated"] is False
            assert r.json()["active_generation"]["provider"] == "vllm"
            # Back to default: another generation with builtin profile.
            r = await c.put(
                f"/admin/datasets/{ds.id}/model-settings",
                json={"embedding": {"mode": "default"}},
                headers=boss,
            )
            assert r.status_code == 200 and r.json()["reindex_started"] is True
        await env.worker.wait_idle(90)
        ds = await service.get_dataset(ds.id)
        assert ds.active_generation == 2
        gen2 = next(
            g for g in await service.list_generations(ds.id) if g.generation == 2
        )
        assert gen2.provider == "builtin"


async def get_async_session_get(session, model, pk):
    return await session.get(model, pk)


@pytest.mark.anyio
async def test_project_model_settings_api_only_affects_that_project(
    monkeypatch, tmp_path
):
    """Project hidden dataset can override models per project (owner/maintainer
    can edit; plain member cannot); another project keeps defaults."""
    from src.datasets import model_settings, service

    async with dataset_env(monkeypatch, tmp_path, start_worker=False) as env:
        await grant_projects()
        anna, bruno = headers(ANNA, "anna"), headers(BRUNO, "bruno")
        async with client() as c:
            await c.post("/v1/projects", json={"name": "Proj A"}, headers=anna)
            await c.post("/v1/projects", json={"name": "Proj B"}, headers=anna)
            await c.post(
                "/v1/projects/proj-a/members",
                json={"user_id": BRUNO, "role": "member"},
                headers=anna,
            )
            # No dataset yet -> GET returns default payload without creating one.
            r = await c.get("/v1/projects/proj-a/files/model-settings", headers=anna)
            assert r.status_code == 200
            assert r.json()["embedding"]["mode"] == "default"
            assert await service.dataset_for_project(1) is None

            body = {
                "embedding": {
                    "mode": "custom",
                    "provider": "ollama",
                    "base_url": "http://embed.proj-a/v1/embeddings",
                    "model": "proj-embed",
                },
                "rerank": {
                    "mode": "custom",
                    "base_url": "http://rerank.proj-a/rerank",
                    "model": "proj-rerank",
                },
                "ocr": {
                    "mode": "custom",
                    "base_url": "http://ocr.proj-a/v1",
                    "model": "proj-ocr",
                },
            }
            r = await c.put(
                "/v1/projects/proj-a/files/model-settings", json=body, headers=anna
            )
            assert r.status_code == 200, r.text
            out = r.json()
            assert out["embedding"]["mode"] == "custom"
            assert out["effective_ocr"]["model"] == "proj-ocr"
            assert out["reindex_started"] is True

            # Plain member cannot edit; members can read.
            r = await c.put(
                "/v1/projects/proj-a/files/model-settings",
                json={"ocr": {"mode": "default"}},
                headers=bruno,
            )
            assert r.status_code == 403
            r = await c.get("/v1/projects/proj-a/files/model-settings", headers=bruno)
            assert r.status_code == 200 and r.json()["ocr"]["mode"] == "custom"

            # Project B still uses defaults; its dataset has no override row.
            r = await c.get("/v1/projects/proj-b/files/model-settings", headers=anna)
            assert r.json()["embedding"]["mode"] == "default"
            ds_a = await service.dataset_for_project(1)
            ds_b = await service.dataset_for_project(2)
            assert ds_a is not None and ds_b is None
            override = await model_settings.get_row(ds_a.id)
            assert override is not None and override.embedding_mode == "custom"
            child_env = await model_settings.parse_child_env(ds_a.id)
            assert "ocr.proj-a" in child_env["AION_DATASET_OCR_OVERRIDE"]


@pytest.mark.anyio
async def test_parse_job_passes_custom_ocr_env_to_child(monkeypatch, tmp_path):
    """handle_parse forwards the dataset custom OCR config to the child process
    via env (never argv) when the dataset uses a custom OCR endpoint."""
    from src.datasets import model_settings, queue, service, worker

    async with dataset_env(monkeypatch, tmp_path, start_worker=False) as env:
        ds = await service.create_dataset(name="OCR child env")
        doc, _ = await upload(ds, "scan.txt", b"testo")
        await model_settings.save_model_settings(
            ds,
            {
                "ocr": {
                    "mode": "custom",
                    "base_url": "http://ocr.child/v1",
                    "model": "child-ocr",
                    "api_key": "k-child",
                }
            },
        )
        job = await queue.claim_next()
        assert job is not None and job["type"] == "parse"
        captured = {}

        async def fake_child(argv, **kwargs):
            captured.update(kwargs)
            captured["argv"] = list(argv)
            return {
                "status": "failed",
                "error_code": "parse_failed",
                "error_message": "stop",
            }

        monkeypatch.setattr(worker, "run_parse_child", fake_child)
        with pytest.raises(worker.JobError):
            await worker.handle_parse(job)
        assert "AION_DATASET_OCR_OVERRIDE" in (captured.get("env_extra") or {})
        cfg = json.loads(captured["env_extra"]["AION_DATASET_OCR_OVERRIDE"])
        assert cfg["base_url"] == "http://ocr.child/v1"
        assert cfg["model"] == "child-ocr"
        # Never put the secret in argv.
        assert all("k-child" not in str(a) for a in captured["argv"])


@pytest.mark.anyio
async def test_model_probe_endpoints_normalize_urls_and_reuse_masked_keys(
    monkeypatch, tmp_path
):
    """Probe endpoints list GET /models models: accept URLs with /models or
    /rerank, keep API keys optional and reuse stored keys when masked."""
    from src.datasets import model_settings, service

    captured = []

    async def fake_probe(*, provider, api_base_url=None, api_key=None):
        captured.append(
            {
                "provider": provider,
                "api_base_url": api_base_url,
                "api_key": api_key,
            }
        )
        return {
            "healthy": True,
            "latency_ms": 12.5,
            "litellm_provider": "vllm",
            "base_url": api_base_url,
            "models_source": "live",
            "models": {"data": [{"id": "qwen3-reranker"}]},
            "warning": None,
        }

    monkeypatch.setattr("src.runtime.llm_probe.probe_llm_connection", fake_probe)
    async with dataset_env(monkeypatch, tmp_path, start_worker=False):
        ds = await service.create_dataset(name="Probe dataset")
        await model_settings.save_model_settings(
            ds,
            {
                "rerank": {
                    "mode": "custom",
                    "base_url": "http://vllm.example.local:8000/reranker/v1/rerank",
                    "model": "qwen3-reranker",
                    "api_key": "stored-secret",
                }
            },
        )
        boss = headers(ADMIN, "boss", ["admin"])
        async with client() as c:
            # Masked key -> backend decrypts and uses the stored secret; the
            # /models suffix (or /rerank) is stripped before probing /models.
            r = await c.post(
                f"/admin/datasets/{ds.id}/model-settings/probe",
                json={
                    "section": "rerank",
                    "base_url": "http://vllm.example.local:8000/reranker/v1/models",
                    "api_key": "***",
                },
                headers=boss,
            )
            assert r.status_code == 200, r.text
            assert r.json()["models"]["data"][0]["id"] == "qwen3-reranker"
            assert captured[-1] == {
                "provider": "openai",
                "api_base_url": "http://vllm.example.local:8000/reranker/v1",
                "api_key": "stored-secret",
            }

            # Empty string explicitly probes without a key (API key optional).
            r = await c.post(
                f"/admin/datasets/{ds.id}/model-settings/probe",
                json={
                    "section": "rerank",
                    "base_url": "http://vllm.example.local:8000/reranker/v1/rerank",
                    "api_key": "",
                },
                headers=boss,
            )
            assert r.status_code == 200, r.text
            assert captured[-1]["api_key"] is None

            # Global rerank probe resolves the saved masked env key.
            monkeypatch.setenv("AION_RERANK_API_KEY", "global-secret")
            r = await c.post(
                "/admin/settings/rerank-probe",
                json={
                    "base_url": "http://vllm.example.local:8000/reranker/v1/models",
                    "api_key": "***",
                },
                headers=boss,
            )
            assert r.status_code == 200, r.text
            assert (
                captured[-1]["api_base_url"]
                == "http://vllm.example.local:8000/reranker/v1"
            )
            assert captured[-1]["api_key"] == "global-secret"

            # No key at all is accepted for self-hosted probes.
            r = await c.post(
                "/admin/settings/rerank-probe",
                json={"base_url": "http://vllm.example.local:8000/reranker/v1"},
                headers=boss,
            )
            assert r.status_code == 200, r.text

            # Project probe endpoint is available to managers and reuses the
            # project dataset stored key.
            await grant_projects()
            owner = headers(ANNA, "anna")
            await c.post("/v1/projects", json={"name": "Probe Proj"}, headers=owner)
            await c.put(
                "/v1/projects/probe-proj/files/model-settings",
                json={
                    "rerank": {
                        "mode": "custom",
                        "base_url": "https://rerank.example.com/v1/rerank",
                        "model": "qwen3-reranker",
                        "api_key": "proj-secret",
                    }
                },
                headers=owner,
            )
            r = await c.post(
                "/v1/projects/probe-proj/files/model-settings/probe",
                json={
                    "section": "rerank",
                    "base_url": "https://rerank.example.com/v1/models",
                    "api_key": "***",
                },
                headers=owner,
            )
            assert r.status_code == 200, r.text
            assert captured[-1]["api_key"] == "proj-secret"
            assert captured[-1]["api_base_url"] == "https://rerank.example.com/v1"
            # Non-admin project users cannot make the backend probe private/LAN hosts.
            r = await c.post(
                "/v1/projects/probe-proj/files/model-settings/probe",
                json={
                    "section": "rerank",
                    "base_url": "http://vllm.example.local:8000/reranker/v1/models",
                    "api_key": "***",
                },
                headers=owner,
            )
            assert r.status_code == 422
            assert r.json()["detail"]["reason"] == "private_url_not_allowed"
