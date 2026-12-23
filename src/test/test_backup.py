"""Tests for automated backups (inventory, SQLite snapshots, restic, restore)."""

from __future__ import annotations

import io
import json
import os
import shutil
import sqlite3
import tarfile
from pathlib import Path

import pytest

from src.backup import engine, inventory, restic
from src.backup.config import (
    BackupConfig,
    env_updates_from_payload,
    validate_config,
)
from src.backup.restore import (
    RestoreError,
    restore_legacy_archive,
    restore_restic_snapshot,
)


def _restic_bin() -> str | None:
    candidate = os.getenv("AION_BACKUP_RESTIC_BIN") or shutil.which("restic")
    if candidate and Path(candidate).is_file() and os.access(candidate, os.X_OK):
        return candidate
    return None


def _make_tree(root: Path) -> Path:
    data = root / "data"
    for rel in (
        "sessions/s1/uploads",
        "sessions/s1/derived",
        "profiles/p1/u1",
        "projects/proj1/context/docs",
        "projects/proj1/context/derived",
        "projects/proj1/sessions/s2/uploads",
        "diagnostics",
        "agent_dbs/default",
    ):
        (data / rel).mkdir(parents=True, exist_ok=True)
    (data / "sessions/s1/uploads/a.txt").write_text("upload", encoding="utf-8")
    (data / "sessions/s1/derived/d.txt").write_text("derived", encoding="utf-8")
    (data / "profiles/p1/u1/USER.md").write_text("memory", encoding="utf-8")
    (data / "projects/proj1/context/docs/x.txt").write_text("doc", encoding="utf-8")
    (data / "projects/proj1/context/derived/y.txt").write_text("der", encoding="utf-8")
    (data / "projects/proj1/sessions/s2/uploads/b.txt").write_text(
        "b", encoding="utf-8"
    )
    (data / "diagnostics/big.jsonl").write_text("diag", encoding="utf-8")
    (data / "runtime.env").write_text("AION_X=1\n", encoding="utf-8")
    (root / "config").mkdir(parents=True, exist_ok=True)
    (root / "config/c.yaml").write_text("k: v\n", encoding="utf-8")
    (root / ".env").write_text("AION_Y=2\n", encoding="utf-8")

    db = data / "aion.db"
    con = sqlite3.connect(db)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE alembic_version(version_num TEXT)")
    con.execute("INSERT INTO alembic_version VALUES('rev1')")
    con.execute("CREATE TABLE t(x TEXT)")
    con.execute("INSERT INTO t VALUES('hello')")
    con.commit()
    con.close()
    con = sqlite3.connect(data / "agent_dbs/default/u1.db")
    con.execute("CREATE TABLE t(x TEXT)")
    con.execute("INSERT INTO t VALUES('user')")
    con.commit()
    con.close()
    return data


def _set_env(
    monkeypatch: pytest.MonkeyPatch, root: Path, data: Path, **extra: str
) -> None:
    monkeypatch.setenv("AION_DATA_DIR", str(data))
    monkeypatch.setenv("AION_DB_URL", f"sqlite+aiosqlite:///{data / 'aion.db'}")
    for k, v in extra.items():
        monkeypatch.setenv(k, v)


# --- config -------------------------------------------------------------------


def test_config_defaults_disabled():
    cfg = BackupConfig.from_mapping({})
    assert cfg.enabled is False
    assert cfg.include_sessions is True
    assert cfg.keep_daily == 7
    assert cfg.destination == "local"
    assert cfg.restic_repository().endswith("restic")


def test_config_validation_and_secret_preservation():
    assert (
        validate_config(BackupConfig(enabled=True, repo_password="short"))
        == "weak_password"
    )
    assert (
        validate_config(
            BackupConfig(enabled=True, destination="s3", repo_password="longenough1")
        )
        == "s3_bucket_required"
    )
    assert (
        validate_config(
            BackupConfig(enabled=True, schedule_cron="bad", repo_password="longenough1")
        )
        == "invalid_schedule"
    )
    ok = BackupConfig(enabled=True, repo_password="longenough1")
    assert validate_config(ok) is None

    cur = BackupConfig(
        repo_password="savedpassword", s3_secret_access_key="savedsecret"
    )
    updates = env_updates_from_payload({"enabled": True, "repo_password": ""}, cur)
    assert updates["AION_BACKUP_REPO_PASSWORD"] == "savedpassword"
    assert updates["AION_BACKUP_S3_SECRET_ACCESS_KEY"] == "savedsecret"
    updates = env_updates_from_payload({"repo_password": "newpassword123"}, cur)
    assert updates["AION_BACKUP_REPO_PASSWORD"] == "newpassword123"
    updates = env_updates_from_payload({"clear_repo_password": True}, cur)
    assert updates["AION_BACKUP_REPO_PASSWORD"] == ""


# --- SQLite snapshot & inventory ----------------------------------------------


def test_sqlite_snapshot_is_consistent_with_wal(tmp_path):
    src = tmp_path / "live.db"
    con = sqlite3.connect(src)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE t(x TEXT)")
    con.execute("INSERT INTO t VALUES('committed-in-wal')")
    con.commit()
    try:
        dest = tmp_path / "snap.db"
        inventory.snapshot_sqlite(src, dest)
        snap = sqlite3.connect(dest)
        try:
            assert snap.execute("SELECT x FROM t").fetchall() == [("committed-in-wal",)]
            assert snap.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        finally:
            snap.close()
    finally:
        con.close()


def test_build_plan_includes_and_excludes(tmp_path, monkeypatch):
    data = _make_tree(tmp_path)
    _set_env(monkeypatch, tmp_path, data)
    cfg = BackupConfig()
    plan = inventory.build_plan(
        cfg, root=tmp_path, data=data, staging_dir=data / "_backups/.staging"
    )
    logicals = {c.logical for c in plan.components}
    assert "data/sessions" in logicals
    assert "data/profiles" in logicals
    assert "data/projects" in logicals
    assert "config" in logicals
    assert ".env" in logicals
    assert "data/diagnostics" not in logicals
    assert "data/agent_dbs" not in logicals
    db_logicals = {d.logical for d in plan.databases}
    assert "data/aion.db" in db_logicals
    assert "data/agent_dbs/default/u1.db" in db_logicals

    cfg_core = BackupConfig(include_sessions=False)
    plan_core = inventory.build_plan(
        cfg_core, root=tmp_path, data=data, staging_dir=data / "_backups/.staging"
    )
    assert "data/sessions" not in {c.logical for c in plan_core.components}
    assert "sessions" in plan_core.excludes


# --- legacy portable archive --------------------------------------------------


def test_legacy_archive_and_restore_roundtrip(tmp_path, monkeypatch):
    data = _make_tree(tmp_path)
    _set_env(monkeypatch, tmp_path, data)
    arc = engine.create_legacy_archive(tmp_path / "out", root=tmp_path, data=data)
    assert arc.is_file()
    with tarfile.open(arc, "r:gz") as tf:
        names = tf.getnames()
    assert "data/aion.db" in names
    assert "data/sessions/s1/uploads/a.txt" in names
    assert not any("derived" in n for n in names)
    assert not any("diagnostics" in n for n in names)
    assert inventory.MANIFEST_NAME in names

    # mutate state, then restore from the archive
    con = sqlite3.connect(data / "aion.db")
    con.execute("UPDATE t SET x='changed'")
    con.commit()
    con.close()
    (data / "sessions/s1/uploads/a.txt").write_text("mutated", encoding="utf-8")
    (data / "sessions/s1/uploads/extra.txt").write_text("extra", encoding="utf-8")

    dry = restore_legacy_archive(arc, dry_run=True, root=tmp_path)
    assert dry["dry_run"] is True
    result = restore_legacy_archive(
        arc, dry_run=False, force=True, root=tmp_path, safety_snapshot=False
    )
    assert result["sqlite"] >= 2
    con = sqlite3.connect(data / "aion.db")
    assert con.execute("SELECT x FROM t").fetchall() == [("hello",)]
    con.close()
    assert (data / "sessions/s1/uploads/a.txt").read_text(encoding="utf-8") == "upload"
    # manifest is not extracted into the app root
    assert not (tmp_path / inventory.MANIFEST_NAME).exists()


def test_legacy_restore_rejects_path_traversal(tmp_path, monkeypatch):
    data = _make_tree(tmp_path)
    _set_env(monkeypatch, tmp_path, data)
    evil = tmp_path / "evil.tar.gz"
    with tarfile.open(evil, "w:gz") as tf:
        info = tarfile.TarInfo(name="../escape.txt")
        payload = b"nope"
        info.size = len(payload)
        tf.addfile(info, io.BytesIO(payload))
    with pytest.raises(RestoreError) as exc:
        restore_legacy_archive(evil, force=True, root=tmp_path, safety_snapshot=False)
    assert exc.value.code == "unsafe_path"


# --- lock ---------------------------------------------------------------------


def test_lock_prevents_concurrent_backup(tmp_path, monkeypatch):
    data = _make_tree(tmp_path)
    _set_env(monkeypatch, tmp_path, data)
    lock = engine.BackupLock()
    lock.acquire()
    try:
        cfg = BackupConfig(
            repo_password="longenough1", local_path=str(tmp_path / "repo")
        )
        with pytest.raises(engine.BackupAlreadyRunning):
            engine.run_backup(cfg, root=tmp_path, data=data)
    finally:
        lock.release()


def test_install_dir_syncs_mountpoint_in_place(tmp_path, monkeypatch):
    import errno

    from src.backup import restore as restore_mod

    src = tmp_path / "src"
    dest = tmp_path / "dest"
    (src / "sub").mkdir(parents=True)
    (src / "sub/a.txt").write_text("new", encoding="utf-8")
    dest.mkdir()
    (dest / "stale.txt").write_text("old", encoding="utf-8")
    (dest / "sub").mkdir()
    (dest / "sub/extra.txt").write_text("extra", encoding="utf-8")
    monkeypatch.setattr(
        restore_mod,
        "_is_mountpoint",
        lambda p: Path(p) == dest,
    )
    restore_mod._install_dir(src, dest, "tag")
    assert (dest / "sub/a.txt").read_text(encoding="utf-8") == "new"
    assert not (dest / "stale.txt").exists()
    assert not (dest / "sub/extra.txt").exists()

    # fallback when os.replace fails with EXDEV/EBUSY
    monkeypatch.setattr(
        restore_mod,
        "_is_mountpoint",
        lambda p: False,
    )
    dest2 = tmp_path / "dest2"
    dest2.mkdir()
    (dest2 / "stale2.txt").write_text("old", encoding="utf-8")
    real_replace = os.replace

    def flaky_replace(a, b):
        if Path(a) == dest2 or Path(b) == dest2:
            raise OSError(errno.EBUSY, "Device or resource busy")
        return real_replace(a, b)

    monkeypatch.setattr(restore_mod.os, "replace", flaky_replace)
    restore_mod._install_dir(src, dest2, "tag2")
    assert (dest2 / "sub/a.txt").read_text(encoding="utf-8") == "new"
    assert not (dest2 / "stale2.txt").exists()


# --- restic end-to-end (skipped when the binary is unavailable) ---------------


def _restic_cfg(tmp_path: Path) -> BackupConfig:
    return BackupConfig(
        enabled=True,
        local_path=str(tmp_path / "repo"),
        repo_password="testpassword123",
        restic_bin=_restic_bin() or "restic",
        keep_daily=1,
        keep_weekly=1,
        keep_monthly=1,
    )


@pytest.mark.skipif(_restic_bin() is None, reason="restic binary not available")
def test_restic_backup_retention_and_restore(tmp_path, monkeypatch):
    data = _make_tree(tmp_path)
    _set_env(monkeypatch, tmp_path, data)
    cfg = _restic_cfg(tmp_path)

    run1 = engine.run_backup(cfg, triggered_by="test", root=tmp_path, data=data)
    assert run1["status"] == "success"
    assert run1["snapshot_id"]
    snaps = restic.list_snapshots(cfg)
    assert len(snaps) == 1

    # a derived/cache file must not enter the snapshot
    (data / "sessions/s1/derived/new.txt").write_text("no", encoding="utf-8")
    (data / "sessions/s1/uploads/a.txt").write_text("second", encoding="utf-8")

    run2 = engine.run_backup(cfg, triggered_by="test", root=tmp_path, data=data)
    assert run2["status"] == "success"
    snaps = restic.list_snapshots(cfg)
    assert len(snaps) == 1, (
        "retention keep-daily=1 must prune the previous same-day snapshot"
    )

    status = engine.load_status()
    assert status["state"] == "success"
    assert status["last_run"]["snapshot_id"] == run2["snapshot_id"]

    # mutate and restore latest
    con = sqlite3.connect(data / "aion.db")
    con.execute("UPDATE t SET x='broken'")
    con.commit()
    con.close()
    (data / "sessions/s1/uploads/a.txt").write_text("broken", encoding="utf-8")
    restored = restore_restic_snapshot(
        "latest",
        force=True,
        root=tmp_path,
        cfg=cfg,
        safety_snapshot=False,
    )
    assert restored["sqlite"] >= 2
    assert (data / "sessions/s1/uploads/a.txt").read_text(encoding="utf-8") == "second"
    assert not (data / "sessions/s1/derived/new.txt").exists()
    con = sqlite3.connect(data / "aion.db")
    assert con.execute("SELECT x FROM t").fetchall() == [("hello",)]
    con.close()


@pytest.mark.skipif(_restic_bin() is None, reason="restic binary not available")
def test_restic_dry_run_lists_entries(tmp_path, monkeypatch):
    data = _make_tree(tmp_path)
    _set_env(monkeypatch, tmp_path, data)
    cfg = _restic_cfg(tmp_path)
    engine.run_backup(cfg, triggered_by="test", root=tmp_path, data=data)
    dry = restore_restic_snapshot("latest", dry_run=True, root=tmp_path, cfg=cfg)
    logicals = {e["logical"] for e in dry["entries"]}
    assert "data/sessions" in logicals
    assert "data/aion.db" in logicals


# --- routes -------------------------------------------------------------------


def test_admin_backup_routes_are_mapped():
    from src.access.admin_areas import route_requirement

    for method in ("GET", "PUT", "POST"):
        req = route_requirement(
            method, "/admin/backups/config" if method == "PUT" else "/admin/backups"
        )
        assert req is not None
        assert req.areas == ("settings",)


def test_admin_backup_config_endpoint_masks_secrets(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from src.api import admin_backups
    from src.api.auth_login import ChatAuthIdentity, require_admin_role
    from src.backup.config import ALL_KEYS

    for key in ALL_KEYS:
        monkeypatch.delenv(key, raising=False)
    fake_root = tmp_path / "root"
    fake_root.mkdir()
    (fake_root / ".env").write_text("", encoding="utf-8")
    fake_data = tmp_path / "data"
    fake_data.mkdir()
    monkeypatch.setattr(admin_backups, "repo_root", lambda: fake_root)
    monkeypatch.setattr(admin_backups, "data_dir", lambda: fake_data)
    monkeypatch.setattr(admin_backups, "reload_env_into_process", lambda: None)
    monkeypatch.setattr(admin_backups.engine, "load_status", lambda: {"state": "idle"})

    app = FastAPI()
    app.include_router(admin_backups.router)
    app.dependency_overrides[require_admin_role] = lambda: ChatAuthIdentity(
        user_row_id="u1", identifier="admin", via="chat_token", roles=["admin"]
    )

    # record_admin_action touches the DB/audit chain; unit-test the API shape only.
    async def _noop_record(**kwargs):
        return None

    monkeypatch.setattr(admin_backups, "record_admin_action", _noop_record)

    with TestClient(app) as client:
        res = client.get("/admin/backups")
        assert res.status_code == 200
        assert res.json()["config"]["enabled"] is False

        res = client.put(
            "/admin/backups/config",
            json={
                "enabled": False,
                "destination": "local",
                "local_path": str(tmp_path / "repo"),
                "repo_password": "supersecret123",
                "keep_daily": 5,
            },
        )
        assert res.status_code == 200, res.text
        cfg = res.json()["config"]
        assert cfg["repo_password_set"] is True
        assert "supersecret123" not in res.text
        assert cfg["keep_daily"] == 5

        runtime = (fake_data / "runtime.env").read_text(encoding="utf-8")
        assert "AION_BACKUP_REPO_PASSWORD=supersecret123" in runtime
        assert "AION_BACKUP_ENABLED=0" in runtime

        res = client.get("/admin/backups")
        assert res.json()["config"]["repo_password_set"] is True
        assert "supersecret123" not in res.text

        # password preserved when the UI sends the form again empty
        res = client.put(
            "/admin/backups/config",
            json={
                "enabled": True,
                "destination": "local",
                "local_path": str(tmp_path / "repo"),
                "repo_password": None,
            },
        )
        assert res.status_code == 200, res.text
        assert res.json()["config"]["enabled"] is True
        assert res.json()["config"]["repo_password_set"] is True

        # weak password rejected
        res = client.put("/admin/backups/config", json={"repo_password": "short"})
        assert res.status_code == 400
        assert res.json()["detail"]["code"] == "weak_password"
