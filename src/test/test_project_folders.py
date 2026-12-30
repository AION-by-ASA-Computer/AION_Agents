"""Session folders of project chats, phase 1 (``PLAN_projects_phases.md``).

Covers:
- the single resolver (``src.session_workspace``): classic chats keep
  ``data/sessions/<id>``; bound project chats live in
  ``data/projects/<slug>/sessions/<id>``; the disk probe finds them with a
  cold cache; ``AION_SESSION_ROOT`` is honoured only by a process started for
  the same session;
- ``prime_session_root`` (``src.projects.sessions``): binding from
  ``conversations.project_id``, classic chats untouched, legacy metadata
  ignored;
- the read-only ``project/`` context: the ``context/`` folder now exposes
  only ``SOUL.md`` (project files moved to the hidden dataset with the
  ``dataset_*`` tools, plan §19), readable, never writable, never
  ``sessions/`` of other chats, no traversal; the legacy layout (files at the
  project root) is moved into ``context/`` for the migration;
- env handed to MCP workers and the sandbox (``AION_SESSION_ROOT``,
  ``AION_PROJECT_ROOT``), read-only ``/project`` container mount of
  ``context/`` only (never the folder holding the other chats) and read-only
  confinement paths of sandbox subprocesses;
- purge of a project chat and of a whole project.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from src import session_workspace as sw

SID = "chat-1234-abcd"
OTHER = "chat-9999-zzzz"


@pytest.fixture()
def data_dir(monkeypatch, tmp_path):
    """Isolated ``AION_DATA_DIR`` and an empty binding cache."""
    monkeypatch.setenv("AION_DATA_DIR", str(tmp_path))
    for key in (
        "AION_SESSION_ROOT",
        "AION_CHAT_SESSION_ID",
        "AION_PROJECT_ROOT",
        "AION_PROJECT_SLUG",
        "AION_SANDBOX_FLAT_SESSION_ROOT",
    ):
        monkeypatch.delenv(key, raising=False)
    sw.clear_session_bindings()
    yield tmp_path
    sw.clear_session_bindings()


def _project_with_docs(slug: str = "alpha") -> Path:
    """Project folder with SOUL.md, a document, extracted text (all in
    ``context/``) and another member's chat; returns the project root."""
    root = sw.ensure_project_dirs(slug)
    ctx = root / "context"
    # Legacy extracted folders may still exist on disk for one release; they
    # must stay invisible to the sandbox (plan §18/§19).
    (ctx / "docs").mkdir(exist_ok=True)
    (ctx / "derived" / "manual").mkdir(parents=True, exist_ok=True)
    (ctx / "SOUL.md").write_text("Answer in Italian.", encoding="utf-8")
    (ctx / "docs" / "manual.txt").write_text("hello project", encoding="utf-8")
    (ctx / "derived" / "manual" / "p0001.txt").write_text("page one", encoding="utf-8")
    other = root / "sessions" / OTHER / "uploads"
    other.mkdir(parents=True)
    (other / "secret.txt").write_text("private of another member", encoding="utf-8")
    return root


# --- resolver --------------------------------------------------------------------


def test_classic_chat_keeps_data_sessions(data_dir):
    """No binding, no project folder: the classic layout is unchanged."""
    root = sw.ensure_session_dirs(SID)
    assert root == (data_dir / "sessions" / SID).resolve()
    assert (root / "uploads").is_dir()
    assert sw.session_project_slug(SID) is None
    assert sw.session_project_root(SID) is None


def test_bound_project_chat_lives_in_the_project(data_dir):
    """After ``bind_session_project`` every helper writes in the project."""
    sw.bind_session_project(SID, "alpha")
    root = sw.ensure_session_dirs(SID)
    assert root == (data_dir / "projects" / "alpha" / "sessions" / SID).resolve()
    saved = sw.save_upload(SID, "a.txt", b"x")
    assert (root / saved["relative_path"]).is_file()
    assert not (data_dir / "sessions" / SID).exists()


def test_disk_probe_finds_project_chat_with_cold_cache(data_dir):
    """A restart (empty cache) still finds an existing project chat folder."""
    sw.bind_session_project(SID, "alpha")
    sw.ensure_session_dirs(SID)
    sw.clear_session_bindings()
    assert sw.session_project_slug(SID) == "alpha"
    assert sw.session_root(SID).parent.parent.name == "alpha"


def test_env_root_only_for_the_same_session(data_dir, monkeypatch, tmp_path):
    """``AION_SESSION_ROOT`` is honoured only when ``AION_CHAT_SESSION_ID``
    names the same session (a worker never redirects another chat)."""
    target = tmp_path / "elsewhere"
    target.mkdir()
    monkeypatch.setenv("AION_SESSION_ROOT", str(target))
    monkeypatch.setenv("AION_CHAT_SESSION_ID", SID)
    assert sw.session_root(SID) == target.resolve()
    assert sw.session_root(OTHER) == (data_dir / "sessions" / OTHER).resolve()


def test_invalid_ids_and_slugs_are_refused(data_dir):
    """Session ids and project slugs never become traversal vectors."""
    with pytest.raises(ValueError):
        sw.session_fs("../etc")
    with pytest.raises(ValueError):
        sw.bind_session_project(SID, "../evil")
    with pytest.raises(ValueError):
        sw.project_root("Bad/Slug")


# --- read-only project context ---------------------------------------------------


def test_project_context_is_readable(data_dir):
    """``project/`` exposes only ``SOUL.md``; legacy docs/derived stay hidden
    from the sandbox (plan §19)."""
    root = _project_with_docs()
    sw.bind_session_project(SID, "alpha")
    assert sw.session_project_root(SID) == (root / "context").resolve()
    soul = sw.resolve_for_read(SID, "project/SOUL.md", must_exist=True)
    assert soul == (root / "context" / "SOUL.md").resolve()
    assert sw.resolve_for_read(SID, "project/SOUL.md").read_text(encoding="utf-8")
    assert sw.display_relative_path(SID, soul) == "project/SOUL.md"
    names = {r["relative_path"] for r in sw.list_dir(SID, "project")}
    assert names == {"project/SOUL.md"}
    # Legacy folders are still on disk (rollback/migration) but not reachable.
    assert (root / "context" / "docs" / "manual.txt").is_file()
    for rel in ("project/docs", "project/docs/manual.txt", "project/derived"):
        with pytest.raises(ValueError):
            sw.resolve_for_read(SID, rel, must_exist=True)
        with pytest.raises(ValueError):
            sw.list_dir(SID, rel)


@pytest.mark.parametrize(
    "rel",
    [
        "project/sessions/chat-9999-zzzz/uploads/secret.txt",
        "project/../sessions/x",
        "project/docs/../../sessions",
        "project/docs/manual.txt",
        "project/notes.txt",
    ],
)
def test_project_context_refuses_other_paths(data_dir, rel):
    """Other chats (``sessions/``), traversal and files outside the readable
    set are never reachable through ``project/``."""
    _project_with_docs()
    sw.bind_session_project(SID, "alpha")
    with pytest.raises(ValueError):
        sw.resolve_for_read(SID, rel)


def test_project_context_is_never_writable(data_dir):
    """Writers use ``safe_resolve``, which refuses ``project/`` in project chats."""
    _project_with_docs()
    sw.bind_session_project(SID, "alpha")
    for rel in ("project/docs/manual.txt", "project/new.txt", "project"):
        with pytest.raises(ValueError):
            sw.safe_resolve(SID, rel)


def test_classic_chat_project_folder_is_ordinary(data_dir):
    """In a classic chat ``project/`` stays an ordinary session folder
    (no behaviour change for existing chats)."""
    p = sw.safe_resolve(SID, "project/report.md")
    assert p == (data_dir / "sessions" / SID / "project" / "report.md").resolve()


def test_recursive_walk_skips_other_chats(data_dir):
    """``expand_read_root("project")`` only walks readable project entries;
    legacy docs/derived and other chats' sessions/ are never exposed."""
    root = _project_with_docs()
    sw.bind_session_project(SID, "alpha")
    folders = [folder for _, folder, _ in sw.expand_read_root(SID, "project")]
    assert folders == []
    ctx = root / "context"
    for _, folder, prefix in sw.expand_read_root(SID, "project"):
        assert prefix == "project/"
        assert all("sessions" not in f.parts for f in folder.rglob("*"))


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_symlink_cannot_escape_the_project(data_dir, tmp_path):
    """A symlink in docs/ pointing outside the project is refused."""
    root = _project_with_docs()
    outside = tmp_path / "outside.txt"
    outside.write_text("x", encoding="utf-8")
    (root / "context" / "docs" / "link.txt").symlink_to(outside)
    sw.bind_session_project(SID, "alpha")
    with pytest.raises(ValueError):
        sw.resolve_for_read(SID, "project/docs/link.txt")


# --- processes -------------------------------------------------------------------


def test_session_process_env(data_dir):
    """Workers get the session folder, and the project context for project chats."""
    from src.projects.sessions import session_process_env

    env = session_process_env(SID)
    assert env == {"AION_SESSION_ROOT": str(sw.session_root(SID))}
    root = _project_with_docs()
    sw.bind_session_project(SID, "alpha")
    env = session_process_env(SID)
    assert env["AION_PROJECT_SLUG"] == "alpha"
    assert env["AION_PROJECT_ROOT"] == str((root / "context").resolve())
    assert env["AION_SESSION_ROOT"].endswith(os.path.join("sessions", SID))


def test_worker_env_resolves_like_the_backend(data_dir, monkeypatch):
    """A worker that only has the env (no cache, no DB) resolves the same
    session folder and project context as the backend."""
    from src.projects.sessions import session_process_env

    _project_with_docs()
    sw.bind_session_project(SID, "alpha")
    env = session_process_env(SID)
    backend_root = sw.session_root(SID)
    sw.clear_session_bindings()
    monkeypatch.setenv("AION_CHAT_SESSION_ID", SID)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    assert sw.session_root(SID) == backend_root
    assert sw.resolve_for_read(SID, "project/SOUL.md", must_exist=True)
    with pytest.raises(ValueError):
        sw.safe_resolve(SID, "project/SOUL.md")


def test_container_mounts_project_read_only(data_dir):
    """Project chats get ``/project`` mounted ``:ro``; only /session is rw."""
    from src.security.container_policy import build_container_run_argv

    root = _project_with_docs()
    argv = build_container_run_argv(
        runtime="podman",
        image="aion/sandbox:latest",
        session_id=SID,
        session_host_path=data_dir / "sessions" / SID,
        project_host_path=root / "context",
        project_slug="alpha",
    )
    mounts = [argv[i + 1] for i, a in enumerate(argv) if a == "-v"]
    assert any(m.endswith(":/project:ro") or ":/project:ro," in m for m in mounts)
    assert "AION_PROJECT_ROOT=/project" in argv
    classic = build_container_run_argv(
        runtime="podman",
        image="aion/sandbox:latest",
        session_id=SID,
        session_host_path=data_dir / "sessions" / SID,
    )
    assert not any("/project" in a for a in classic)


def test_container_runtime_mounts_context_not_project_root(data_dir, monkeypatch):
    """The real spawn path mounts ``context/`` on ``/project``: inside the
    container no guard filters paths, so the mount itself must not contain
    ``sessions/`` (the other members' chats, D3)."""
    from src.security import container_runtime as cr

    monkeypatch.delenv("AION_SANDBOX_HOST_DATA_DIR", raising=False)
    monkeypatch.setattr(cr, "prepare_session_host_mount", lambda _p: None)
    root = _project_with_docs()
    sw.bind_session_project(SID, "alpha")
    _cmd, args, _env = cr.ContainerRuntime().build_stdio_spawn(SID)
    project_mounts = [
        args[i + 1]
        for i, a in enumerate(args)
        if a == "-v" and ":/project:ro" in args[i + 1]
    ]
    assert len(project_mounts) == 1
    source = Path(project_mounts[0].split(":/project:ro")[0])
    assert source == (root / "context").resolve()
    assert not (source / "sessions").exists()
    assert (root / "sessions" / OTHER).is_dir()  # still there, just not mounted


def test_subprocess_confinement_reads_project_only(data_dir):
    """Sandbox subprocesses may read the project's ``context/`` (SOUL.md),
    nothing else of the project, and never write there."""
    from src.security.session_confinement import collect_confinement_paths
    from src.security.session_runner import project_read_paths

    assert project_read_paths(SID) == []
    root = _project_with_docs()
    sw.bind_session_project(SID, "alpha")
    extra = project_read_paths(SID)
    assert extra == [(root / "context").resolve()]
    session = sw.ensure_session_dirs(SID)
    read, write = collect_confinement_paths(session, extra_read=extra)
    assert (root / "context").resolve() in read
    assert all(not str(w).startswith(str(root / "context")) for w in write)
    # Neither the project root nor its sessions/ are readable.
    assert root.resolve() not in read
    assert (root / "sessions").resolve() not in read


def test_legacy_project_layout_moves_into_context(data_dir):
    """Projects created before the ``context/`` split keep their SOUL.md and
    documents: ``ensure_project_dirs`` moves them into ``context/`` once,
    leaves ``sessions/`` in place and is a no-op afterwards."""
    root = sw.project_root("alpha")
    (root / "docs").mkdir(parents=True)
    (root / "docs" / "manual.txt").write_text("hello", encoding="utf-8")
    (root / "SOUL.md").write_text("Be brief.", encoding="utf-8")
    (root / "sessions" / OTHER).mkdir(parents=True)

    sw.ensure_project_dirs("alpha")
    ctx = root / "context"
    assert (ctx / "SOUL.md").read_text(encoding="utf-8") == "Be brief."
    assert (ctx / "docs" / "manual.txt").is_file()
    assert not (sw.ensure_project_dirs("alpha") / "context" / "derived").exists()
    assert not (root / "SOUL.md").exists() and not (root / "docs").exists()
    assert (root / "sessions" / OTHER).is_dir()
    sw.ensure_project_dirs("alpha")  # idempotent
    assert (ctx / "SOUL.md").read_text(encoding="utf-8") == "Be brief."


def test_read_soul_migrates_legacy_layout(data_dir):
    """The project page may read SOUL.md before any chat primed the folders:
    ``read_soul`` finds a pre-``context/`` SOUL.md anyway, and creates
    nothing for a project without folders."""
    from src.projects.workspace import read_soul

    root = sw.project_root("alpha")
    root.mkdir(parents=True)
    (root / "SOUL.md").write_text("Legacy rules.", encoding="utf-8")
    assert read_soul("alpha") == "Legacy rules."
    assert (root / "context" / "SOUL.md").is_file()
    assert read_soul("beta") == ""
    assert not sw.project_root("beta").exists()


# --- DB priming and purge ---------------------------------------------------------


async def _db(monkeypatch, tmp_path):
    from test_access_groups import _setup

    return await _setup(monkeypatch, tmp_path)


async def _conversation(conv_id: str, project_id=None, meta: str = "{}") -> None:
    from src.data.engine import get_async_session_maker
    from src.data.models import Conversation

    async with get_async_session_maker()() as session:
        session.add(
            Conversation(
                id=conv_id,
                tenant_id="default",
                user_id="anna",
                profile_slug="aion_std",
                project_id=project_id,
                metadata_json=meta,
            )
        )
        await session.commit()


@pytest.mark.anyio
async def test_prime_binds_only_project_id(data_dir, monkeypatch, tmp_path):
    """``conversations.project_id`` moves the chat into the project; classic
    chats and the legacy metadata link keep ``data/sessions``."""
    await _db(monkeypatch, tmp_path)
    from src.projects import service
    from src.projects.sessions import prime_session_root

    p = await service.create_project(name="Alpha", owner_user_id="row-anna")
    await _conversation(SID, project_id=p.id)
    await _conversation(OTHER, meta='{"sql_query_project": "alpha"}')
    assert await prime_session_root(SID) == "alpha"
    assert sw.session_root(SID).parent.parent.name == "alpha"
    assert (data_dir / "projects" / "alpha" / "context").is_dir()
    assert not (data_dir / "projects" / "alpha" / "context" / "docs").exists()
    assert await prime_session_root(OTHER) is None
    assert sw.session_root(OTHER) == (data_dir / "sessions" / OTHER).resolve()
    assert sw.session_binding(OTHER) == (True, None)
    # Unknown conversation: nothing cached, it can still be bound later.
    assert await prime_session_root("chat-new-0000") is None
    assert sw.session_binding("chat-new-0000") == (False, None)


@pytest.mark.anyio
async def test_purge_project_chat_and_project(data_dir, monkeypatch, tmp_path):
    """Purging a project chat removes its folder under the project; deleting
    the project removes its chats and the whole folder."""
    await _db(monkeypatch, tmp_path)
    from src.projects import service
    from src.runtime.conversation_purge import purge_conversations

    p = await service.create_project(name="Alpha", owner_user_id="row-anna")
    _project_with_docs(p.slug)
    await _conversation(SID, project_id=p.id)
    await _conversation("chat-2222-bbbb", project_id=p.id)
    for cid in (SID, "chat-2222-bbbb"):
        sw.bind_session_project(cid, p.slug)
        sw.ensure_session_dirs(cid)
    sw.clear_session_bindings()  # purge must find the folders by itself

    out = await purge_conversations([SID], tenant_id="default")
    assert out["session_folders"] == 1
    assert not (data_dir / "projects" / p.slug / "sessions" / SID).exists()

    assert await service.delete_project(p.id) is True
    assert not (data_dir / "projects" / p.slug).exists()
    from src.data.engine import get_async_session_maker
    from src.data.models import Conversation

    async with get_async_session_maker()() as session:
        assert await session.get(Conversation, "chat-2222-bbbb") is None
