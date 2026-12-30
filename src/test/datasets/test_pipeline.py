"""End-to-end dataset pipeline: uploads, parsing, indexing, retrieval,
blue/green generations, deletion and retry (plan §22)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from src.test.datasets.helpers import (
    dataset_env,
    docx_bytes,
    pdf_bytes,
    pptx_bytes,
    upload,
    xlsx_bytes,
    zip_bytes,
)


@pytest.mark.anyio
async def test_upload_mixed_batch_reaches_final_statuses(monkeypatch, tmp_path):
    """A mixed batch (PDF, DOCX, XLSX, HTML, TXT, ZIP, binary) reaches
    ready / stored_only with pages on disk; ZIP children go in a subfolder."""
    from src.datasets import service, storage

    async with dataset_env(monkeypatch, tmp_path, start_worker=True) as env:
        ds = await service.create_dataset(name="Mix", description="Documenti aziendali")
        await upload(ds, "contratto.pdf", pdf_bytes(2), "application/pdf")
        await upload(ds, "note.txt", b"Ferie: 25 giorni annuali.", "text/plain")
        await upload(
            ds,
            "policy.html",
            b"<html><body><h1>Ferie</h1><p>Policy ferie.</p></body></html>",
            "text/html",
        )
        await upload(
            ds,
            "costi.xlsx",
            xlsx_bytes(),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        await upload(
            ds,
            "capitolato.docx",
            docx_bytes(),
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )
        await upload(
            ds,
            "archivio.zip",
            zip_bytes({"docs/a.txt": b"Alpha archivio", "docs/sub/b.txt": b"Beta sub"}),
            "application/zip",
        )
        await upload(
            ds, "binario.bin", b"\x00\x01\x02\x03\x00\xff", "application/octet-stream"
        )
        await env.worker.wait_idle(90)

        docs, total = await service.list_documents(ds.id, limit=100)
        by_name = {d.original_name: d for d in docs}
        # 7 uploads, the archive row is gone after extraction, + 2 children = 8.
        assert total == 8
        for name in (
            "contratto.pdf",
            "note.txt",
            "policy.html",
            "costi.xlsx",
            "capitolato.docx",
        ):
            assert by_name[name].status == "ready", (
                name,
                by_name[name].status,
                by_name[name].error_code,
            )
            assert by_name[name].page_count >= 1
        assert by_name["binario.bin"].status == "stored_only"
        assert by_name["a.txt"].folder_path == "archivio/docs"
        assert by_name["b.txt"].folder_path == "archivio/docs/sub"
        assert by_name["a.txt"].status == "ready"
        # Pages of the PDF are Markdown files inside data/datasets/<id>/derived/...
        pdf_doc = by_name["contratto.pdf"]
        page2 = storage.page_path(ds.id, pdf_doc.id, 2, pdf_doc.version)
        assert page2.is_file() and "pagina 2" in page2.read_text(encoding="utf-8")
        # The archive original was not kept, children originals are on disk.
        zpath = storage.original_path(
            ds.id, by_name["a.txt"].id, by_name["a.txt"].stored_name
        )
        assert zpath.is_file()


@pytest.mark.anyio
async def test_retrieval_hybrid_degradations_and_multiple_datasets(
    monkeypatch, tmp_path
):
    """Hybrid search returns passages with file/page; embedding failure falls
    back to BM25 with a warning; reranker failure falls back to RRF; threshold
    filters reranked results; same model embeds queries once."""
    from src.datasets import retrieval, service
    from src.datasets import embeddings as emb_mod
    from src.datasets import rerank as rerank_mod

    async with dataset_env(monkeypatch, tmp_path, start_worker=True) as env:
        ds1 = await service.create_dataset(name="HR", description="Procedure HR")
        ds2 = await service.create_dataset(name="IT", description="Manuali IT")
        await upload(
            ds1, "ferie.txt", b"Ferie annuali: 25 giorni di congedo retribuito."
        )
        await upload(
            ds1, "rimborsi.txt", b"Rimborsi spese: inviare ricevuta entro 30 giorni."
        )
        await upload(ds2, "vpn.txt", b"Configurazione VPN aziendale passo passo.")
        await env.worker.wait_idle(60)

        res = await retrieval.retrieve(
            question="quanti giorni di ferie?", explicit_datasets=[ds1, ds2]
        )
        assert res["results"], res
        top = res["results"][0]
        assert top["file_name"] == "ferie.txt"
        assert top["page_start"] == 1 and top["document_id"]
        assert "reranker_not_configured" in res["warnings"]
        assert res["results"][0]["score_stage"] == "rrf"

        # Embedding unavailable -> sparse-only search with explicit warning.
        async def broken_embed(texts, profile=None, **kwargs):
            raise emb_mod.EmbeddingError(
                "embedding_unavailable", "down", retryable=True
            )

        monkeypatch.setattr(retrieval, "embed_texts", broken_embed)
        degraded = await retrieval.retrieve(
            question="VPN aziendale", explicit_datasets=[ds2]
        )
        assert degraded["results"]
        assert "embedding_unavailable" in degraded["warnings"]

        # Reranker failing -> RRF order, no threshold, warning.
        monkeypatch.setattr(rerank_mod, "rerank_enabled", lambda: True)

        async def rerank_down(*args, **kwargs):
            raise rerank_mod.RerankError("rerank_unavailable")

        monkeypatch.setattr(rerank_mod, "rerank", rerank_down)
        fallback = await retrieval.retrieve(question="ferie", explicit_datasets=[ds1])
        assert fallback["results"] and "reranker_unavailable" in fallback["warnings"]

        # Reachable server whose model rejects /rerank gets a specific warning.
        async def rerank_incompatible(*args, **kwargs):
            raise rerank_mod.RerankError(
                "rerank_api_error:The model does not support Rerank (Score) API"
            )

        monkeypatch.setattr(rerank_mod, "rerank", rerank_incompatible)
        incompatible = await retrieval.retrieve(
            question="ferie", explicit_datasets=[ds1]
        )
        assert (
            incompatible["results"]
            and "reranker_incompatible" in incompatible["warnings"]
        )

        # Reranker success applies the configured threshold (0.30).
        async def rerank_up(question, documents, top_n=None, settings=None):
            return [
                (i, 0.9 if "ferie" in d.lower() else 0.1)
                for i, d in enumerate(documents)
            ]

        monkeypatch.setattr(rerank_mod, "rerank", rerank_up)
        ranked = await retrieval.retrieve(question="ferie", explicit_datasets=[ds1])
        assert ranked["reranked"] is True
        assert all(r["score"] >= 0.30 for r in ranked["results"])
        assert all("ferie" in r["text"].lower() for r in ranked["results"])


@pytest.mark.anyio
async def test_delete_document_and_retry(monkeypatch, tmp_path):
    """Deleting removes points/files/row asynchronously; retry re-parses a
    failed document after the original is fixed."""
    from src.datasets import retrieval, service, storage

    async with dataset_env(monkeypatch, tmp_path, start_worker=True) as env:
        ds = await service.create_dataset(name="Lifecycle")
        doc, _ = await upload(
            ds, "da-cancellare.txt", b"contenuto segreto da cancellare"
        )
        broken, _ = await upload(ds, "rotto.pdf", b"%PDF-1.4 broken content")
        await env.worker.wait_idle(60)
        doc = await service.get_document(ds.id, doc.id)
        broken = await service.get_document(ds.id, broken.id)
        assert doc.status == "ready" and broken.status == "failed"
        assert broken.error_code == "parse_failed"
        orig = storage.original_path(ds.id, broken.id, broken.stored_name)
        orig.write_bytes(pdf_bytes(1))

        retried = await service.retry_document(ds, broken)
        assert retried.status == "queued"
        await env.worker.wait_idle(60)
        broken = await service.get_document(ds.id, broken.id)
        assert broken.status == "ready" and broken.page_count == 1

        deleting = await service.delete_document(ds, doc)
        assert deleting.status == "deleting"
        await env.worker.wait_idle(60)
        assert await service.get_document(ds.id, doc.id, include_deleting=True) is None
        assert not storage.original_path(ds.id, doc.id, doc.stored_name).exists()
        res = await retrieval.retrieve(
            question="contenuto segreto", explicit_datasets=[ds]
        )
        assert all(r["document_id"] != doc.id for r in res["results"])


@pytest.mark.anyio
async def test_blue_green_reindex_cancel_activate_and_upload_during_reindex(
    monkeypatch, tmp_path
):
    """A reindex builds generation n+1 while n answers; uploads during it are
    indexed in both; cancel keeps n; activation with failures needs force."""
    from sqlalchemy import select

    from src.data.engine import get_async_session_maker
    from src.data.models import DatasetDocumentIndex, DatasetIndexGeneration, DatasetJob
    from src.datasets import errors as E, indexes, service, vector_store
    from src.datasets.errors import DatasetError

    async with dataset_env(monkeypatch, tmp_path, start_worker=True) as env:
        ds = await service.create_dataset(name="Gen")
        doc1, _ = await upload(ds, "uno.txt", b"Ferie 25 giorni.")
        await env.worker.wait_idle(60)
        ds = await service.get_dataset(ds.id)
        assert ds.active_generation == 0

        # Cancel a building generation: old active stays, points of building removed.
        await env.worker.stop()
        gen1 = await indexes.start_reindex(ds)
        assert gen1.generation == 1 and gen1.status == "building"
        cancelled = await indexes.cancel_generation(ds, 1)
        assert cancelled.status == "failed"
        ds = await service.get_dataset(ds.id)
        assert ds.active_generation == 0

        # Upload during reindex: parse completes into active + building gen,
        # reindex job indexes existing docs, then auto-swap to the new gen.
        await env.worker.start()
        gen2 = await indexes.start_reindex(ds)
        assert gen2.generation == 2
        doc2, _ = await upload(ds, "due.txt", b"VPN aziendale e accesso remoto.")
        await env.worker.wait_idle(120)
        ds = await service.get_dataset(ds.id)
        assert ds.active_generation == 2
        async with get_async_session_maker()() as session:
            gens = {
                g.generation: g
                for g in (await session.execute(select(DatasetIndexGeneration)))
                .scalars()
                .all()
            }
            assert gens[2].status == "active" and gens[0].status == "retired"
            rows = (
                (
                    await session.execute(
                        select(DatasetDocumentIndex).where(
                            DatasetDocumentIndex.generation == 2
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert {r.document_id for r in rows if r.status == "indexed"} == {
                doc1.id,
                doc2.id,
            }
        # Old generation points were deleted after the swap.
        old_count = await vector_store.count_points(
            gens[0].collection, dataset_id=ds.id, generation=0
        )
        assert old_count == 0
        new_count = await vector_store.count_points(
            gens[2].collection, dataset_id=ds.id, generation=2
        )
        assert new_count >= 2

        # Activation with a failed index requires force=True.
        await env.worker.stop()
        gen3 = await indexes.start_reindex(ds)
        async with get_async_session_maker()() as session:
            # Simulate a document failing in the new generation and no pending.
            session.add(
                DatasetDocumentIndex(
                    document_id=doc1.id,
                    generation=gen3.generation,
                    status="failed",
                    indexed_version=1,
                    error="embedding_unavailable",
                )
            )
            session.add(
                DatasetDocumentIndex(
                    document_id=doc2.id,
                    generation=gen3.generation,
                    status="indexed",
                    indexed_version=1,
                    chunk_count=1,
                )
            )
            await session.commit()
        ds = await service.get_dataset(ds.id)
        with pytest.raises(DatasetError) as ei:
            await indexes.activate_generation(ds, gen3.generation, force=False)
        assert ei.value.code == E.ERR_GENERATION_HAS_FAILURES
        activated = await indexes.activate_generation(ds, gen3.generation, force=True)
        assert activated.status == "active"
        ds = await service.get_dataset(ds.id)
        assert ds.active_generation == gen3.generation


@pytest.mark.anyio
async def test_restart_resume_preserves_pages_already_written(monkeypatch, tmp_path):
    """A parse job requeued after a restart carries resume=true, keeps the
    derived pages already on disk and skips them in the child parser (§8.2.6)."""
    from src.datasets import queue, service, storage

    async with dataset_env(monkeypatch, tmp_path, start_worker=False) as env:
        ds = await service.create_dataset(name="Resume")
        doc, _ = await upload(ds, "contratto.pdf", pdf_bytes(2), "application/pdf")
        claimed = await queue.claim_next()
        assert claimed is not None and claimed["type"] == "parse"
        # Simulate a crash after page 1 was written by the interrupted child.
        pages_dir = storage.pages_dir(ds.id, doc.id, 1)
        pages_dir.mkdir(parents=True, exist_ok=True)
        (pages_dir / "p0001.md").write_text(
            "PAGINA UNO SALVATA PRIMA DEL RIAVVIO", encoding="utf-8"
        )
        assert await queue.requeue_running_at_startup() == 1
        jobs = await queue.list_jobs(ds.id)
        parse_job = next(j for j in jobs if j["id"] == claimed["id"])
        assert parse_job["status"] == "queued"
        assert (parse_job.get("payload") or {}).get("resume") is True

        env.worker = __import__(
            "src.datasets.worker", fromlist=["get_worker"]
        ).get_worker()
        await env.worker.start()
        await env.worker.wait_idle(60)
        fresh = await service.get_document(ds.id, doc.id)
        assert fresh.status == "ready" and fresh.page_count == 2
        # Page 1 was not regenerated/overwritten by the resumed run.
        assert (pages_dir / "p0001.md").read_text(
            encoding="utf-8"
        ) == "PAGINA UNO SALVATA PRIMA DEL RIAVVIO"
        assert "pagina 2" in (pages_dir / "p0002.md").read_text(encoding="utf-8")
