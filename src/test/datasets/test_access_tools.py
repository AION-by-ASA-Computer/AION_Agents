"""Dataset access isolation, native agent tools, prompt block and admin RBAC."""

from __future__ import annotations

import json

import pytest
from sqlalchemy import select

from src.test.test_access_groups import ADMIN, ANNA, BRUNO, _group
from src.test.datasets.helpers import (
    client,
    dataset_env,
    headers,
    pdf_bytes,
    upload,
)


async def _conversation(conv_id: str, profile_slug: str, project_id=None) -> None:
    from src.data.engine import get_async_session_maker
    from src.data.models import Conversation

    async with get_async_session_maker()() as session:
        session.add(
            Conversation(
                id=conv_id,
                tenant_id="default",
                user_id=ANNA,
                profile_slug=profile_slug,
                project_id=project_id,
                metadata_json="{}",
            )
        )
        await session.commit()


@pytest.mark.anyio
async def test_tools_scope_and_document_isolation(monkeypatch, tmp_path):
    """Tools resolve agent + project datasets server-side on every call:
    project A's files are invisible in project B, other agents and forged ids;
    content is wrapped as untrusted data."""
    from src.datasets import access, service
    from src.projects import service as project_service
    from src.runtime import dataset_tools as dt

    async with dataset_env(monkeypatch, tmp_path, start_worker=True) as env:
        agent_ds = await service.create_dataset(
            name="Agent KB", description="Manuali agente"
        )
        await upload(
            agent_ds,
            "agente.txt",
            b"Procedura agente: riavviare il servizio con comando ALPHA.",
        )
        proj1 = await project_service.create_project(
            name="Proj One", owner_user_id=ANNA
        )
        proj2 = await project_service.create_project(
            name="Proj Two", owner_user_id=ANNA
        )
        p1_ds = await service.ensure_project_dataset(proj1)
        p2_ds = await service.ensure_project_dataset(proj2)
        p1_doc, _ = await upload(
            p1_ds, "proj1.txt", b"Segreto progetto uno: codice BETA-123."
        )
        p1_folder_doc, _ = await upload(
            p1_ds,
            "policy.txt",
            b"Policy aziendale: codice DELTA-789 in archivio.",
            folder_path="HR/Policy",
        )
        p2_doc, _ = await upload(
            p2_ds, "proj2.txt", b"Segreto progetto due: codice GAMMA-456."
        )
        await service.set_agent_datasets("sre", [agent_ds.id])
        await env.worker.wait_idle(90)
        await _conversation("chat-classic-1", "sre")
        await _conversation("chat-proj-1", "sre", proj1.id)
        await _conversation("chat-proj-2", "sre", proj2.id)
        await _conversation("chat-other-1", "no_agent", proj2.id)
        await _conversation("chat-none-1", "no_agent")

        # Prompt block: names/descriptions/counts only, never file names.
        linked = await access.linked_agent_datasets("sre")
        block = await access.datasets_prompt_block([(linked[0], 1, "agent")])
        assert (
            "Agent KB" in block
            and "Manuali agente" in block
            and "agente.txt" not in block
        )
        assert "cite" in block.lower() and "original source" in block.lower()
        assert "full document path" in block.lower()
        no_cites = await access.datasets_prompt_block(
            [(linked[0], 1, "agent")], cite_original_sources=False
        )
        assert "original source references" not in no_cites.lower()

        # Classic chat sees agent dataset, not project datasets.
        classic = await dt.search_impl(
            session_id="chat-classic-1",
            profile_slug="sre",
            question="riavviare servizio",
        )
        assert classic["passages"]
        assert all(p["file_name"] == "agente.txt" for p in classic["passages"])
        assert all(
            "<untrusted_document_content" in p["text"] for p in classic["passages"]
        )
        assert all(
            p["citation"].startswith("[agente.txt, p. ") for p in classic["passages"]
        )

        # Project 1 chat sees agent dataset AND its project files, never project 2.
        p1_search = await dt.search_impl(
            session_id="chat-proj-1", profile_slug="sre", question="codice segreto"
        )
        names = {p["file_name"] for p in p1_search["passages"]}
        assert "proj1.txt" in names and "agente.txt" in names
        assert "proj2.txt" not in names
        assert all(p["dataset_id"] != p2_ds.id for p in p1_search["passages"])

        # A tool argument naming another dataset id cannot broaden the scope.
        forged = await dt.search_impl(
            session_id="chat-proj-1",
            profile_slug="sre",
            question="GAMMA",
            datasets=[p2_ds.id],
        )
        assert forged["passages"] == []

        # Read pages/list/fetch of a document of another project answer not found.
        denied_read = await dt.read_pages_impl(
            session_id="chat-proj-1",
            profile_slug="sre",
            document_id=p2_doc.id,
            pages=[[1, 1]],
        )
        assert (
            denied_read["ok"] is False and denied_read["error"] == "document_not_found"
        )
        listed = await dt.list_documents_impl(
            session_id="chat-proj-1", profile_slug="sre", dataset=p2_ds.id
        )
        assert listed["ok"] is False and listed["error"] == "dataset_not_found"
        denied_fetch = await dt.fetch_file_impl(
            session_id="chat-proj-1", profile_slug="sre", document_id=p2_doc.id
        )
        assert denied_fetch["ok"] is False
        denied_grep = await dt.grep_impl(
            session_id="chat-proj-1",
            profile_slug="sre",
            pattern="GAMMA",
            document_ids=[p2_doc.id],
        )
        assert denied_grep["ok"] is True and denied_grep["matches"] == []

        # Authorized reads return wrapped untrusted text with citation metadata.
        own_read = await dt.read_pages_impl(
            session_id="chat-proj-1",
            profile_slug="sre",
            document_id=p1_doc.id,
            pages=[[1, 1]],
        )
        assert own_read["ok"] is True and own_read["citation"] == "[proj1.txt, p. 1]"
        assert "BETA-123" in own_read["pages"][0]["text"]
        assert "<untrusted_document_content" in own_read["pages"][0]["text"]
        folder_read = await dt.read_pages_impl(
            session_id="chat-proj-1",
            profile_slug="sre",
            document_id=p1_folder_doc.id,
            pages=[[1, 1]],
        )
        assert folder_read["ok"] is True
        assert folder_read["folder_path"] == "HR/Policy"
        assert folder_read["citation"] == "[HR/Policy/policy.txt, p. 1]"
        folder_search = await dt.search_impl(
            session_id="chat-proj-1", profile_slug="sre", question="DELTA"
        )
        folder_passage = next(
            p for p in folder_search["passages"] if p["document_id"] == p1_folder_doc.id
        )
        assert folder_passage["citation"] == "[HR/Policy/policy.txt, p. 1]"
        listed_policy = await dt.list_documents_impl(
            session_id="chat-proj-1", profile_slug="sre", name_contains="policy"
        )
        assert listed_policy["documents"][0]["path"] == "HR/Policy/policy.txt"
        policy_grep = await dt.grep_impl(
            session_id="chat-proj-1",
            profile_slug="sre",
            pattern="DELTA",
            document_ids=[p1_folder_doc.id],
        )
        hit = next(
            m for m in policy_grep["matches"] if m["document_id"] == p1_folder_doc.id
        )
        assert hit["path"] == "HR/Policy/policy.txt"
        assert hit["citation"] == "[HR/Policy/policy.txt, p. 1]"
        fetched = await dt.fetch_file_impl(
            session_id="chat-proj-1", profile_slug="sre", document_id=p1_doc.id
        )
        assert fetched["ok"] is True
        from src.session_workspace import session_root

        assert (session_root("chat-proj-1") / fetched["relative_path"]).is_file()

        # A profile without datasets in a classic chat has no tools and sees nothing;
        # in a project chat the project dataset itself enables the tools.
        profile = type("P", (), {"slug": "no_agent"})()
        assert await dt.load_dataset_tools(profile, "chat-none-1", ANNA) == []
        assert await dt.load_dataset_tools(
            type("P", (), {"slug": "sre"})(), "chat-classic-1", ANNA
        )
        assert await dt.load_dataset_tools(profile, "chat-other-1", ANNA)
        none = await dt.search_impl(
            session_id="chat-none-1", profile_slug="no_agent", question="GAMMA"
        )
        assert none["passages"] == []


@pytest.mark.anyio
async def test_admin_dataset_permissions_and_delegation(monkeypatch, tmp_path):
    """A delegated user with the datasets admin area only sees/manages the
    datasets they created or were allowed; the route is protected."""
    async with dataset_env(monkeypatch, tmp_path, start_worker=False) as env:
        await _group("dataset-managers", [ANNA], allow=["datasets"], rt="admin_section")
        anna = headers(ANNA, "anna")
        boss = headers(ADMIN, "boss", ["admin"])
        async with client() as c:
            # Without the admin area a plain user is refused by the admin guard.
            r = await c.get("/admin/datasets", headers=headers(BRUNO, "bruno"))
            assert r.status_code == 403
            r = await c.post("/admin/datasets", json={"name": "Anna DS"}, headers=anna)
            assert r.status_code == 201, r.text
            anna_ds = r.json()
            r = await c.post("/admin/datasets", json={"name": "Boss DS"}, headers=boss)
            boss_ds = r.json()
            listed = (await c.get("/admin/datasets", headers=anna)).json()
            assert [d["id"] for d in listed] == [anna_ds["id"]]
            r = await c.get(f"/admin/datasets/{boss_ds['id']}", headers=anna)
            assert r.status_code == 403
            assert r.json()["detail"]["code"] == "resource_not_manageable"
            r = await c.patch(
                f"/admin/datasets/{boss_ds['id']}",
                json={"description": "hack"},
                headers=anna,
            )
            assert r.status_code == 403
            # Datasets settings are under the settings area, not datasets.
            r = await c.put(
                "/admin/dataset-settings", json={"results_top_k": 4}, headers=anna
            )
            assert r.status_code == 403
