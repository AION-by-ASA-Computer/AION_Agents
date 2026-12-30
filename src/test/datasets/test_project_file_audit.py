"""Project file API audit events after the dataset migration (plan §16).

``src/audit_chain/middleware.py`` maps the new ``upload_project_file`` /
``delete_project_file`` endpoints to the stable ``project.document_add`` /
``project.document_delete`` events (the old function names were removed).
"""

from __future__ import annotations

import pytest
from fastapi import APIRouter, FastAPI
from sqlalchemy import select

from src.test.test_access_groups import ANNA
from src.test.datasets.helpers import client, dataset_env, grant_projects, headers


def _audited_app() -> FastAPI:
    from src.api.v1 import projects
    from src.audit_chain.middleware import AuditChainMiddleware

    app = FastAPI()
    app.add_middleware(AuditChainMiddleware)
    v1 = APIRouter(prefix="/v1")
    v1.include_router(projects.router)
    app.include_router(v1)
    return app


@pytest.mark.anyio
async def test_project_file_upload_and_delete_emit_audit_events(monkeypatch, tmp_path):
    """Uploading/deleting a project file records project.document_add/delete."""
    from src.audit_chain import middleware
    from src.api.v1 import projects
    from src.data.engine import get_async_session_maker
    from src.data.models import AuditLog

    assert callable(getattr(projects, "upload_project_file"))
    assert callable(getattr(projects, "delete_project_file"))
    assert (
        middleware.CHAT_ACTIONS[("src.api.v1.projects", "upload_project_file")]
        == "project.document_add"
    )
    assert (
        middleware.CHAT_ACTIONS[("src.api.v1.projects", "delete_project_file")]
        == "project.document_delete"
    )
    assert ("src.api.v1.projects", "upload_document") not in middleware.CHAT_ACTIONS
    assert ("src.api.v1.projects", "delete_document") not in middleware.CHAT_ACTIONS

    async with dataset_env(monkeypatch, tmp_path, start_worker=True) as env:
        await grant_projects()
        anna = headers(ANNA, "anna")
        async with client(_audited_app()) as c:
            r = await c.post(
                "/v1/projects", json={"name": "Audit Project"}, headers=anna
            )
            assert r.status_code == 201, r.text
            r = await c.post(
                "/v1/projects/audit-project/files",
                files={"file": ("audit.txt", b"contenuto audit", "text/plain")},
                headers=anna,
            )
            assert r.status_code == 201, r.text
            doc_id = r.json()["id"]
            await env.worker.wait_idle(60)
            r = await c.delete(
                f"/v1/projects/audit-project/files/{doc_id}", headers=anna
            )
            assert r.status_code == 200

    async with get_async_session_maker()() as session:
        rows = (
            (await session.execute(select(AuditLog).order_by(AuditLog.seq)))
            .scalars()
            .all()
        )
    ops = [r.operation for r in rows]
    assert "project.document_add" in ops
    assert "project.document_delete" in ops
    added = next(r for r in rows if r.operation == "project.document_add")
    assert added.resource_id == "audit-project"
    assert added.payload and "audit-project" in added.payload
