"""Legacy agent/project documents migration (plan §18)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from src.test.datasets.helpers import dataset_env, pdf_bytes


@pytest.mark.anyio
async def test_legacy_migration_idempotent_reuses_pages_and_reports_missing(
    monkeypatch, tmp_path
):
    """Migrates agent + project legacy rows, reuses PDF pages (no new OCR),
    parses other formats, reports missing originals and is idempotent on a
    second run (interrupted runs resume from saved state)."""
    import src.agent_profile as ap
    from src.agent_profile import ProfileManager
    from src.data.engine import get_async_session_maker
    from src.data.models import AgentDocument, DatasetDocument, ProjectDocument
    from src.datasets import retrieval, service
    from src.datasets.migration import migrate_existing_documents, migration_status
    from src.projects import service as project_service

    async with dataset_env(monkeypatch, tmp_path, start_worker=False) as env:
        profiles = tmp_path / "profiles"
        (profiles / "sre" / "docs").mkdir(parents=True)
        (profiles / "sre" / "sre.yaml").write_text(
            "name: SRE\ninstructions: x\n", encoding="utf-8"
        )
        monkeypatch.setattr(ap, "migrate_profiles_to_write_dir", lambda: None)
        monkeypatch.setattr(ap, "profile_manager", ProfileManager(str(profiles)))

        pdf = pdf_bytes(2)
        agent_orig = profiles / "sre" / "docs" / "manuale.pdf"
        agent_orig.write_bytes(pdf)
        agent_pages = profiles / "sre" / "derived" / "docs" / "manuale" / "pages"
        agent_pages.mkdir(parents=True)
        (agent_pages / "p0001.txt").write_text(
            "Pagina uno manuale ferie.", encoding="utf-8"
        )
        (agent_pages / "p0002.txt").write_text(
            "Pagina due manuale ferie.", encoding="utf-8"
        )
        async with get_async_session_maker()() as session:
            session.add(
                AgentDocument(
                    profile_slug="sre",
                    original_name="Manuale.pdf",
                    stored_name="manuale.pdf",
                    derived_slug="manuale",
                    mime="application/pdf",
                    size_bytes=len(pdf),
                    sha256=hashlib.sha256(pdf).hexdigest(),
                    status="ready",
                    page_count=2,
                )
            )
            # A second legacy agent doc whose original is missing on disk.
            session.add(
                AgentDocument(
                    profile_slug="sre",
                    original_name="perso.pdf",
                    stored_name="perso.pdf",
                    derived_slug="perso",
                    size_bytes=10,
                    sha256="0" * 64,
                    status="ready",
                    page_count=1,
                )
            )
            await session.commit()

        project = await project_service.create_project(
            name="Legacy Project", owner_user_id="row-anna"
        )
        ctx = env.tmp_path / "data" / "projects" / project.slug / "context"
        (ctx / "docs").mkdir(parents=True, exist_ok=True)
        (ctx / "docs" / "nota.txt").write_bytes(
            b"Nota di progetto migrata: regola DELTA."
        )
        async with get_async_session_maker()() as session:
            session.add(
                ProjectDocument(
                    project_id=project.id,
                    original_name="nota.txt",
                    stored_name="nota.txt",
                    derived_slug="nota",
                    mime="text/plain",
                    size_bytes=len(b"Nota di progetto migrata: regola DELTA."),
                    sha256=hashlib.sha256(
                        b"Nota di progetto migrata: regola DELTA."
                    ).hexdigest(),
                    status="ready",
                    page_count=1,
                )
            )
            await session.commit()

        state1 = await migrate_existing_documents()
        assert state1["finished"] is True
        assert state1["documents_migrated"] == 2
        assert (
            state1["documents_failed"] >= 1 and state1["documents_missing_source"] >= 1
        )
        status = await migration_status()
        assert status["documents_migrated"] == 2

        # Agent has a library dataset linked to it; project has hidden dataset.
        linked = await service.list_agent_datasets("sre", "default")
        assert len(linked) == 1 and linked[0].name == "Documenti di sre"
        async with get_async_session_maker()() as session:
            agent_docs = list(
                (
                    await session.execute(
                        DatasetDocument.__table__.select().where(
                            DatasetDocument.dataset_id == linked[0].id
                        )
                    )
                ).mappings()
            )
        assert len(agent_docs) == 2
        # PDF pages were reused from the legacy extraction (no OCR/parse job).
        by_name = {d["original_name"]: d for d in agent_docs}
        assert by_name["Manuale.pdf"]["parser"] == "legacy_reuse"
        assert by_name["Manuale.pdf"]["page_count"] == 2
        assert by_name["perso.pdf"]["status"] == "failed"
        assert by_name["perso.pdf"]["error_code"] == "file_missing"
        pds = await service.dataset_for_project(project.id)
        assert pds is not None and pds.kind == "project"

        # Start the worker: reused PDF is indexed, project TXT is parsed fresh.
        worker = __import__("src.datasets.worker", fromlist=["get_worker"]).get_worker()
        await worker.start()
        env.worker = worker
        await worker.wait_idle(90)
        pdocs, _ = await service.list_documents(pds.id)
        assert len(pdocs) == 1 and pdocs[0].status == "ready"
        res = await retrieval.retrieve(question="DELTA", explicit_datasets=[pds])
        assert res["results"] and res["results"][0]["file_name"] == "nota.txt"
        res_agent = await retrieval.retrieve(question="ferie", explicit_datasets=linked)
        assert (
            res_agent["results"]
            and res_agent["results"][0]["file_name"] == "Manuale.pdf"
        )

        # Running the migration again does nothing new (idempotent/resumable).
        state2 = await migrate_existing_documents()
        assert state2["documents_migrated"] == 2
        assert state2["documents_failed"] == state1["documents_failed"]
        assert state2["documents_missing_source"] == state1["documents_missing_source"]
        async with get_async_session_maker()() as session:
            all_docs = list(
                (
                    await session.execute(
                        DatasetDocument.__table__.select().where(
                            DatasetDocument.dataset_id == linked[0].id
                        )
                    )
                ).mappings()
            )
        assert len(all_docs) == 2

        # The missing original shows up later (e.g. project folder moved back):
        # the next run migrates that document and clears it from the banner.
        found = pdf_bytes(1)
        (profiles / "sre" / "docs" / "perso.pdf").write_bytes(found)
        async with get_async_session_maker()() as session:
            row = (
                (
                    await session.execute(
                        AgentDocument.__table__.select().where(
                            AgentDocument.stored_name == "perso.pdf"
                        )
                    )
                )
                .mappings()
                .first()
            )
            legacy = await session.get(AgentDocument, row["id"])
            legacy.sha256 = hashlib.sha256(found).hexdigest()
            await session.commit()
        state3 = await migrate_existing_documents()
        assert (
            state3["documents_missing_source"] == state1["documents_missing_source"] - 1
        )
        assert not [e for e in state3["errors"] if e["code"] == "file_missing"]
