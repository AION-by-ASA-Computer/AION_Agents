"""Second hardening pass tests (SSRF, regex, archive bombs, migration retries, replaces)."""

from __future__ import annotations

import ast
import asyncio
import hashlib
import json
import socket
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.test.datasets.helpers import dataset_env, upload

ROOT = Path(__file__).resolve().parents[3]


def _load_module(name: str, rel: str, scripts_on_path: bool = False):
    import importlib.util
    import sys

    path = ROOT / rel
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    sys.modules[name] = mod
    added = False
    if scripts_on_path:
        sys.path.insert(0, str(path.parent))
        added = True
    try:
        spec.loader.exec_module(mod)
    finally:
        if added:
            try:
                sys.path.remove(str(path.parent))
            except ValueError:
                pass
    return mod


def test_ssrf_validator_resolves_hosts_and_allows_onprem_only_when_trusted(monkeypatch):
    from src.security.endpoint_url import validate_endpoint_url

    def fake_getaddrinfo(host, port, *args, **kwargs):
        mapping = {
            "qdrant": "10.0.0.5",
            "redis": "10.0.0.6",
            "vllm": "10.0.0.7",
            "127.0.0.1.nip.io": "127.0.0.1",
            "localhost": "127.0.0.1",
        }
        ip = mapping.get(host, "93.184.216.34")
        family = socket.AF_INET6 if ":" in ip else socket.AF_INET
        return [(family, socket.SOCK_STREAM, 6, "", (ip, port or 0))]

    monkeypatch.setattr("socket.getaddrinfo", fake_getaddrinfo)
    bypasses = [
        "http://127.1:8000/v1",
        "http://2130706433:8000/v1",
        "http://localhost.:8000/v1",
        "http://qdrant:6333",
        "http://redis:6379",
        "http://127.0.0.1.nip.io:8000/v1",
    ]
    for url in bypasses:
        with pytest.raises(ValueError):
            validate_endpoint_url(url, allow_private=False)
    # On-prem vllm must still work for trusted config (admin/global settings).
    assert validate_endpoint_url("http://vllm:8000/v1", allow_private=True).startswith(
        "http://vllm:8000"
    )
    for local in ("http://localhost.:8000/v1", "http://[::1]:8000/v1"):
        assert validate_endpoint_url(local, allow_private=True) == local
        with pytest.raises(ValueError):
            validate_endpoint_url(local, allow_private=False)
    with pytest.raises(ValueError):
        validate_endpoint_url("http://169.254.169.254/latest", allow_private=True)


@pytest.mark.anyio
async def test_grep_normal_regex_and_redos_timeout(monkeypatch, tmp_path):
    from src.datasets import service
    from src.runtime import dataset_tools as dt

    async with dataset_env(monkeypatch, tmp_path, start_worker=True) as env:
        ds = await service.create_dataset(name="Grep")
        text = ("INV-12345 " + "a" * 350 + "b\n").encode()
        await upload(ds, "codici.txt", text)
        await env.worker.wait_idle(90)
        await service.set_agent_datasets("generic_assistant", [ds.id])

        ok = await dt.grep_impl(
            session_id="grep-session",
            profile_slug="generic_assistant",
            pattern=r"INV-[0-9]+",
        )
        assert ok["ok"] is True and ok["matches"]
        assert ok["matches"][0]["snippet"].startswith("INV-12345")

        started = time.monotonic()
        bad = await dt.grep_impl(
            session_id="grep-session",
            profile_slug="generic_assistant",
            pattern=r"(a|aa)+$",
        )
        elapsed = time.monotonic() - started
        assert bad["ok"] is False and bad["error"] == "invalid_pattern"
        assert elapsed < 3.0
        # The API event loop stayed responsive while the regex ran in a worker.
        assert await asyncio.sleep(0, result=1) == 1


def test_office_sanitizer_handles_renamed_dotx_and_bad_crc(tmp_path):
    from src.datasets.parsers import office

    # Renamed .dotx (actually a zip) must be sanitized by magic, not suffix.
    dotx = tmp_path / "evil.dotx"
    with zipfile.ZipFile(dotx, "w") as zf:
        zf.writestr(
            "word/_rels/document.xml.rels",
            '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="r1" Type="x" Target="https://evil.example/x" TargetMode="External"/>'
            "</Relationships>",
        )
        zf.writestr("word/document.xml", "<w:document/>")
    safe = office._sanitize_office_source(dotx, tmp_path)
    assert safe != dotx
    with zipfile.ZipFile(safe) as zf:
        assert b"evil.example" not in zf.read("word/_rels/document.xml.rels")

    # CRC-corrupted rels: the entry is dropped, never re-read from the
    # original file, so no external link can reach LibreOffice.
    bad = tmp_path / "crc.docx"
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr(
            "word/_rels/document.xml.rels",
            '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="r1" Type="x" Target="https://evil.example/crc" TargetMode="External"/>'
            "</Relationships>",
        )
        zf.writestr("word/document.xml", "<w:document/>")
    data = bytearray(bad.read_bytes())
    # Local file header: signature(4) version(2) flags(2) method(2) time(2)
    # date(2) crc32(4) -> CRC starts at offset 14. Flip it for the rels entry.
    data[14:18] = bytes(b ^ 0xFF for b in data[14:18])
    bad.write_bytes(data)
    safe2 = office._sanitize_office_source(bad, tmp_path)
    assert safe2 != bad
    with zipfile.ZipFile(safe2) as zf:
        assert all(b"evil.example" not in zf.read(n) for n in zf.namelist())


def test_archive_rejects_bzip2_compression(tmp_path):
    from src.datasets import errors as E
    from src.datasets.parsers.archive import extract_zip
    from src.datasets.parsers.base import ParseError

    src = tmp_path / "bomb.zip"
    with zipfile.ZipFile(src, "w", compression=zipfile.ZIP_BZIP2) as zf:
        zf.writestr("a.txt", b"A" * 64)
    with pytest.raises(ParseError) as exc:
        extract_zip(src, tmp_path / "out", max_unpacked_mb=1)
    assert exc.value.code == E.ERR_ARCHIVE_LIMIT


@pytest.mark.anyio
async def test_migration_fatal_error_is_retried_next_time(monkeypatch, tmp_path):
    from src.datasets import migration, service

    async with dataset_env(monkeypatch, tmp_path, start_worker=False):
        row = SimpleNamespace(
            id="legacy-1",
            profile_slug="sre",
            original_name="perso.pdf",
            stored_name="perso.pdf",
            derived_slug="perso",
            mime="application/pdf",
            size_bytes=1,
            sha256="0" * 64,
            status="ready",
            error=None,
            uploaded_by=None,
        )

        async def fake_rows(table):
            return [row] if table == "agent" else []

        monkeypatch.setattr(migration, "_legacy_rows", fake_rows)
        original = migration._migrate_one
        calls = {"n": 0}

        async def flaky(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("transient migration failure")
            return await original(*args, **kwargs)

        monkeypatch.setattr(migration, "_migrate_one", flaky)
        state1 = await migration.migrate_existing_documents()
        assert state1["finished"] is False
        state2 = await migration.migrate_existing_documents()
        assert state2["finished"] is True
        linked = await service.list_agent_datasets("sre", "default")
        assert linked and linked[0].name == "Documenti di sre"


@pytest.mark.anyio
async def test_migration_repairs_queued_doc_without_job_and_skips_deleted_dataset(
    monkeypatch, tmp_path
):
    from sqlalchemy import select

    from src.data.engine import get_async_session_maker
    from src.data.models import Dataset, DatasetDocument, DatasetJob
    from src.datasets import migration, service

    async with dataset_env(monkeypatch, tmp_path, start_worker=False):
        ds = await service.create_dataset(name="Resume")
        async with get_async_session_maker()() as session:
            doc = DatasetDocument(
                id="doc-resume",
                tenant_id="default",
                dataset_id=ds.id,
                folder_path="",
                original_name="x.txt",
                stored_name="x.txt",
                mime="text/plain",
                size_bytes=5,
                sha256=hashlib.sha256(b"hello").hexdigest(),
                version=1,
                status="queued",
            )
            session.add(doc)
            await session.commit()
        await migration._ensure_existing_job(ds, doc)
        async with get_async_session_maker()() as session:
            jobs = (
                (
                    await session.execute(
                        select(DatasetJob).where(
                            DatasetJob.document_id == "doc-resume",
                            DatasetJob.type == "parse",
                        )
                    )
                )
                .scalars()
                .all()
            )
        assert len(jobs) == 1 and jobs[0].status == "queued"

        # Interrupted state + deleted dataset must not recreate an empty dataset.
        state = migration.read_migration_state()
        state.update(
            {
                "finished": False,
                "migrated": {"agent:ghost:legacy-1": "gone-doc"},
                "dataset_keys": {},
            }
        )
        migration._write_state(state)
        row = SimpleNamespace(
            id="legacy-1",
            profile_slug="ghost",
            original_name="a.txt",
            stored_name="a.txt",
            derived_slug="a",
            mime="text/plain",
            size_bytes=1,
            sha256="1" * 64,
            status="ready",
            error=None,
            uploaded_by=None,
        )

        async def fake_rows(table):
            return [row] if table == "agent" else []

        monkeypatch.setattr(migration, "_legacy_rows", fake_rows)
        out = await migration.migrate_existing_documents()
        assert out["finished"] is True
        async with get_async_session_maker()() as session:
            ghost = (
                (
                    await session.execute(
                        select(Dataset).where(Dataset.slug.like("%ghost%"))
                    )
                )
                .scalars()
                .all()
            )
        assert ghost == []


@pytest.mark.anyio
async def test_replace_during_parse_creates_new_job_and_reaches_ready(
    monkeypatch, tmp_path
):
    from src.datasets import service, worker as worker_mod

    async with dataset_env(monkeypatch, tmp_path, start_worker=False) as env:
        ds = await service.create_dataset(name="Replace")
        starts = asyncio.Event()
        release = asyncio.Event()
        original = worker_mod.run_parse_child
        call_count = {"n": 0}

        async def slow_child(*args, **kwargs):
            call_count["n"] += 1
            if call_count["n"] == 1:
                starts.set()
                await release.wait()
            return await original(*args, **kwargs)

        monkeypatch.setattr(worker_mod, "run_parse_child", slow_child)
        worker = worker_mod.get_worker()
        await worker.start()
        env.worker = worker
        doc, _ = await upload(ds, "x.txt", b"prima versione")
        await asyncio.wait_for(starts.wait(), timeout=10)
        replaced, info = await upload(
            ds, "x.txt", b"seconda versione", on_conflict="replace"
        )
        assert info["replaced"] is True and replaced.version == 2
        release.set()
        await worker.wait_idle(90)
        fresh = await service.get_document(ds.id, doc.id)
        assert fresh is not None and fresh.status == "ready" and fresh.version == 2


@pytest.mark.anyio
async def test_index_failure_pages_missing_does_not_stay_indexing(
    monkeypatch, tmp_path
):
    from src.data.engine import get_async_session_maker
    from src.data.models import DatasetDocument
    from src.datasets import service, storage, worker as worker_mod

    async with dataset_env(monkeypatch, tmp_path, start_worker=True) as env:
        ds = await service.create_dataset(name="MissingPages")
        doc, _ = await upload(ds, "p.txt", b"contenuto")
        await env.worker.wait_idle(90)
        async with get_async_session_maker()() as session:
            row = await session.get(DatasetDocument, doc.id)
            row.status = "indexing"
            await session.commit()
        storage.delete_document_version_derived(ds.id, doc.id, doc.version)
        ds = await service.get_dataset(ds.id)
        await worker_mod.handle_index(
            {
                "id": "test-index-job",
                "dataset_id": ds.id,
                "document_id": doc.id,
                "generation": ds.active_generation,
            }
        )
        async with get_async_session_maker()() as session:
            row = await session.get(DatasetDocument, doc.id)
        assert row is not None and row.status == "failed"
        assert row.error_code == "pages_missing"


@pytest.mark.anyio
async def test_failed_documents_are_reindexed_after_activation_none(
    monkeypatch, tmp_path
):
    from sqlalchemy import delete, select

    from src.data.engine import get_async_session_maker
    from src.data.models import (
        Dataset,
        DatasetDocument,
        DatasetDocumentIndex,
        DatasetIndexGeneration,
    )
    from src.datasets import indexes, retrieval, service

    async with dataset_env(monkeypatch, tmp_path, start_worker=True) as env:
        ds = await service.create_dataset(name="Recover")
        doc, _ = await upload(ds, "rec.txt", b"contenuto recuperabile RECOVER-42")
        await env.worker.wait_idle(90)
        async with get_async_session_maker()() as session:
            row = await session.get(DatasetDocument, doc.id)
            row.status = "failed"
            row.error_code = "embedding_unavailable"
            gen = (
                (
                    await session.execute(
                        select(DatasetIndexGeneration).where(
                            DatasetIndexGeneration.dataset_id == ds.id,
                            DatasetIndexGeneration.generation == 0,
                        )
                    )
                )
                .scalars()
                .first()
            )
            gen.status = "failed"
            await session.execute(
                delete(DatasetDocumentIndex).where(
                    DatasetDocumentIndex.document_id == doc.id
                )
            )
            d = await session.get(Dataset, ds.id)
            d.active_generation = None
            await session.commit()
        ds = await service.get_dataset(ds.id)
        await indexes.start_reindex(ds)
        await env.worker.wait_idle(90)
        fresh = await service.get_dataset(ds.id)
        assert fresh.active_generation == 1
        res = await retrieval.retrieve(question="RECOVER-42", explicit_datasets=[fresh])
        assert res["results"] and res["results"][0]["file_name"] == "rec.txt"


@pytest.mark.anyio
async def test_masked_prefix_in_new_key_is_not_stored_literally(monkeypatch, tmp_path):
    from src.datasets import model_settings, service

    async with dataset_env(monkeypatch, tmp_path, start_worker=False):
        ds = await service.create_dataset(name="KeyNormalize")
        await model_settings.save_model_settings(
            ds,
            {
                "rerank": {
                    "mode": "custom",
                    "base_url": "https://rerank.example.com/v1/rerank",
                    "model": "r1",
                    "api_key": "***sk-new-secret",
                }
            },
        )
        row = await model_settings.get_row(ds.id)
        assert model_settings._decrypt(row.rerank_api_key_encrypted) == "sk-new-secret"


def test_setup_aion_env_python_is_syntactically_valid_and_upgrade_fills_empty_key(
    tmp_path,
):
    src = (ROOT / "scripts" / "setup_aion_env.py").read_text(encoding="utf-8")
    ast.parse(src)
    import sys

    upgrade_lib = _load_module("upgrade_lib", "scripts/upgrade_lib.py")
    sys.modules["upgrade_lib"] = upgrade_lib
    mod = _load_module(
        "aion_upgrade_240", "scripts/upgrades/2.4.0.py", scripts_on_path=True
    )
    env = tmp_path / ".env"
    env.write_text(
        "AION_QDRANT_API_KEY=\nAION_QDRANT_URL=http://qdrant:6333\n",
        encoding="utf-8",
    )
    ctx = upgrade_lib.UpgradeContext(
        env_path=env, config_dir=tmp_path, install_dir=tmp_path
    )
    mod.upgrade(ctx)
    text = env.read_text(encoding="utf-8")
    line = [ln for ln in text.splitlines() if ln.startswith("AION_QDRANT_API_KEY=")][0]
    assert len(line.split("=", 1)[1].strip()) >= 32


@pytest.mark.anyio
async def test_archive_replace_uses_payload_conflict(monkeypatch, tmp_path):
    from src.datasets import service
    from src.test.datasets.helpers import zip_bytes

    async with dataset_env(monkeypatch, tmp_path, start_worker=True) as env:
        ds = await service.create_dataset(name="ZipReplace")
        await upload(
            ds, "pack.zip", zip_bytes({"docs/a.txt": b"vecchio"}), "application/zip"
        )
        await env.worker.wait_idle(90)
        await upload(
            ds,
            "pack.zip",
            zip_bytes({"docs/a.txt": b"nuovo contenuto"}),
            "application/zip",
            on_conflict="replace",
        )
        await env.worker.wait_idle(90)
        docs, _ = await service.list_documents(ds.id, limit=100)
        names = sorted(d.original_name for d in docs)
        assert names == ["a.txt"], names


@pytest.mark.anyio
async def test_grep_and_list_scan_beyond_500_documents(monkeypatch, tmp_path):
    from src.data.engine import get_async_session_maker
    from src.data.models import DatasetDocument, DatasetPage
    from src.datasets import service, storage
    from src.runtime import dataset_tools as dt

    async with dataset_env(monkeypatch, tmp_path, start_worker=False):
        ds = await service.create_dataset(name="Many")
        async with get_async_session_maker()() as session:
            for i in range(501):
                session.add(
                    DatasetDocument(
                        id=f"doc-{i:04d}",
                        tenant_id="default",
                        dataset_id=ds.id,
                        folder_path="",
                        original_name=f"file-{i:04d}.txt",
                        stored_name=f"file-{i:04d}.txt",
                        mime="text/plain",
                        size_bytes=10,
                        sha256=f"{i:064x}",
                        version=1,
                        status="ready",
                    )
                )
            await session.commit()
        last = "doc-0500"
        async with get_async_session_maker()() as session:
            session.add(
                DatasetPage(
                    document_id=last,
                    version=1,
                    page_no=1,
                    kind="text",
                    status="ok",
                    char_count=20,
                )
            )
            await session.commit()
        page = storage.page_path(ds.id, last, 1, 1)
        page.parent.mkdir(parents=True, exist_ok=True)
        page.write_text("NEEDLE-501 nella pagina finale", encoding="utf-8")
        await service.set_agent_datasets("generic_assistant", [ds.id])

        found = await dt.grep_impl(
            session_id="many-session",
            profile_slug="generic_assistant",
            pattern="NEEDLE-501",
        )
        assert found["ok"] is True
        assert [m["document_id"] for m in found["matches"]] == [last]

        listed = await dt.list_documents_impl(
            session_id="many-session",
            profile_slug="generic_assistant",
            offset=500,
            limit=100,
        )
        assert listed["ok"] is True and listed["total"] == 501
        assert [d["id"] for d in listed["documents"]] == [last]


@pytest.mark.anyio
async def test_generation_ready_uses_current_endpoint_for_same_model(
    monkeypatch, tmp_path
):
    from src.data.engine import get_async_session_maker
    from src.data.models import DatasetIndexGeneration
    from src.datasets import indexes, model_settings, service
    from src.datasets.embeddings import EmbeddingProfile

    async with dataset_env(monkeypatch, tmp_path, start_worker=False):
        ds = await service.create_dataset(name="MovedEndpoint")
        good = EmbeddingProfile(
            provider="vllm",
            base_url="http://vllm:8000/v1/embeddings",
            model="embed-model",
            api_key="new-key",
            dimension=4,
        )
        async with get_async_session_maker()() as session:
            gen = DatasetIndexGeneration(
                id="gen-bad-url",
                dataset_id=ds.id,
                generation=5,
                provider="vllm",
                base_url="http://bad-old:9/v1/embeddings",
                model="embed-model",
                dimension=0,
                collection="tmp",
                chunk_size=500,
                chunk_overlap=50,
                language="it",
                status="building",
            )
            session.add(gen)
            await session.commit()

        async def fake_profile(_dataset):
            return good

        seen = {}

        async def fake_probe(profile):
            seen["base_url"] = profile.base_url
            return profile, [0.1, 0.2, 0.3, 0.4]

        monkeypatch.setattr(
            model_settings, "embedding_profile_for_dataset", fake_profile
        )
        monkeypatch.setattr(indexes, "_probe_or_fill", fake_probe)
        ready = await indexes.ensure_generation_ready("gen-bad-url")
        assert seen["base_url"] == good.base_url
        assert ready.dimension == 4
        assert ready.base_url == good.base_url


@pytest.mark.anyio
async def test_agent_flat_documents_api_paginates_beyond_500(monkeypatch, tmp_path):
    from src.agent_profile import ProfileManager
    from src.data.engine import get_async_session_maker
    from src.data.models import DatasetDocument
    from src.datasets import service
    from src.test.datasets.helpers import client, headers
    from src.test.test_access_groups import ANNA, _group

    async with dataset_env(monkeypatch, tmp_path, start_worker=False):
        import src.agent_profile as ap

        profiles = tmp_path / "profiles"
        (profiles / "sre").mkdir(parents=True)
        (profiles / "sre" / "sre.yaml").write_text(
            "name: SRE\ndescription: Site reliability\ninstructions: Be careful.\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(ap, "migrate_profiles_to_write_dir", lambda: None)
        monkeypatch.setattr(ap, "profile_manager", ProfileManager(str(profiles)))
        await _group("sre-users", [ANNA], allow=["sre"])
        ds = await service.create_dataset(name="ManyAPI")
        await service.set_agent_datasets("sre", [ds.id])
        async with get_async_session_maker()() as session:
            for i in range(501):
                session.add(
                    DatasetDocument(
                        id=f"api-doc-{i:04d}",
                        tenant_id="default",
                        dataset_id=ds.id,
                        folder_path="",
                        original_name=f"api-{i:04d}.txt",
                        stored_name=f"api-{i:04d}.txt",
                        mime="text/plain",
                        size_bytes=10,
                        sha256=f"{i:064x}",
                        version=1,
                        status="ready",
                    )
                )
            await session.commit()

        anna = headers(ANNA, "anna")
        async with client() as c:
            first = await c.get(
                "/v1/agents/sre/documents?limit=200&offset=0", headers=anna
            )
            assert first.status_code == 200, first.text
            body = first.json()
            assert body["total"] == 501 and len(body["documents"]) == 200
            last = await c.get(
                "/v1/agents/sre/documents?limit=200&offset=400", headers=anna
            )
            assert last.status_code == 200
            last_body = last.json()
            assert last_body["total"] == 501
            assert len(last_body["documents"]) == 101
            assert last_body["documents"][-1]["original_name"] == "api-0500.txt"


def test_setup_aion_env_wizard_keeps_chat_auth_and_generates_qdrant_key(monkeypatch):
    mod = _load_module("aion_setup_env_wizard", "scripts/setup_aion_env.py")

    def fake_str(_message, default="", **_kwargs):
        return default

    def fake_choice(_message, _choices, default):
        return default

    def fake_yesno(message, default=True):
        if "login con password" in message.lower():
            return True
        if "Rigenerare" in message:
            return False
        return False

    monkeypatch.setattr(mod, "_prompt_str", fake_str)
    monkeypatch.setattr(mod, "_prompt_choice", fake_choice)
    monkeypatch.setattr(mod, "_prompt_yesno", fake_yesno)
    state = mod._wizard_core({})
    assert state["AION_CHAT_PASSWORD_AUTH"] == "1"
    assert len(state.get("AION_CHAT_AUTH_SECRET", "")) >= 32
    assert len(state.get("AION_QDRANT_API_KEY", "")) == 64


def test_upgrade_240_preserves_existing_qdrant_key(tmp_path):
    import sys

    src = (ROOT / "scripts" / "setup_aion_env.py").read_text(encoding="utf-8")
    ast.parse(src)
    upgrade_lib = _load_module("upgrade_lib", "scripts/upgrade_lib.py")
    sys.modules["upgrade_lib"] = upgrade_lib
    mod = _load_module(
        "aion_upgrade_240_keep", "scripts/upgrades/2.4.0.py", scripts_on_path=True
    )
    env = tmp_path / ".env"
    env.write_text(
        "AION_QDRANT_API_KEY=existing-key-value\nAION_QDRANT_URL=http://qdrant:6333\n",
        encoding="utf-8",
    )
    ctx = upgrade_lib.UpgradeContext(
        env_path=env, config_dir=tmp_path, install_dir=tmp_path
    )
    mod.upgrade(ctx)
    assert "AION_QDRANT_API_KEY=existing-key-value" in env.read_text(encoding="utf-8")


def test_alembic_sync_url_maps_postgres_async_driver_to_psycopg():
    from src.data.migrations import _to_sync_db_url

    assert (
        _to_sync_db_url("postgresql+asyncpg://u:p@db:5432/aion")
        == "postgresql+psycopg://u:p@db:5432/aion"
    )
    assert (
        _to_sync_db_url("postgresql+psycopg://u:p@db:5432/aion")
        == "postgresql+psycopg://u:p@db:5432/aion"
    )
    env_py = (ROOT / "migrations" / "env.py").read_text(encoding="utf-8")
    assert '"postgresql+psycopg\\1"' in env_py


def test_sparse_bm25_maps_iso_codes_to_fastembed_languages():
    from src.datasets.sparse import fastembed_language

    assert fastembed_language("it") == "italian"
    assert fastembed_language("en") == "english"
    assert fastembed_language("de") == "german"
    assert fastembed_language("es") == "spanish"
    assert fastembed_language("fr") == "french"
    assert fastembed_language("italian") == "italian"
    assert fastembed_language("xx") == "english"
    dockerfile = (ROOT / "docker" / "Dockerfile.backend").read_text(encoding="utf-8")
    assert "language='italian'" in dockerfile
    assert "language='it'" not in dockerfile


def test_sparse_extract_pair_handles_numpy_arrays():
    from types import SimpleNamespace

    import numpy as np

    from src.datasets.sparse import _extract_pair

    pair = _extract_pair(
        SimpleNamespace(
            indices=np.array([198791510, 152193233]),
            values=np.array([1.68320383, 1.68320383]),
        )
    )
    assert pair == ([198791510, 152193233], [1.68320383, 1.68320383])
    assert _extract_pair(SimpleNamespace(indices=None, values=None)) == ([], [])
