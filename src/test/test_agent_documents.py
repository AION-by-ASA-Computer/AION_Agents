"""Agent knowledge documents and the per-agent folder layout.

Covers:
- ``src/runtime/profile_layout.py``: flat ``<slug>.yaml`` files moved into
  ``<slug>/<slug>.yaml`` (identical duplicates dropped, differing ones kept),
  the folder copy winning over a stray flat file;
- admin API ``/admin/profiles/{slug}/documents*``: upload, background
  extraction into ``config/profiles/<slug>/derived/docs/<doc>/pages/``,
  list with limits, download, delete (files and text removed), duplicates
  and type limits, unknown agents 404, plain users refused by the admin
  area guard;
- chat API ``/v1/agents/{slug}/documents*``: only users allowed to use the
  agent list and download (others get 404);
- deleting the agent removes its documents;
- runtime: the read-only ``agent/`` prefix (reads, listing, grep roots,
  writes refused, the profile YAML never reachable), ``AION_AGENT_ROOT`` in
  the worker env, the ``/agent`` container mounts and the prompt list with
  its cache signature.
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
import yaml
from fastapi import APIRouter, Depends, FastAPI

from test_access_groups import ADMIN, ANNA, BRUNO, _group, _setup

AGENT = "sre"


def _headers(row_id: str, ident: str, roles=()) -> dict:
    from src.api.auth_login import issue_chat_token

    token = issue_chat_token(
        user_row_id=row_id, user_identifier=ident, roles=list(roles)
    )
    return {"Authorization": f"Bearer {token}"}


def _write_profile(folder: Path, slug: str, name: str = "SRE") -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{slug}.yaml").write_text(
        yaml.dump({"name": name, "description": "d", "instructions": "i"}),
        encoding="utf-8",
    )


async def _env(monkeypatch, tmp_path: Path) -> Path:
    """Isolated DB, data dir and profiles dir with the global agent ``sre``;
    Anna may use it (group rule), Bruno may not. Returns the profiles dir."""
    await _setup(monkeypatch, tmp_path)
    monkeypatch.setenv("AION_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("AION_CHAT_PASSWORD_AUTH", "1")
    monkeypatch.setenv("AION_CHAT_AUTH_SECRET", "s" * 40)
    import src.agent_profile as ap
    from src.session_workspace import clear_session_bindings

    clear_session_bindings()
    profiles = tmp_path / "profiles"
    _write_profile(profiles / AGENT, AGENT)
    monkeypatch.setattr(ap, "migrate_profiles_to_write_dir", lambda: None)
    monkeypatch.setattr(ap, "profile_manager", ap.ProfileManager(str(profiles)))
    await _group("sre-users", [ANNA], allow=[AGENT])
    return profiles


def _app() -> FastAPI:
    """Mini app: admin documents router (with the admin guard) + v1 chat API."""
    from src.api.admin_agent_documents import router as admin_router
    from src.api.auth_login import require_admin_role
    from src.api.v1 import agent_documents

    app = FastAPI()
    admin = APIRouter(prefix="/admin", dependencies=[Depends(require_admin_role)])
    admin.include_router(admin_router)
    app.include_router(admin)
    v1 = APIRouter(prefix="/v1")
    v1.include_router(agent_documents.router)
    app.include_router(v1)
    return app


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_app()), base_url="http://t"
    )


async def _upload(c, headers, name: str, data: bytes, slug: str = AGENT):
    return await c.post(
        f"/admin/profiles/{slug}/documents",
        files={"file": (name, data, "text/plain")},
        headers=headers,
    )


# --- folder layout -------------------------------------------------------------


def test_flat_profiles_move_into_agent_folders(tmp_path):
    """A flat YAML moves to ``<slug>/<slug>.yaml``; an identical duplicate is
    dropped, a differing one is kept (the folder copy wins when reading)."""
    from src.runtime import profile_layout as pl

    (tmp_path / "a.yaml").write_text("name: A\n", encoding="utf-8")
    _write_profile(tmp_path / "b", "b")
    (tmp_path / "b.yaml").write_text("name: other\n", encoding="utf-8")
    pl.migrate_flat_profiles(tmp_path)

    assert (tmp_path / "a" / "a.yaml").read_text(encoding="utf-8") == "name: A\n"
    assert not (tmp_path / "a.yaml").exists()
    assert (tmp_path / "b.yaml").exists()  # differs: left for the admin
    found = dict(pl.iter_profile_files(tmp_path))
    assert found["a"] == tmp_path / "a" / "a.yaml"
    assert found["b"] == tmp_path / "b" / "b.yaml"


# --- admin API -----------------------------------------------------------------


@pytest.mark.anyio
async def test_admin_upload_extract_download_delete(monkeypatch, tmp_path):
    """Admin uploads a text file: it lands in the agent's docs/, is extracted
    to pages under derived/docs/, is listed with limits, downloads, and its
    delete removes the original and the text."""
    profiles = await _env(monkeypatch, tmp_path)
    from src import agent_documents

    boss = _headers(ADMIN, "boss", ["admin"])
    async with _client() as c:
        r = await _upload(c, boss, "Procedura ferie.txt", b"Ferie: 25 giorni\nfine")
        assert r.status_code == 201, r.text
        doc = r.json()
        assert (
            doc["status"] == "processing"
            and doc["path"] == "agent/docs/Procedura_ferie.txt"
        )
        await agent_documents.wait_idle()

        listed = (
            await c.get(f"/admin/profiles/{AGENT}/documents", headers=boss)
        ).json()
        assert listed["usage"]["documents"] == 1
        assert "txt" in listed["limits"]["allowed_types"]
        (d,) = listed["documents"]
        assert d["status"] == "ready" and d["page_count"] == 1, d
        original = profiles / AGENT / "docs" / "Procedura_ferie.txt"
        page = (
            profiles
            / AGENT
            / "derived"
            / "docs"
            / "procedura_ferie"
            / "pages"
            / "p0001.txt"
        )
        assert original.is_file()
        assert "25 giorni" in page.read_text(encoding="utf-8")

        r = await c.get(
            f"/admin/profiles/{AGENT}/documents/{d['id']}/download", headers=boss
        )
        assert r.status_code == 200 and r.content.startswith(b"Ferie")

        # Same content twice: refused; unknown type: refused.
        r = await _upload(c, boss, "copia.txt", b"Ferie: 25 giorni\nfine")
        assert (
            r.status_code == 409
            and r.json()["detail"]["code"] == "agent_document_duplicate"
        )
        r = await _upload(c, boss, "tool.exe", b"MZ")
        assert r.status_code == 415

        r = await c.delete(f"/admin/profiles/{AGENT}/documents/{d['id']}", headers=boss)
        assert r.status_code == 200
        assert not original.exists() and not page.parent.parent.exists()
        # docs/ and derived/ themselves stay (sandbox containers mount them).
        assert (profiles / AGENT / "docs").is_dir()


@pytest.mark.anyio
async def test_admin_routes_need_admin_and_existing_agent(monkeypatch, tmp_path):
    """Plain users are refused by the admin guard; an unknown agent is 404."""
    await _env(monkeypatch, tmp_path)
    async with _client() as c:
        r = await _upload(c, _headers(ANNA, "anna"), "a.txt", b"x")
        assert r.status_code == 403
        r = await _upload(
            c, _headers(ADMIN, "boss", ["admin"]), "a.txt", b"x", slug="nope"
        )
        assert r.status_code == 404


# --- chat API ------------------------------------------------------------------


@pytest.mark.anyio
async def test_users_read_documents_of_allowed_agents_only(monkeypatch, tmp_path):
    """Anna (allowed to use the agent) lists and downloads; Bruno gets 404."""
    await _env(monkeypatch, tmp_path)
    from src import agent_documents

    async with _client() as c:
        r = await _upload(c, _headers(ADMIN, "boss", ["admin"]), "kb.txt", b"knowledge")
        doc_id = r.json()["id"]
        await agent_documents.wait_idle()

        anna, bruno = _headers(ANNA, "anna"), _headers(BRUNO, "bruno")
        r = await c.get(f"/v1/agents/{AGENT}/documents", headers=anna)
        assert r.status_code == 200
        assert [d["name"] for d in r.json()["documents"]] == ["kb.txt"]
        r = await c.get(f"/v1/agents/{AGENT}/documents/{doc_id}/download", headers=anna)
        assert r.status_code == 200 and r.content == b"knowledge"

        for path in (
            f"/v1/agents/{AGENT}/documents",
            f"/v1/agents/{AGENT}/documents/{doc_id}/download",
        ):
            assert (await c.get(path, headers=bruno)).status_code == 404
        assert (
            await c.get("/v1/agents/nope/documents", headers=anna)
        ).status_code == 404


@pytest.mark.anyio
async def test_delete_all_documents_empties_the_agent_folder(monkeypatch, tmp_path):
    """Deleting an agent removes its rows, originals and extracted text."""
    profiles = await _env(monkeypatch, tmp_path)
    from src import agent_documents

    async with _client() as c:
        await _upload(c, _headers(ADMIN, "boss", ["admin"]), "kb.txt", b"knowledge")
        await agent_documents.wait_idle()
    assert await agent_documents.delete_all_documents(AGENT) == 1
    assert await agent_documents.list_documents(AGENT) == []
    assert not (profiles / AGENT / "docs").exists()
    assert not (profiles / AGENT / "derived").exists()


# --- runtime -------------------------------------------------------------------


@pytest.mark.anyio
async def test_agent_prefix_is_read_only_and_hides_the_yaml(monkeypatch, tmp_path):
    """``agent/`` reads docs/ and derived/ of the bound agent folder only:
    the YAML is unreachable, writers are refused, grep roots and listings
    stay inside the readable folders, workers get ``AION_AGENT_ROOT``."""
    profiles = await _env(monkeypatch, tmp_path)
    from src import agent_documents
    from src.projects.sessions import session_process_env
    from src.session_workspace import (
        bind_session_agent,
        expand_read_root,
        list_dir,
        resolve_for_read,
        safe_resolve,
    )

    sid = "sess-agent-1"
    root = agent_documents.ensure_agent_dirs(AGENT)
    (root / "docs" / "kb.txt").write_text("hello", encoding="utf-8")
    bind_session_agent(sid, root)

    assert (
        resolve_for_read(sid, "agent/docs/kb.txt").read_text(encoding="utf-8")
        == "hello"
    )
    with pytest.raises(ValueError):
        resolve_for_read(sid, f"agent/{AGENT}.yaml")
    with pytest.raises(ValueError):
        safe_resolve(sid, "agent/docs/new.txt")
    folders = {
        f.name for _, f, prefix in expand_read_root(sid, "agent") if prefix == "agent/"
    }
    assert folders == {"docs", "derived"}
    assert [e["relative_path"] for e in list_dir(sid, "agent/docs")] == [
        "agent/docs/kb.txt"
    ]
    assert session_process_env(sid)["AION_AGENT_ROOT"] == str(Path(root).resolve())

    # Without a binding ``agent/`` is an ordinary (writable) session folder.
    bind_session_agent(sid, None)
    assert "AION_AGENT_ROOT" not in session_process_env(sid)
    assert safe_resolve(sid, "agent/x.txt").parent.name == "agent"
    assert profiles.exists()


def test_container_mounts_only_docs_and_derived(tmp_path):
    """The sandbox container gets ``docs/`` and ``derived/`` read-only under
    ``/agent`` (never the agent folder itself) and ``AION_AGENT_ROOT``."""
    from src.security.container_policy import build_container_run_argv

    argv = build_container_run_argv(
        runtime="podman",
        image="img",
        session_id="sess-agent-2",
        session_host_path=tmp_path / "s",
        agent_host_path=tmp_path / "sre",
    )
    mounts = [argv[i + 1] for i, a in enumerate(argv) if a == "-v"]
    agent_mounts = [m for m in mounts if ":/agent" in m]
    assert len(agent_mounts) == 2
    assert all(
        m.split(":/agent/")[1].startswith(("docs:ro", "derived:ro"))
        for m in agent_mounts
    )
    assert "AION_AGENT_ROOT=/agent" in argv


def test_prompt_lists_documents_and_signature_follows_status():
    """The prompt block lists names / paths / state inside delimiters with
    sanitised names; the cache signature changes with the status."""
    from src.agent_documents import documents_prompt, documents_signature
    from src.data.models import AgentDocument

    doc = AgentDocument(
        id=1,
        profile_slug=AGENT,
        original_name="Policy <b>\nferie",
        stored_name="policy.txt",
        derived_slug="policy",
        size_bytes=3,
        sha256="x",
        status="processing",
    )
    assert documents_prompt([]) == ""
    text = documents_prompt([doc])
    assert "<agent_documents>" in text and "agent/docs/policy.txt" in text
    assert "<b>" not in text and "in progress" in text
    sig = documents_signature([doc])
    doc.status, doc.page_count = "ready", 2
    assert documents_signature([doc]) != sig
    assert "agent/derived/docs/policy/pages/" in documents_prompt([doc])
