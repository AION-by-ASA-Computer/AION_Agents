"""Shared fixtures/helpers for the dataset test suite (plan §22).

Each helper builds an isolated SQLite DB (via ``test_access_groups._setup``),
a temporary ``AION_DATA_DIR``, an in-memory Qdrant (``AION_QDRANT_URL=:memory:``)
and forces the built-in embedding model (unless a test overrides it), so no
external service or the developer's ``.env`` can influence the result.
"""

from __future__ import annotations

import io
import json
import zipfile
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.test.test_access_groups import ADMIN, ANNA, BRUNO, _group, _setup

CLEAR_ENV_KEYS = (
    "AION_EMBEDDING_URL",
    "AION_EMBEDDING_MODEL",
    "AION_EMBEDDINGS_API_KEY",
    "AION_RERANK_BASE_URL",
    "AION_RERANK_MODEL",
    "AION_RERANK_API_KEY",
    "AION_OCR_BASE_URL",
    "AION_OCR_API_KEY",
    "AION_OCR_MODEL",
    "AION_STT_BASE_URL",
    "AION_STT_API_KEY",
    "AION_STT_LOCAL_MODEL_DIR",
)


@dataclass
class DatasetEnv:
    tmp_path: Path
    data_dir: Path
    worker: Any = None


@asynccontextmanager
async def dataset_env(monkeypatch, tmp_path: Path, *, start_worker: bool = False):
    """Isolated DB/data/Qdrant environment; optionally starts the worker."""
    from src import session_workspace as sw
    from src.access.principal import clear_principal_cache
    from src.datasets import vector_store, worker as worker_mod

    await _setup(monkeypatch, tmp_path)
    data_dir = tmp_path / "data"
    monkeypatch.setenv("AION_DATA_DIR", str(data_dir))
    monkeypatch.setenv("AION_DATASETS_ENABLED", "1")
    monkeypatch.setenv("AION_QDRANT_URL", ":memory:")
    monkeypatch.delenv("AION_QDRANT_API_KEY", raising=False)
    monkeypatch.setenv("AION_EMBEDDINGS_PROVIDER", "builtin")
    for key in CLEAR_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("AION_CHAT_PASSWORD_AUTH", "1")
    monkeypatch.setenv("AION_CHAT_AUTH_SECRET", "s" * 40)
    monkeypatch.setenv("AION_ADMIN_PASSWORD_AUTH", "1")
    monkeypatch.setenv("AION_DATASET_PARSE_TIMEOUT_SEC", "60")
    monkeypatch.setenv("AION_DATASET_ARCHIVE_TIMEOUT_SEC", "60")
    clear_principal_cache()
    sw.clear_session_bindings()
    await vector_store.reset_client()
    worker_mod._worker = None
    w = None
    if start_worker:
        w = worker_mod.get_worker()
        await w.start()
    try:
        yield DatasetEnv(tmp_path=tmp_path, data_dir=data_dir, worker=w)
    finally:
        if w is not None:
            await w.stop()
        worker_mod._worker = None
        await vector_store.reset_client()
        sw.clear_session_bindings()
        clear_principal_cache()


def headers(row_id: str, ident: str, roles=()) -> Dict[str, str]:
    from src.api.auth_login import issue_chat_token

    token = issue_chat_token(
        user_row_id=row_id, user_identifier=ident, roles=list(roles)
    )
    return {"Authorization": f"Bearer {token}"}


async def grant_projects(users=(ANNA, BRUNO)):
    await _group(
        "datasets-projects-users",
        list(users),
        allow=["projects"],
        rt="chat_feature",
    )


def pdf_bytes(pages: int = 2, *, text: bool = True) -> bytes:
    import pymupdf

    doc = pymupdf.open()
    for i in range(pages):
        page = doc.new_page()
        if text:
            page.insert_text(
                (72, 72),
                f"Contratto pagina {i + 1}: ferie 25 giorni, penale {i + 5} per cento.",
            )
        else:
            # Full-page image: classified as scanned, needs OCR.
            from PIL import Image

            buf = io.BytesIO()
            Image.new("RGB", (200, 260), "white").save(buf, format="PNG")
            page.insert_image(page.rect, stream=buf.getvalue())
    data = doc.tobytes()
    doc.close()
    return data


def docx_bytes() -> bytes:
    import docx

    d = docx.Document()
    d.add_paragraph("Capitolato tecnico")
    table = d.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text = "Voce"
    table.rows[0].cells[1].text = "Importo 900"
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def xlsx_bytes() -> bytes:
    import openpyxl

    wb = openpyxl.Workbook()
    wb.active.title = "Costi"
    wb.active.append(["Voce", "Euro"])
    wb.active.append(["Licenze", 450])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def pptx_bytes() -> bytes:
    """Small but structurally valid PPTX (two slides) for LibreOffice."""
    p_ns = "http://schemas.openxmlformats.org/presentationml/2006/main"
    a_ns = "http://schemas.openxmlformats.org/drawingml/2006/main"
    r_ns = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"

    def slide(text: str) -> str:
        return (
            f'<p:sld xmlns:p="{p_ns}" xmlns:a="{a_ns}" xmlns:r="{r_ns}">'
            "<p:cSld><p:spTree>"
            '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
            "<p:grpSpPr/>"
            '<p:sp><p:nvSpPr><p:cNvPr id="2" name="TextBox 1"/><p:cNvSpPr txBox="1"/><p:nvPr/></p:nvSpPr>'
            '<p:spPr><a:xfrm><a:off x="100000" y="100000"/><a:ext cx="5000000" cy="1000000"/></a:xfrm>'
            '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr>'
            f"<p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r><a:t>{text}</a:t></a:r></a:p></p:txBody></p:sp>"
            "</p:spTree></p:cSld></p:sld>"
        )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>'
            '<Override PartName="/ppt/slides/slide1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>'
            '<Override PartName="/ppt/slides/slide2.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>'
            "</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="ppt/presentation.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "ppt/presentation.xml",
            f'<p:presentation xmlns:p="{p_ns}" xmlns:r="{r_ns}">'
            '<p:sldIdLst><p:sldId id="256" r:id="rId1"/><p:sldId id="257" r:id="rId2"/></p:sldIdLst>'
            '<p:sldSz cx="9144000" cy="6858000"/><p:notesSz cx="6858000" cy="9144000"/>'
            "</p:presentation>",
        )
        zf.writestr(
            "ppt/_rels/presentation.xml.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide1.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide2.xml"/>'
            "</Relationships>",
        )
        zf.writestr("ppt/slides/slide1.xml", slide("Kick-off"))
        zf.writestr("ppt/slides/slide2.xml", slide("Roadmap Q2"))
    return buf.getvalue()


def zip_bytes(entries: Dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


async def upload(dataset, name: str, data: bytes, mime: str = "", **kwargs):
    from src.datasets import service

    return await service.upload_document(
        dataset,
        filename=name,
        chunks=[data],
        mime=mime or None,
        uploaded_by="row-anna",
        **kwargs,
    )


def make_app():
    """Mini FastAPI app with the admin dataset API + project/agent v1 APIs."""
    from fastapi import APIRouter, Depends, FastAPI

    from src.api.admin_datasets import router as admin_datasets_router
    from src.api.settings_api import router as settings_router
    from src.api.auth_login import require_admin_role
    from src.api.v1 import agent_datasets, projects

    app = FastAPI()
    admin = APIRouter(prefix="/admin", dependencies=[Depends(require_admin_role)])
    admin.include_router(admin_datasets_router)
    admin.include_router(settings_router)
    app.include_router(admin)
    v1 = APIRouter(prefix="/v1")
    v1.include_router(projects.router)
    v1.include_router(agent_datasets.router)
    app.include_router(v1)
    return app


def client(app=None):
    import httpx

    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app or make_app()), base_url="http://t"
    )
