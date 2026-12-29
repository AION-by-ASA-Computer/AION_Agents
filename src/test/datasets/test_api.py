"""Admin datasets API, project files API, agent datasets API and audit (plan §15/§16)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlalchemy import select

from src.test.test_access_groups import ADMIN, ANNA, BRUNO
from src.test.datasets.helpers import (
    client,
    dataset_env,
    grant_projects,
    headers,
    pdf_bytes,
)


async def _audit_ops() -> list[str]:
    from src.data.engine import get_async_session_maker
    from src.data.models import AuditLog

    async with get_async_session_maker()() as session:
        rows = (
            (await session.execute(select(AuditLog).order_by(AuditLog.seq)))
            .scalars()
            .all()
        )
    return [r.operation for r in rows]


@pytest.mark.anyio
async def test_admin_dataset_lifecycle_api_and_audit(monkeypatch, tmp_path):
    """Create/list/patch dataset, upload/list/preview/search/download/delete,
    settings and audit events through the admin endpoints."""
    async with dataset_env(monkeypatch, tmp_path, start_worker=True) as env:
        boss = headers(ADMIN, "boss", ["admin"])
        async with client() as c:
            r = await c.post(
                "/admin/datasets",
                json={
                    "name": "Procedure HR",
                    "description": "Ferie e permessi",
                    "language": "it",
                },
                headers=boss,
            )
            assert r.status_code == 201, r.text
            ds = r.json()
            ds_id = ds["id"]
            assert ds["name"] == "Procedure HR" and ds["agents"] == []

            r = await c.post(
                f"/admin/datasets/{ds_id}/documents",
                files={"file": ("ferie.pdf", pdf_bytes(2), "application/pdf")},
                data={"folder_path": "HR/Policy"},
                headers=boss,
            )
            assert r.status_code == 201, r.text
            doc = r.json()
            assert (
                doc["original_name"] == "ferie.pdf"
                and doc["folder_path"] == "HR/Policy"
            )
            assert doc["status"] == "queued"
            await env.worker.wait_idle(60)

            r = await c.get(f"/admin/datasets/{ds_id}/documents", headers=boss)
            assert r.status_code == 200
            listed = r.json()
            assert listed["total"] == 1 and listed["usage"]["documents"] == 1
            d = listed["documents"][0]
            assert d["status"] == "ready" and d["page_count"] == 2

            r = await c.get(
                f"/admin/datasets/{ds_id}/documents/{doc['id']}/pages/2", headers=boss
            )
            assert r.status_code == 200 and "pagina 2" in r.json()["text"]

            r = await c.get(
                f"/admin/datasets/{ds_id}/documents/{doc['id']}/download", headers=boss
            )
            assert r.status_code == 200 and r.content.startswith(b"%PDF")

            r = await c.post(
                f"/admin/datasets/{ds_id}/search",
                json={"question": "ferie giorni", "queries": ["congedo"]},
                headers=boss,
            )
            assert r.status_code == 200, r.text
            s = r.json()
            assert s["results"] and s["results"][0]["file_name"] == "ferie.pdf"
            assert (
                "citation" not in s["results"][0]
            )  # tools add citation; search has metadata

            # Upload conflict: rename by default, replace with on_conflict=replace.
            r2 = await c.post(
                f"/admin/datasets/{ds_id}/documents",
                files={"file": ("ferie.pdf", pdf_bytes(1), "application/pdf")},
                data={"folder_path": "HR/Policy"},
                headers=boss,
            )
            assert (
                r2.status_code == 201 and r2.json()["original_name"] == "ferie (2).pdf"
            )
            r3 = await c.post(
                f"/admin/datasets/{ds_id}/documents",
                files={"file": ("ferie.pdf", pdf_bytes(1), "application/pdf")},
                data={"folder_path": "HR/Policy", "on_conflict": "replace"},
                headers=boss,
            )
            assert r3.status_code == 201
            assert r3.json()["id"] == doc["id"] and r3.json()["version"] == 2
            await env.worker.wait_idle(60)

            # Bulk delete and document deletion.
            r = await c.post(
                f"/admin/datasets/{ds_id}/documents/bulk",
                json={"action": "delete", "document_ids": [doc["id"]]},
                headers=boss,
            )
            assert r.status_code == 200 and doc["id"] in r.json()["done"]
            await env.worker.wait_idle(60)

            r = await c.get(f"/admin/datasets/{ds_id}", headers=boss)
            assert r.status_code == 200
            body = r.json()
            assert "generations" in body and body["limits"]["score_threshold"] == 0.30

            r = await c.get(f"/admin/datasets/{ds_id}/jobs", headers=boss)
            assert r.status_code == 200 and isinstance(r.json(), list)

            r = await c.post(f"/admin/datasets/{ds_id}/reindex", headers=boss)
            assert r.status_code == 200 and r.json()["status"] == "building"

            r = await c.patch(
                f"/admin/datasets/{ds_id}",
                json={"show_original_documents": False},
                headers=boss,
            )
            assert r.status_code == 200 and r.json()["show_original_documents"] is False
            r = await c.put(
                "/admin/dataset-settings",
                json={"score_threshold": 0.4, "results_top_k": 5},
                headers=boss,
            )
            assert r.status_code == 200 and r.json()["score_threshold"] == 0.4
            r = await c.get("/admin/dataset-settings", headers=boss)
            assert r.json()["results_top_k"] == 5

            r = await c.delete(f"/admin/datasets/{ds_id}", headers=boss)
            assert r.status_code == 200
            assert (
                await c.get(f"/admin/datasets/{ds_id}", headers=boss)
            ).status_code == 404
            await env.worker.wait_idle(60)

        ops = await _audit_ops()
        for expected in (
            "dataset.create",
            "dataset.document_add",
            "dataset.document_delete",
            "dataset.reindex",
            "dataset_settings.update",
            "dataset.delete",
        ):
            assert expected in ops, (expected, ops)


@pytest.mark.anyio
async def test_document_summary_folders_sorting_and_duplicates(monkeypatch, tmp_path):
    """Files tab summary/folder stats, server-side sorting/filtering pagination
    and duplicate/similar-file groups for the manual keep/discard dialog."""
    async with dataset_env(monkeypatch, tmp_path, start_worker=True) as env:
        boss = headers(ADMIN, "boss", ["admin"])
        async with client() as c:
            r = await c.post(
                "/admin/datasets", json={"name": "Duplicati"}, headers=boss
            )
            assert r.status_code == 201, r.text
            ds_id = r.json()["id"]
            uploads = [
                ("policy-ferie.txt", "HR", b"Policy ferie: 25 giorni annuali."),
                (
                    "policy-ferie-copia.txt",
                    "HR/old",
                    b"Policy ferie: 25 giorni annuali.",
                ),
                ("guida-vpn.txt", "IT", b"Guida VPN aziendale."),
                ("guida-vpn-nuova.txt", "IT", b"Guida VPN aggiornata."),
                ("altro.txt", "", b"Contenuto diverso."),
            ]
            for name, folder, payload in uploads:
                r = await c.post(
                    f"/admin/datasets/{ds_id}/documents",
                    files={"file": (name, payload, "text/plain")},
                    data={"folder_path": folder},
                    headers=boss,
                )
                assert r.status_code == 201, r.text
            await env.worker.wait_idle(90)

            r = await c.get(
                f"/admin/datasets/{ds_id}/documents",
                params={"limit": 2, "offset": 0, "sort": "name", "order": "asc"},
                headers=boss,
            )
            assert r.status_code == 200, r.text
            body = r.json()
            assert body["total"] == 5 and len(body["documents"]) == 2
            assert [d["original_name"] for d in body["documents"]] == [
                "altro.txt",
                "guida-vpn-nuova.txt",
            ]
            summary = body["summary"]
            assert summary["total"] == 5
            assert summary["indexed"] == 5
            assert summary["errors"] == 0
            assert summary["in_progress"] == 0
            folders = {f["path"]: (f["files"], f["bytes"]) for f in body["folders"]}
            assert folders["HR"] == (1, len(b"Policy ferie: 25 giorni annuali."))
            assert folders["HR/old"][0] == 1 and folders["IT"][0] == 2

            r = await c.get(
                f"/admin/datasets/{ds_id}/documents",
                params={"status": "ready", "limit": 50},
                headers=boss,
            )
            assert r.status_code == 200 and r.json()["total"] == 5
            r = await c.get(
                f"/admin/datasets/{ds_id}/documents",
                params={"status": "failed,partial", "limit": 50},
                headers=boss,
            )
            assert r.status_code == 200 and r.json()["total"] == 0
            r = await c.get(
                f"/admin/datasets/{ds_id}/documents",
                params={"folder": "IT", "limit": 50},
                headers=boss,
            )
            assert r.status_code == 200 and r.json()["total"] == 2

            r = await c.get(f"/admin/datasets/{ds_id}/duplicates", headers=boss)
            assert r.status_code == 200, r.text
            dup = r.json()
            assert dup["total_groups"] >= 2
            reasons = {g["reason"]: g for g in dup["groups"]}
            assert "same_content" in reasons and "similar" in reasons
            content_names = {
                m["original_name"] for m in reasons["same_content"]["members"]
            }
            assert content_names == {"policy-ferie.txt", "policy-ferie-copia.txt"}
            similar_names = {m["original_name"] for m in reasons["similar"]["members"]}
            assert (
                "guida-vpn.txt" in similar_names
                and "guida-vpn-nuova.txt" in similar_names
            )


@pytest.mark.anyio
async def test_project_maintainer_files_api(monkeypatch, tmp_path):
    """Hidden project dataset: maintainer uploads/retries/moves/deletes files,
    plain members only list/download/read pages; the project deletion purges it."""
    from src.datasets import service as ds_service
    from src.projects import service as project_service

    async with dataset_env(monkeypatch, tmp_path, start_worker=True) as env:
        await grant_projects()
        anna, bruno = headers(ANNA, "anna"), headers(BRUNO, "bruno")
        async with client() as c:
            r = await c.post("/v1/projects", json={"name": "Alpha"}, headers=anna)
            assert r.status_code == 201, r.text
            assert r.json()["can_manage_files"] is True
            # Extra maintainer user and plain member (Bruno).
            from src.test.test_access_groups import _group
            from src.data.engine import get_async_session_maker
            from src.data.models import User

            async with get_async_session_maker()() as session:
                session.add(
                    User(id="row-maint", tenant_id="default", identifier="maint")
                )
                await session.commit()
            await _group(
                "proj-feature", ["row-maint"], allow=["projects"], rt="chat_feature"
            )
            r = await c.post(
                "/v1/projects/alpha/members",
                json={"user_id": "row-maint", "role": "maintainer"},
                headers=anna,
            )
            assert r.status_code == 201, r.text
            assert r.json()["role"] == "maintainer"
            r = await c.post(
                "/v1/projects/alpha/members",
                json={"user_id": BRUNO, "role": "member"},
                headers=anna,
            )
            assert r.status_code == 201
            maint = headers("row-maint", "maint")

            # Members cannot upload; maintainer and owner can.
            r = await c.post(
                "/v1/projects/alpha/files",
                files={"file": ("x.txt", b"segreto", "text/plain")},
                headers=bruno,
            )
            assert r.status_code == 403
            r = await c.post(
                "/v1/projects/alpha/files",
                files={"file": ("contratto.pdf", pdf_bytes(2), "application/pdf")},
                data={"folder_path": "Legale"},
                headers=maint,
            )
            assert r.status_code == 201, r.text
            doc = r.json()
            await env.worker.wait_idle(60)

            r = await c.get("/v1/projects/alpha/files", headers=bruno)
            assert r.status_code == 200
            files = r.json()
            assert files["total"] == 1 and files["can_manage_files"] is False
            assert files["files"][0]["status"] == "ready"

            r = await c.get(
                f"/v1/projects/alpha/files/{doc['id']}/pages/2", headers=bruno
            )
            assert r.status_code == 200 and "pagina 2" in r.json()["text"]
            r = await c.get(
                f"/v1/projects/alpha/files/{doc['id']}/preview.pdf", headers=bruno
            )
            assert r.status_code == 200 and r.content.startswith(b"%PDF")
            assert r.headers.get("content-type", "").startswith("application/pdf")
            r = await c.get(
                f"/v1/projects/alpha/files/{doc['id']}/pages", headers=bruno
            )
            assert r.status_code == 200 and len(r.json()["pages"]) == 2
            r = await c.get(
                f"/v1/projects/alpha/files/{doc['id']}/download", headers=bruno
            )
            assert r.status_code == 200 and r.content.startswith(b"%PDF")

            # Old documents endpoints are gone (plan §15.2).
            assert (
                await c.get("/v1/projects/alpha/documents", headers=anna)
            ).status_code == 404

            # Move/rename by maintainer; member refused.
            r = await c.patch(
                f"/v1/projects/alpha/files/{doc['id']}",
                json={"folder_path": "HR", "original_name": "manuale.pdf"},
                headers=bruno,
            )
            assert r.status_code == 403
            r = await c.patch(
                f"/v1/projects/alpha/files/{doc['id']}",
                json={"folder_path": "HR", "original_name": "manuale.pdf"},
                headers=maint,
            )
            assert r.status_code == 200
            assert (
                r.json()["folder_path"] == "HR"
                and r.json()["original_name"] == "manuale.pdf"
            )
            await env.worker.wait_idle(60)

            # Project count reflects the hidden dataset; admin list hides it.
            detail = (await c.get("/v1/projects/alpha", headers=bruno)).json()
            assert detail["documents_count"] == 1
            assert detail["can_manage_files"] is False
            boss = headers(ADMIN, "boss", ["admin"])
            listed = (await c.get("/admin/datasets", headers=boss)).json()
            assert all(d["kind"] == "library" for d in listed)

            # Delete project removes dataset files + rows.
            hidden = await ds_service.dataset_for_project(1)
            assert hidden is not None
            r = await c.delete("/v1/projects/alpha", headers=anna)
            assert r.status_code == 200
            assert await ds_service.dataset_for_project(1) is None
            assert await ds_service.get_dataset(hidden.id, include_deleted=True) is None


@pytest.mark.anyio
async def test_agent_datasets_api_and_download_flag(monkeypatch, tmp_path):
    """Read-only agent datasets: allowed users list/download; users_can_download
    false disables download; denied users get 404."""
    from src.agent_profile import ProfileManager
    from src.datasets import service as ds_service
    from src.test.test_access_groups import _group

    async with dataset_env(monkeypatch, tmp_path, start_worker=True) as env:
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

        boss = headers(ADMIN, "boss", ["admin"])
        async with client() as c:
            ds = (
                await c.post("/admin/datasets", json={"name": "Runbook"}, headers=boss)
            ).json()
            r = await c.post(
                f"/admin/datasets/{ds['id']}/documents",
                files={
                    "file": ("vpn.txt", b"VPN aziendale: usa il client.", "text/plain")
                },
                headers=boss,
            )
            assert r.status_code == 201
            doc = r.json()
            await env.worker.wait_idle(60)
            r = await c.put(
                "/admin/profiles/sre/datasets",
                json={"dataset_ids": [ds["id"]]},
                headers=boss,
            )
            assert r.status_code == 200 and r.json()["dataset_ids"] == [ds["id"]]

        anna, bruno = headers(ANNA, "anna"), headers(BRUNO, "bruno")
        async with client() as c:
            r = await c.get("/v1/agents/sre/datasets", headers=anna)
            assert r.status_code == 200
            assert r.json()["datasets"][0]["id"] == ds["id"]
            assert r.json()["datasets"][0]["show_original_documents"] is True
            r = await c.get("/v1/agents/sre/documents", headers=anna)
            assert r.status_code == 200 and r.json()["total"] == 1
            assert r.json()["documents"][0]["show_original_documents"] is True
            r = await c.get(f"/v1/agents/sre/documents/{doc['id']}", headers=anna)
            assert r.status_code == 200 and r.json()["original_name"] == "vpn.txt"
            assert r.json()["show_original_documents"] is True
            r = await c.get(f"/v1/agents/sre/documents/{doc['id']}/pages", headers=anna)
            assert r.status_code == 200 and len(r.json()["pages"]) == 1
            r = await c.get(
                f"/v1/agents/sre/documents/{doc['id']}/pages/1", headers=anna
            )
            assert r.status_code == 200 and "VPN" in r.json()["text"]
            # Text files have no PDF preview: the UI falls back to extracted text.
            r = await c.get(
                f"/v1/agents/sre/documents/{doc['id']}/preview.pdf", headers=anna
            )
            assert r.status_code == 404
            assert r.json()["detail"]["code"] == "preview_unavailable"
            # Dataset visibility flag: original preview is refused, page text stays readable.
            await ds_service.update_dataset(
                ds["id"], {"show_original_documents": False}
            )
            r = await c.get(
                f"/v1/agents/sre/documents/{doc['id']}/preview.pdf", headers=anna
            )
            assert r.status_code == 403
            assert r.json()["detail"]["code"] == "original_documents_disabled"
            r = await c.get(
                f"/v1/agents/sre/documents/{doc['id']}/pages/1", headers=anna
            )
            assert r.status_code == 200 and "VPN" in r.json()["text"]
            await ds_service.update_dataset(ds["id"], {"show_original_documents": True})
            r = await c.get(
                f"/v1/agents/sre/documents/{doc['id']}/download", headers=anna
            )
            assert r.status_code == 200 and b"VPN" in r.content
            assert (
                await c.get("/v1/agents/sre/datasets", headers=bruno)
            ).status_code == 404
            # Disable downloads for the dataset.
            await ds_service.update_dataset(ds["id"], {"users_can_download": False})
            r = await c.get(
                f"/v1/agents/sre/documents/{doc['id']}/download", headers=anna
            )
            assert r.status_code == 403
            assert r.json()["detail"]["code"] == "document_download_disabled"
