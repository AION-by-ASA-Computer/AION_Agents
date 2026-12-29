"""Third review fixes: real conversions, migration resilience, ZIP rollback, SSRF."""

from __future__ import annotations

import hashlib
import http.server
import socket
import socketserver
import subprocess
import tempfile
import threading
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.test.datasets.helpers import (
    dataset_env,
    docx_bytes,
    upload,
    xlsx_bytes,
    zip_bytes,
)

ROOT = Path(__file__).resolve().parents[3]


def _has_soffice() -> bool:
    import shutil

    return bool(
        shutil.which("soffice")
        or Path("/Applications/LibreOffice.app/Contents/MacOS/soffice").is_file()
    )


needs_soffice = pytest.mark.skipif(
    not _has_soffice(), reason="LibreOffice not installed"
)


def _soffice() -> str:
    import shutil

    return (
        shutil.which("soffice")
        or "/Applications/LibreOffice.app/Contents/MacOS/soffice"
    )


class _HTTPServer:
    """Tiny local HTTP server counting external resource fetches."""

    def __init__(self, body: bytes = b"x") -> None:
        self.hits: list[tuple[str, str]] = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                outer.hits.append(("GET", self.path))
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):  # noqa: N802
                outer.hits.append(("POST", self.path))
                length = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(length)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"ok": true}')

            def log_message(self, *_args):
                return

        self._server = socketserver.TCPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


def _docx_with_external_image(port: int) -> bytes:
    with zipfile.ZipFile(__import__("io").BytesIO(docx_bytes())) as zf:
        files = {n: zf.read(n) for n in zf.namelist()}
    rels = files["word/_rels/document.xml.rels"].decode("utf-8")
    new_rel = (
        '<Relationship Id="rIdExt" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" '
        f'Target="http://127.0.0.1:{port}/evil.png" TargetMode="External"/>'
    )
    files["word/_rels/document.xml.rels"] = rels.replace(
        "</Relationships>", new_rel + "</Relationships>"
    ).encode("utf-8")
    doc = files["word/document.xml"].decode("utf-8")
    drawing = (
        '<w:p xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing">'
        '<w:r><w:drawing><wp:inline distT="0" distB="0" distL="0" distR="0">'
        '<wp:extent cx="952500" cy="952500"/><wp:docPr id="99" name="Ext"/>'
        '<a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
        '<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
        '<pic:pic xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">'
        '<pic:nvPicPr><pic:cNvPr id="99" name="evil.png"/><pic:cNvPicPr/></pic:nvPicPr>'
        '<pic:blipFill><a:blip r:link="rIdExt"/>'
        "<a:stretch><a:fillRect/></a:stretch></pic:blipFill>"
        '<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="952500" cy="952500"/></a:xfrm>'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr>'
        "</pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>"
    )
    files["word/document.xml"] = doc.replace("</w:body>", drawing + "</w:body>").encode(
        "utf-8"
    )
    buf = __import__("io").BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for n, d in files.items():
            zf.writestr(n, d)
    return buf.getvalue()


@needs_soffice
def test_docx_with_external_link_converts_and_does_not_fetch(tmp_path):
    """The sanitized .rels keeps the default namespace (no ns0) and the
    conversion succeeds; external images are never fetched."""
    from src.datasets.parsers import office

    srv = _HTTPServer()
    try:
        src = tmp_path / "link.docx"
        src.write_bytes(_docx_with_external_image(srv.port))
        safe = office._sanitize_office_source(src, tmp_path / "work")
        with zipfile.ZipFile(safe) as zf:
            rels = zf.read("word/_rels/document.xml.rels").decode("utf-8")
        assert "ns0:" not in rels and "evil.png" not in rels
        outcome = office.parse(src, filename="link.docx")
        assert outcome.status == "ready", outcome.error_message
        assert any("Capitolato" in p.text for p in outcome.pages)
        assert srv.hits == []
    finally:
        srv.close()


@needs_soffice
def test_doc_binary_with_external_link_converts_without_fetching(tmp_path):
    """Legacy .doc (OLE binary) also must not fetch external resources."""
    from src.datasets.parsers import office

    srv = _HTTPServer()
    try:
        src = tmp_path / "link.docx"
        src.write_bytes(_docx_with_external_image(srv.port))
        out = tmp_path / "out"
        out.mkdir()
        profile = tmp_path / "profile"
        profile.mkdir()
        env = dict(__import__("os").environ)
        env["HOME"] = str(profile)
        proc = subprocess.run(
            [
                _soffice(),
                f"-env:UserInstallation={profile.as_uri()}",
                "--headless",
                "--norestore",
                "--nolockcheck",
                "--nodefault",
                "--nofirststartwizard",
                "--invisible",
                "--convert-to",
                "doc",
                "--outdir",
                str(out),
                str(src),
            ],
            capture_output=True,
            text=True,
            timeout=90,
            env=env,
        )
        assert proc.returncode == 0, proc.stderr
        doc_path = out / "link.doc"
        assert doc_path.is_file()
        srv.hits.clear()
        outcome = office.parse(doc_path, filename="link.doc")
        assert outcome.status == "ready", outcome.error_message
        assert srv.hits == []
    finally:
        srv.close()


@needs_soffice
def test_ods_external_links_are_sanitized_and_converted(tmp_path, monkeypatch):
    from src.datasets.parsers import office

    xlsx = tmp_path / "base.xlsx"
    xlsx.write_bytes(xlsx_bytes())
    out = tmp_path / "out"
    out.mkdir()
    profile = tmp_path / "profile"
    profile.mkdir()
    env = dict(__import__("os").environ)
    env["HOME"] = str(profile)
    proc = subprocess.run(
        [
            _soffice(),
            f"-env:UserInstallation={profile.as_uri()}",
            "--headless",
            "--norestore",
            "--convert-to",
            "ods",
            "--outdir",
            str(out),
            str(xlsx),
        ],
        capture_output=True,
        text=True,
        timeout=90,
        env=env,
    )
    assert proc.returncode == 0, proc.stderr
    base_ods = out / "base.ods"
    assert base_ods.is_file()
    srv = _HTTPServer()
    try:
        evil = tmp_path / "evil.ods"
        with zipfile.ZipFile(base_ods) as zin, zipfile.ZipFile(evil, "w") as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename == "content.xml":
                    text = data.decode("utf-8")
                    text = text.replace(
                        "<text:p>Voce</text:p>",
                        f'<text:a xlink:href="http://127.0.0.1:{srv.port}/evil">'
                        "<text:p>Voce</text:p></text:a>",
                        1,
                    )
                    data = text.encode("utf-8")
                zout.writestr(item, data)
        sanitized = office._sanitize_office_source(evil, tmp_path / "work")
        with zipfile.ZipFile(sanitized) as zf:
            content = zf.read("content.xml").decode("utf-8")
        assert "evil" not in content or str(srv.port) not in content
        assert "ns0:" not in content and "office:" in content
        from src.datasets.parsers.base import dispatch

        outcome = dispatch(evil, filename="evil.ods")
        assert outcome.status == "ready", outcome.error_message
        assert srv.hits == []
    finally:
        srv.close()


@needs_soffice
def test_docx_zip_bomb_is_rejected_before_reading(tmp_path, monkeypatch):
    from src.datasets import errors as E
    from src.datasets.parsers import office
    from src.datasets.parsers.base import ParseError

    monkeypatch.setenv("AION_DATASET_OFFICE_MAX_UNPACKED_MB", "1")
    src = tmp_path / "bomb.docx"
    big = b"A" * (2 * 1024 * 1024)
    with zipfile.ZipFile(src, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", "<w:document/>")
        zf.writestr("word/big.bin", big)
    started = time.monotonic()
    with pytest.raises(ParseError) as exc:
        office._sanitize_office_source(src, tmp_path / "work")
    assert exc.value.code in ("office_conversion_failed", E.ERR_ARCHIVE_LIMIT)
    assert time.monotonic() - started < 2.0


@pytest.mark.anyio
async def test_zip_replace_failure_restores_existing_documents(monkeypatch, tmp_path):
    from src.datasets import service, storage

    async with dataset_env(monkeypatch, tmp_path, start_worker=True) as env:
        ds = await service.create_dataset(name="ZipRollback")
        await upload(
            ds,
            "pack.zip",
            zip_bytes({"a.txt": b"vecchio a", "b.txt": b"vecchio b"}),
            "application/zip",
        )
        await env.worker.wait_idle(90)
        original = service.create_staged_document
        calls = {"n": 0}

        async def fail_second(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 2:
                raise RuntimeError("second entry failed")
            return await original(*args, **kwargs)

        monkeypatch.setattr(service, "create_staged_document", fail_second)
        await upload(
            ds,
            "pack.zip",
            zip_bytes({"a.txt": b"nuovo a", "b.txt": b"nuovo b"}),
            "application/zip",
            on_conflict="replace",
        )
        await env.worker.wait_idle(90)
        docs, _ = await service.list_documents(ds.id, limit=100)
        by_name = {d.original_name: d for d in docs if d.original_name != "pack.zip"}
        assert set(by_name) >= {"a.txt", "b.txt"}
        for name, old in (("a.txt", b"vecchio a"), ("b.txt", b"vecchio b")):
            doc = by_name[name]
            assert doc.version == 1 and doc.status == "ready"
            path = storage.original_path(ds.id, doc.id, doc.stored_name)
            assert path.read_bytes() == old


@pytest.mark.anyio
async def test_migration_link_failure_still_migrates_and_retries_link(
    monkeypatch, tmp_path
):
    import src.agent_profile as ap
    from src.agent_profile import ProfileManager
    from src.data.engine import get_async_session_maker
    from src.data.models import AgentDocument
    from src.datasets import migration, service

    async with dataset_env(monkeypatch, tmp_path, start_worker=False):
        profiles = tmp_path / "profiles"
        (profiles / "sre" / "docs").mkdir(parents=True)
        (profiles / "sre" / "sre.yaml").write_text(
            "name: SRE\ninstructions: x\n", encoding="utf-8"
        )
        monkeypatch.setattr(ap, "migrate_profiles_to_write_dir", lambda: None)
        monkeypatch.setattr(ap, "profile_manager", ProfileManager(str(profiles)))
        content = b"Nota migrata anche se il link all'agente fallisce."
        (profiles / "sre" / "docs" / "nota.txt").write_bytes(content)
        async with get_async_session_maker()() as session:
            session.add(
                AgentDocument(
                    profile_slug="sre",
                    original_name="nota.txt",
                    stored_name="nota.txt",
                    derived_slug="nota",
                    mime="text/plain",
                    size_bytes=len(content),
                    sha256=hashlib.sha256(content).hexdigest(),
                    status="ready",
                    page_count=1,
                )
            )
            await session.commit()
        original_set = service.set_agent_datasets
        attempts = {"n": 0}

        async def flaky_link(*args, **kwargs):
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise RuntimeError("link failed")
            return await original_set(*args, **kwargs)

        monkeypatch.setattr(service, "set_agent_datasets", flaky_link)
        st1 = await migration.migrate_existing_documents()
        assert st1["finished"] is False
        ds_id = st1["dataset_keys"]["agent:sre"]
        docs, _ = await service.list_documents(ds_id)
        assert any(d.original_name == "nota.txt" for d in docs)
        st2 = await migration.migrate_existing_documents()
        assert st2["finished"] is True
        linked = await service.list_agent_datasets("sre", "default")
        assert any(d.id == ds_id for d in linked)
        docs, _ = await service.list_documents(ds_id)
        assert len([d for d in docs if d.original_name == "nota.txt"]) == 1


@pytest.mark.anyio
async def test_migration_repairs_crash_before_copy(monkeypatch, tmp_path):
    import src.agent_profile as ap
    from src.agent_profile import ProfileManager
    from src.data.engine import get_async_session_maker
    from src.data.models import AgentDocument
    from src.datasets import migration, service, storage

    async with dataset_env(monkeypatch, tmp_path, start_worker=False) as env:
        profiles = tmp_path / "profiles"
        (profiles / "sre" / "docs").mkdir(parents=True)
        (profiles / "sre" / "sre.yaml").write_text(
            "name: SRE\ninstructions: x\n", encoding="utf-8"
        )
        monkeypatch.setattr(ap, "migrate_profiles_to_write_dir", lambda: None)
        monkeypatch.setattr(ap, "profile_manager", ProfileManager(str(profiles)))
        content = b"Contenuto copiato dopo il crash simulato."
        (profiles / "sre" / "docs" / "crash.txt").write_bytes(content)
        async with get_async_session_maker()() as session:
            session.add(
                AgentDocument(
                    profile_slug="sre",
                    original_name="crash.txt",
                    stored_name="crash.txt",
                    derived_slug="crash",
                    mime="text/plain",
                    size_bytes=len(content),
                    sha256=hashlib.sha256(content).hexdigest(),
                    status="ready",
                    page_count=1,
                )
            )
            await session.commit()
        real_copy = migration._copy_verified

        async def crash_before_copy(*args, **kwargs):
            raise RuntimeError("simulated crash before copy")

        monkeypatch.setattr(migration, "_copy_verified", crash_before_copy)
        st1 = await migration.migrate_existing_documents()
        assert st1["finished"] is False
        ds_id = st1["dataset_keys"]["agent:sre"]
        docs, _ = await service.list_documents(ds_id)
        assert len(docs) == 1 and docs[0].status == "parsing"
        orig = storage.original_path(ds_id, docs[0].id, docs[0].stored_name)
        assert not orig.is_file()

        monkeypatch.setattr(migration, "_copy_verified", real_copy)
        worker = __import__("src.datasets.worker", fromlist=["get_worker"]).get_worker()
        await worker.start()
        env.worker = worker
        st2 = await migration.migrate_existing_documents()
        assert st2["finished"] is True
        await worker.wait_idle(90)
        docs, _ = await service.list_documents(ds_id)
        assert len(docs) == 1 and docs[0].status == "ready"
        assert orig.is_file() and orig.read_bytes() == content


@pytest.mark.anyio
async def test_migration_broken_row_does_not_block_other_rows(monkeypatch, tmp_path):
    import src.agent_profile as ap
    from src.agent_profile import ProfileManager
    from src.data.engine import get_async_session_maker
    from src.data.models import AgentDocument
    from src.datasets import migration, service

    async with dataset_env(monkeypatch, tmp_path, start_worker=True) as env:
        profiles = tmp_path / "profiles"
        (profiles / "sre" / "docs").mkdir(parents=True)
        (profiles / "sre" / "sre.yaml").write_text(
            "name: SRE\ninstructions: x\n", encoding="utf-8"
        )
        monkeypatch.setattr(ap, "migrate_profiles_to_write_dir", lambda: None)
        monkeypatch.setattr(ap, "profile_manager", ProfileManager(str(profiles)))
        for name in ("rotto.txt", "buono.txt"):
            data = f"contenuto {name}".encode()
            (profiles / "sre" / "docs" / name).write_bytes(data)
            async with get_async_session_maker()() as session:
                session.add(
                    AgentDocument(
                        profile_slug="sre",
                        original_name=name,
                        stored_name=name,
                        derived_slug=Path(name).stem,
                        mime="text/plain",
                        size_bytes=len(data),
                        sha256=hashlib.sha256(data).hexdigest(),
                        status="ready",
                        page_count=1,
                    )
                )
                await session.commit()
        real_one = migration._migrate_one

        async def flaky_one(dataset, legacy, **kwargs):
            if legacy.original_name == "rotto.txt":
                raise RuntimeError("broken legacy row")
            return await real_one(dataset, legacy, **kwargs)

        monkeypatch.setattr(migration, "_migrate_one", flaky_one)
        st = await migration.migrate_existing_documents()
        assert st["finished"] is False
        assert any(e.get("code") == "RuntimeError" for e in st.get("errors", []))
        ds_id = st["dataset_keys"]["agent:sre"]
        await env.worker.wait_idle(90)
        docs, _ = await service.list_documents(ds_id)
        by_name = {d.original_name: d for d in docs}
        assert "buono.txt" in by_name and by_name["buono.txt"].status == "ready"
        assert "rotto.txt" not in by_name


@pytest.mark.anyio
async def test_migration_keeps_identical_files_with_different_names(
    monkeypatch, tmp_path
):
    import src.agent_profile as ap
    from src.agent_profile import ProfileManager
    from src.datasets import migration, service

    async with dataset_env(monkeypatch, tmp_path, start_worker=False):
        profiles = tmp_path / "profiles"
        (profiles / "sre" / "docs").mkdir(parents=True)
        (profiles / "sre" / "sre.yaml").write_text(
            "name: SRE\ninstructions: x\n", encoding="utf-8"
        )
        monkeypatch.setattr(ap, "migrate_profiles_to_write_dir", lambda: None)
        monkeypatch.setattr(ap, "profile_manager", ProfileManager(str(profiles)))
        content = b"contenuto identico per due nomi diversi"
        sha = hashlib.sha256(content).hexdigest()
        rows = []
        for idx, name in enumerate(("copia1.txt", "copia2.txt"), start=1):
            (profiles / "sre" / "docs" / name).write_bytes(content)
            rows.append(
                SimpleNamespace(
                    id=idx,
                    profile_slug="sre",
                    original_name=name,
                    stored_name=name,
                    derived_slug=Path(name).stem,
                    mime="text/plain",
                    size_bytes=len(content),
                    sha256=sha,
                    status="ready",
                    page_count=1,
                    error=None,
                    uploaded_by=None,
                )
            )

        async def fake_rows(table):
            return rows if table == "agent" else []

        monkeypatch.setattr(migration, "_legacy_rows", fake_rows)
        st = await migration.migrate_existing_documents()
        assert st["finished"] is True
        ds_id = st["dataset_keys"]["agent:sre"]
        docs, _ = await service.list_documents(ds_id)
        names = sorted(d.original_name for d in docs)
        assert names == ["copia1.txt", "copia2.txt"]


@pytest.mark.anyio
async def test_grep_rejects_huge_repetition_and_enforces_total_deadline(
    monkeypatch, tmp_path
):
    from src.data.engine import get_async_session_maker
    from src.data.models import DatasetDocument, DatasetPage
    from src.datasets import service, storage
    from src.runtime import dataset_tools as dt

    async with dataset_env(monkeypatch, tmp_path, start_worker=False):
        ds = await service.create_dataset(name="GrepGuard")
        async with get_async_session_maker()() as session:
            session.add(
                DatasetDocument(
                    id="doc-grep",
                    tenant_id="default",
                    dataset_id=ds.id,
                    folder_path="",
                    original_name="many.txt",
                    stored_name="many.txt",
                    mime="text/plain",
                    size_bytes=10,
                    sha256="a" * 64,
                    version=1,
                    status="ready",
                )
            )
            session.add(
                DatasetPage(
                    document_id="doc-grep",
                    version=1,
                    page_no=1,
                    kind="text",
                    status="ok",
                    char_count=300000,
                )
            )
            await session.commit()
        page = storage.page_path(ds.id, "doc-grep", 1, 1)
        page.parent.mkdir(parents=True, exist_ok=True)
        page.write_text(("x\n") * 150000, encoding="utf-8")
        await service.set_agent_datasets("generic_assistant", [ds.id])

        started = time.monotonic()
        bad = await dt.grep_impl(
            session_id="grep-session",
            profile_slug="generic_assistant",
            pattern="a{100000000}",
        )
        assert bad["ok"] is False and bad["error"] == "invalid_pattern"
        assert time.monotonic() - started < 1.0

        monkeypatch.setenv("AION_DATASET_GREP_TIMEOUT_SEC", "0.01")
        started = time.monotonic()
        slow = await dt.grep_impl(
            session_id="grep-session",
            profile_slug="generic_assistant",
            pattern="y",
        )
        assert slow["ok"] is False and slow["error"] == "invalid_pattern"
        assert time.monotonic() - started < 2.0


def test_ssrf_dns_rebinding_blocks_private_connection_and_never_sends_key(monkeypatch):
    import asyncio

    from src.datasets import rerank as rerank_mod
    from src.security.endpoint_url import validate_endpoint_url

    srv = _HTTPServer()
    host = "rebind.example"
    public = "93.184.216.34"

    def fake_getaddrinfo(name, port, *args, **kwargs):
        assert name == host
        ip = public if calls.get("n", 0) == 0 else "127.0.0.1"
        calls["n"] = calls.get("n", 0) + 1
        family = socket.AF_INET
        return [(family, socket.SOCK_STREAM, 6, "", (ip, port or 0))]

    calls = {"n": 0}
    monkeypatch.setattr("socket.getaddrinfo", fake_getaddrinfo)
    base = f"http://{host}:{srv.port}"
    try:
        # Config-time validation sees a public IP and accepts the URL.
        assert (
            validate_endpoint_url(f"{base}/v1/rerank", allow_private=False)
            == f"{base}/v1/rerank"
        )
        settings = rerank_mod.RerankSettings(
            base_url=f"{base}/v1/rerank",
            model="reranker",
            api_key="super-secret-key",
            allow_private=False,
        )
        with pytest.raises(rerank_mod.RerankError):
            asyncio.run(rerank_mod.rerank("domanda", ["doc"], settings=settings))
        assert srv.hits == []
    finally:
        srv.close()


@pytest.mark.anyio
async def test_project_owner_saves_models_when_admin_set_private_url(
    monkeypatch, tmp_path
):
    from src.datasets import service
    from src.test.datasets.helpers import client, grant_projects, headers
    from src.test.test_access_groups import ADMIN, ANNA

    async with dataset_env(monkeypatch, tmp_path, start_worker=False):
        await grant_projects()
        anna = headers(ANNA, "anna")
        boss = headers(ADMIN, "boss", ["admin"])
        private_url = "http://192.168.10.20:8000/reranker/v1/rerank"
        async with client() as c:
            r = await c.post("/v1/projects", json={"name": "Owner Save"}, headers=anna)
            assert r.status_code == 201, r.text
            # Create the hidden project dataset by uploading one file.
            r = await c.post(
                "/v1/projects/owner-save/files",
                files={"file": ("a.txt", b"contenuto", "text/plain")},
                headers=anna,
            )
            assert r.status_code == 201, r.text
            project = (await c.get("/v1/projects/owner-save", headers=anna)).json()
            assert project["slug"] == "owner-save"
            ds = await service.dataset_for_project(1)
            assert ds is not None
            # Super-admin configures a private custom endpoint on the dataset
            # (trusted admin policy allows private hosts).
            from src.datasets import model_settings

            await model_settings.save_model_settings(
                ds,
                {
                    "rerank": {
                        "mode": "custom",
                        "base_url": private_url,
                        "model": "private-rerank",
                        "api_key": "admin-secret",
                    }
                },
                allow_private=True,
            )
            # Also set a private global embedding URL for the project default.
            monkeypatch.setenv(
                "AION_EMBEDDING_URL", "http://192.168.10.21:8000/v1/embeddings"
            )
            monkeypatch.setenv("AION_EMBEDDING_MODEL", "private-embed")
            monkeypatch.setenv("AION_EMBEDDINGS_PROVIDER", "openai")
            # Owner saves the same stored custom URL (masked key) and switches
            # another section to default: neither may fail with private_url.
            r = await c.put(
                "/v1/projects/owner-save/files/model-settings",
                json={
                    "rerank": {
                        "mode": "custom",
                        "base_url": private_url,
                        "model": "private-rerank",
                        "api_key": "***",
                    },
                    "embedding": {"mode": "default"},
                },
                headers=anna,
            )
            assert r.status_code == 200, r.text
            assert r.json()["rerank"]["mode"] == "custom"
            r = await c.put(
                "/v1/projects/owner-save/files/model-settings",
                json={"rerank": {"mode": "default"}},
                headers=anna,
            )
            assert r.status_code == 200, r.text
            assert r.json()["rerank"]["mode"] == "default"


@pytest.mark.anyio
async def test_reindex_recovers_dataset_never_activated(monkeypatch, tmp_path):
    from src.data.engine import get_async_session_maker
    from src.data.models import Dataset, DatasetIndexGeneration
    from src.datasets import indexes, retrieval, service

    async with dataset_env(monkeypatch, tmp_path, start_worker=True) as env:
        ds = await service.create_dataset(name="NeverActivated")
        await upload(ds, "x.txt", b"contenuto recuperabile NEVER-ACTIVE")
        await env.worker.wait_idle(90)
        async with get_async_session_maker()() as session:
            d = await session.get(Dataset, ds.id)
            d.active_generation = None
            gen0 = await session.get(DatasetIndexGeneration, f"{ds.id}:0")
            if gen0 is None:
                from sqlalchemy import select

                gen0 = (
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
            assert gen0 is not None
            gen0.status = "building"
            await session.commit()
        fresh = await service.get_dataset(ds.id)
        gen = await indexes.start_reindex(fresh)
        assert gen.generation == 1
        await env.worker.wait_idle(90)
        fresh = await service.get_dataset(ds.id)
        assert fresh.active_generation == 1
        res = await retrieval.retrieve(
            question="NEVER-ACTIVE", explicit_datasets=[fresh]
        )
        assert res["results"] and res["results"][0]["file_name"] == "x.txt"


def test_project_probe_with_vllm_provider_cannot_rebind_to_private(monkeypatch):
    import asyncio

    from src.datasets import model_settings
    from src.datasets.errors import DatasetError

    srv = _HTTPServer()
    host = "probe-rebind.example"
    calls = {"n": 0}

    def fake_getaddrinfo(name, port, *args, **kwargs):
        assert name == host
        calls["n"] += 1
        ip = "93.184.216.34" if calls["n"] == 1 else "127.0.0.1"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port or 0))]

    monkeypatch.setattr("socket.getaddrinfo", fake_getaddrinfo)
    try:
        with pytest.raises(DatasetError):
            asyncio.run(
                model_settings.probe_model_endpoint(
                    None,
                    "embedding",
                    f"http://{host}:{srv.port}/v1/embeddings",
                    provider="vllm",
                    api_key="secret-key",
                    allow_private=False,
                )
            )
        assert srv.hits == []
    finally:
        srv.close()
