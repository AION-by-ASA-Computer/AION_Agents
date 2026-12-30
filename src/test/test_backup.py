"""Tests for automated backups (inventory, snapshots, restic, restore, admin API)."""

from __future__ import annotations

import dataclasses
import io
import json
import os
import shutil
import sqlite3
import subprocess
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.backup import archive_crypto, engine, inventory, restic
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
    (data / "runtime.env").write_text(
        "AION_X=1\nAION_BACKUP_REPO_PASSWORD=archive-secret-value\n",
        encoding="utf-8",
    )
    (root / "config").mkdir(parents=True, exist_ok=True)
    (root / "config/c.yaml").write_text("k: v\n", encoding="utf-8")
    (root / ".env").write_text(
        "AION_Y=2\nAION_CREDENTIAL_ENCRYPTION_KEY=secret-marker-donotexpose\n",
        encoding="utf-8",
    )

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
    monkeypatch.setenv("AION_CREDENTIAL_ENCRYPTION_KEY", "11" * 32)
    monkeypatch.setenv("AION_BACKUP_ARCHIVE_KEEP", "5")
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


def test_config_validation_and_secret_preservation(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    _set_env(monkeypatch, tmp_path, data)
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
    assert (
        validate_config(
            BackupConfig(
                enabled=True, schedule_cron="0 2 * * 7", repo_password="longenough1"
            )
        )
        is None
    )
    # Local repositories must stay under data/_backups (not in sessions/arbitrary paths).
    assert (
        validate_config(
            BackupConfig(
                enabled=True,
                local_path=str(data / "sessions/s1/uploads/evil"),
                repo_password="longenough1",
            )
        )
        == "invalid_local_path"
    )
    assert (
        validate_config(
            BackupConfig(
                enabled=True,
                local_path=str(tmp_path / "elsewhere"),
                repo_password="longenough1",
            )
        )
        == "invalid_local_path"
    )
    assert (
        validate_config(
            BackupConfig(
                enabled=True,
                local_path=str(data / "_backups/repo"),
                repo_password="longenough1",
            )
        )
        is None
    )
    assert (
        validate_config(BackupConfig(enabled=True, repo_password="longenough1")) is None
    )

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


def test_env_file_password_quotes_roundtrip_and_mode(tmp_path):
    from src.runtime.env_sync import parse_env_file, write_env_file

    path = tmp_path / "runtime.env"
    password = '"pa\'ss word "'
    write_env_file(
        path,
        {
            "AION_BACKUP_REPO_PASSWORD": password,
            "AION_BACKUP_SCHEDULE_CRON": "0 2 * * *",
        },
    )
    assert (path.stat().st_mode & 0o777) == 0o600
    parsed = parse_env_file(path)
    assert parsed["AION_BACKUP_REPO_PASSWORD"] == password
    assert parsed["AION_BACKUP_SCHEDULE_CRON"] == "0 2 * * *"


def test_backup_settings_are_env_only_in_generic_settings_api():
    from src.api import settings_api

    assert any(
        "AION_BACKUP_RESTIC_BIN".startswith(p) for p in settings_api._ENV_ONLY_PREFIXES
    )
    assert any(
        "AION_CHAT_AUTH_SECRET".startswith(p) for p in settings_api._ENV_ONLY_PREFIXES
    )


# --- archive crypto -----------------------------------------------------------


def test_archive_crypto_roundtrip_and_tamper(tmp_path, monkeypatch):
    monkeypatch.setattr(archive_crypto, "CHUNK_SIZE", 1024)
    src = tmp_path / "plain.bin"
    payload = (b"abcdefghij" * 700) + b"tail"
    src.write_bytes(payload)
    enc = tmp_path / "out.enc"
    archive_crypto.encrypt_file(src, enc, "strong-password")
    assert archive_crypto.is_encrypted_file(enc)
    assert payload[:200] not in enc.read_bytes()
    dec = tmp_path / "dec.bin"
    archive_crypto.decrypt_file(enc, dec, "strong-password")
    assert dec.read_bytes() == payload

    with pytest.raises(archive_crypto.ArchiveCryptoError) as exc:
        archive_crypto.decrypt_file(enc, tmp_path / "bad.bin", "wrong-password")
    assert exc.value.code == "archive_decrypt_failed"

    tampered = bytearray(enc.read_bytes())
    tampered[-5] ^= 0x01
    bad = tmp_path / "tampered.enc"
    bad.write_bytes(bytes(tampered))
    with pytest.raises(archive_crypto.ArchiveCryptoError):
        archive_crypto.decrypt_file(bad, tmp_path / "bad2.bin", "strong-password")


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
    assert "derived" not in plan.excludes
    db_logicals = {d.logical for d in plan.databases}
    assert "data/aion.db" in db_logicals
    assert "data/agent_dbs/default/u1.db" in db_logicals

    cfg_core = BackupConfig(include_sessions=False)
    plan_core = inventory.build_plan(
        cfg_core, root=tmp_path, data=data, staging_dir=data / "_backups/.staging"
    )
    assert "data/sessions" not in {c.logical for c in plan_core.components}
    # Only the sessions of projects: a plugin may have the same name.
    skipped = inventory.iter_tar_excluded
    assert skipped(("data", "projects", "p", "sessions"), plan_core.excludes)
    assert not skipped(("data", "projects", "p", "sessions"), plan.excludes)
    assert not skipped(("config", "plugins", "sessions"), plan_core.excludes)
    assert skipped(("data", "agent_plugins", "staging", "x"), plan.excludes)


# --- plugins --------------------------------------------------------------------


def _plugin(root: Path, pid: str, skill: str = "", text: str = "", server: str = ""):
    """A plugin of the organisation, as the panel writes it."""
    folder = root / "config/plugins" / pid
    files = {".claude-plugin/plugin.json": json.dumps({"name": pid})}
    if skill:
        files[f"skills/{skill}/SKILL.md"] = f"---\nname: {skill}\n---\n{text}"
    if server:
        files[f"servers/{server}/server.py"] = text
        files["aion.json"] = json.dumps({"mcp_servers": [server]})
    for name, content in files.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(content, encoding="utf-8")


def _skill(root: Path, name: str) -> str | None:
    from src.skill_registry import SkillRegistry

    nowhere = str(root / "nowhere")
    return SkillRegistry(str(root / "config/skills"), nowhere, nowhere).get_skill(name)


def _legacy_round_trip(root: Path, data: Path, change) -> dict:
    arc = engine.create_legacy_archive(root / "out", root=root, data=data)
    change()
    return restore_legacy_archive(arc, force=True, root=root, safety_snapshot=False)


def test_code_of_servers_the_image_lacks_is_in_the_backup(tmp_path, monkeypatch):
    """The customer's, the uploaded and the no longer shipped ones; AION's come back
    with the image, installed libraries are not copied."""
    data = _make_tree(tmp_path)
    _set_env(monkeypatch, tmp_path, data)
    for name in ("charts", "crm", "custom/up", "plane_mcp", "crm/node_modules/x"):
        (tmp_path / "mcp_servers" / name).mkdir(parents=True)
        (tmp_path / "mcp_servers" / name / "server.py").write_text(name)
    (tmp_path / "config_std/plugins/aion/servers/charts").mkdir(parents=True)
    (tmp_path / "mcp_servers/.aion-own-servers.json").write_text("{}")
    arc = engine.create_legacy_archive(tmp_path / "out", root=tmp_path, data=data)
    names = restore_legacy_archive(arc, dry_run=True, root=tmp_path)["members"]
    code = {n for n in names if n.startswith("mcp_servers/") and "." in Path(n).name}
    assert code == {
        "mcp_servers/.aion-own-servers.json",
        "mcp_servers/crm/server.py",
        "mcp_servers/custom/up/server.py",
        "mcp_servers/plane_mcp/server.py",
    }


def test_restore_of_a_backup_older_than_plugins(tmp_path, monkeypatch):
    """The skill was a file and is now in a plugin with a newer text: the one of the
    backup is used, the other can be found again. Newer plugins stay."""
    data = _make_tree(tmp_path)
    _set_env(monkeypatch, tmp_path, data)
    old = tmp_path / "config/skills/prices.md"
    old.parent.mkdir()
    old.write_text("---\nname: prices\n---\nOLD")

    def change():
        old.unlink()
        _plugin(tmp_path, "prices", "prices", "NEW")
        _plugin(tmp_path, "later", "later", "LATER")

    done = _legacy_round_trip(tmp_path, data, change)
    assert _skill(tmp_path, "prices") == "OLD" and _skill(tmp_path, "later") == "LATER"
    assert "plugins/prices/skills/prices" in done["set_aside"]
    assert not (tmp_path / "config/plugins/prices").exists()
    (kept,) = (data / "retired").rglob("prices/SKILL.md")
    assert kept.read_text().endswith("NEW")


def test_restore_puts_moved_parts_back_in_their_plugin(tmp_path, monkeypatch):
    """A skill and a server moved to other plugins after the backup are not there
    twice; the plugin that also has something of its own keeps it."""
    data = _make_tree(tmp_path)
    _set_env(monkeypatch, tmp_path, data)
    _plugin(tmp_path, "sales", "prices", "OLD", server="crm")

    def change():
        shutil.rmtree(tmp_path / "config/plugins/sales")
        _plugin(tmp_path, "desk", "prices", "NEW", server="crm")
        _plugin(tmp_path, "desk", "notes", "NOTES")

    done = _legacy_round_trip(tmp_path, data, change)
    assert set(done["set_aside"]) == {
        "plugins/desk/skills/prices",
        "plugins/desk/servers/crm",
    }
    assert _skill(tmp_path, "prices") == "OLD" and _skill(tmp_path, "notes") == "NOTES"
    desk = tmp_path / "config/plugins/desk/aion.json"
    assert json.loads(desk.read_text())["mcp_servers"] == []
    # Nothing moved since: a second restore of the same state moves nothing.
    assert _legacy_round_trip(tmp_path, data, lambda: None)["set_aside"] == []


@pytest.mark.skipif(_restic_bin() is None, reason="restic not installed")
def test_restic_snapshots_with_plugins(tmp_path, monkeypatch):
    """Incremental backups: the older snapshot, from before plugins, and the newer
    one each give back their own state, with the sessions left out."""
    # Retention keeps one snapshot a day: here both are made today.
    monkeypatch.setattr(restic, "forget_prune", lambda cfg: {})
    data = _make_tree(tmp_path)
    _set_env(monkeypatch, tmp_path, data)
    cfg = dataclasses.replace(_restic_cfg(tmp_path, data), include_sessions=False)
    old = tmp_path / "config/skills/prices.md"
    old.parent.mkdir()
    old.write_text("---\nname: prices\n---\nOLD")
    engine.run_backup(cfg, root=tmp_path, data=data)
    old.unlink()
    _plugin(tmp_path, "sessions", "prices", "NEW", server="crm")
    (tmp_path / "mcp_servers/crm").mkdir(parents=True)
    (tmp_path / "mcp_servers/crm/server.py").write_text("edited")
    engine.run_backup(cfg, root=tmp_path, data=data)
    snaps = sorted(restic.list_snapshots(cfg), key=lambda s: s["time"])
    assert len(snaps) == 2

    def restore(snapshot):
        return restore_restic_snapshot(
            snapshot["id"], force=True, root=tmp_path, cfg=cfg, safety_snapshot=False
        )

    assert "plugins/sessions/skills/prices" in restore(snaps[0])["set_aside"]
    assert _skill(tmp_path, "prices") == "OLD"
    shutil.rmtree(tmp_path / "mcp_servers")
    assert restore(snaps[-1])["set_aside"] == ["skills/prices.md"]
    assert _skill(tmp_path, "prices") == "NEW"
    assert (tmp_path / "mcp_servers/crm/server.py").read_text() == "edited"


# --- legacy portable archive --------------------------------------------------


def test_legacy_archive_is_encrypted_and_restores(tmp_path, monkeypatch):
    data = _make_tree(tmp_path)
    _set_env(monkeypatch, tmp_path, data)
    arc = engine.create_legacy_archive(tmp_path / "out", root=tmp_path, data=data)
    assert arc.is_file()
    assert arc.name.endswith(".tar.gz.enc")
    raw = arc.read_bytes()
    assert b"secret-marker-donotexpose" not in raw
    assert b"archive-secret-value" not in raw
    assert b"upload" not in raw

    dry = restore_legacy_archive(arc, dry_run=True, root=tmp_path)
    names = dry["members"]
    assert "data/aion.db" in names
    assert "data/sessions/s1/uploads/a.txt" in names
    assert "data/sessions/s1/derived/d.txt" in names
    assert "data/projects/proj1/context/derived/y.txt" in names
    assert not any("diagnostics" in n for n in names)
    assert inventory.MANIFEST_NAME in names

    # mutate state, then restore from the archive
    con = sqlite3.connect(data / "aion.db")
    con.execute("UPDATE t SET x='changed'")
    con.commit()
    con.close()
    (data / "sessions/s1/uploads/a.txt").write_text("mutated", encoding="utf-8")
    (data / "sessions/s1/uploads/extra.txt").write_text("extra", encoding="utf-8")
    (data / "sessions/s1/derived/d.txt").unlink()

    result = restore_legacy_archive(
        arc, dry_run=False, force=True, root=tmp_path, safety_snapshot=False
    )
    assert result["sqlite"] >= 2
    con = sqlite3.connect(data / "aion.db")
    assert con.execute("SELECT x FROM t").fetchall() == [("hello",)]
    con.close()
    assert (data / "sessions/s1/uploads/a.txt").read_text(encoding="utf-8") == "upload"
    assert (data / "sessions/s1/uploads/extra.txt").exists(), (
        "restore must merge, not replace folders"
    )
    assert (data / "sessions/s1/derived/d.txt").read_text(encoding="utf-8") == "derived"
    assert not (tmp_path / inventory.MANIFEST_NAME).exists()

    # wrong archive password fails cleanly
    monkeypatch.setenv("AION_CREDENTIAL_ENCRYPTION_KEY", "22" * 32)
    with pytest.raises(RestoreError) as exc:
        restore_legacy_archive(arc, force=True, root=tmp_path, safety_snapshot=False)
    assert exc.value.code == "archive_decrypt_failed"


def test_legacy_archive_retention_and_fatal_missing_db(tmp_path, monkeypatch):
    data = _make_tree(tmp_path)
    _set_env(monkeypatch, tmp_path, data)
    out = tmp_path / "out"
    times = iter(
        ["20260101_000001", "20260101_000002", "20260101_000003", "20260101_000004"]
    )
    monkeypatch.setattr(engine.time, "strftime", lambda fmt: next(times))
    monkeypatch.setenv("AION_BACKUP_ARCHIVE_KEEP", "2")
    for _ in range(3):
        engine.create_legacy_archive(out, root=tmp_path, data=data)
    archives = sorted(p.name for p in out.glob("aion_backup_*.tar.gz.enc"))
    assert len(archives) == 2
    assert "20260101_000001" not in "".join(archives)
    assert "20260101_000003" in "".join(archives)

    (data / "aion.db").unlink()
    with pytest.raises(engine.BackupError) as exc:
        engine.create_legacy_archive(out, root=tmp_path, data=data)
    assert exc.value.code == "primary_database_missing"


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


# --- lock, merge, restore safety ----------------------------------------------


def test_flock_lock_ignores_stale_pid_file(tmp_path, monkeypatch):
    data = _make_tree(tmp_path)
    _set_env(monkeypatch, tmp_path, data)
    lock_path = engine.lock_path()
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path.write_text(
        json.dumps({"pid": 999999, "started_at": "old"}), encoding="utf-8"
    )
    assert engine.backup_running() is False
    lock = engine.BackupLock()
    lock.acquire()
    try:
        assert engine.backup_running() is True
        with pytest.raises(engine.BackupAlreadyRunning):
            engine.BackupLock().acquire()
    finally:
        lock.release()
    assert engine.backup_running() is False


def test_lock_prevents_concurrent_backup(tmp_path, monkeypatch):
    data = _make_tree(tmp_path)
    _set_env(monkeypatch, tmp_path, data)
    lock = engine.BackupLock()
    lock.acquire()
    try:
        cfg = BackupConfig(
            repo_password="longenough1",
            local_path=str(data / "_backups/repo"),
        )
        with pytest.raises(engine.BackupAlreadyRunning):
            engine.run_backup(cfg, root=tmp_path, data=data)
    finally:
        lock.release()


def test_install_dir_merges_and_preserves_symlinks(tmp_path, monkeypatch):
    from src.backup import restore as restore_mod

    src = tmp_path / "src"
    dest = tmp_path / "dest"
    (src / "sub").mkdir(parents=True)
    (src / "sub/a.txt").write_text("new", encoding="utf-8")
    (src / "same.txt").write_text("new", encoding="utf-8")
    os.symlink(str(tmp_path / "outside-secret"), src / "link")
    os.symlink(str(tmp_path / "does-not-exist"), src / "broken_link")
    dest.mkdir()
    (dest / "stale.txt").write_text("old", encoding="utf-8")
    (dest / "same.txt").write_text("old", encoding="utf-8")
    (dest / "sub").mkdir()
    (dest / "sub/extra.txt").write_text("extra", encoding="utf-8")
    outside = tmp_path / "outside-secret"
    outside.write_text("TOPSECRET", encoding="utf-8")
    os.symlink(str(outside), dest / "sub/a.txt")  # malicious symlink in destination

    restore_mod._install_dir(src, dest, "tag")
    assert (dest / "sub/a.txt").read_text(encoding="utf-8") == "new"
    assert not (dest / "sub/a.txt").is_symlink()
    assert outside.read_text(encoding="utf-8") == "TOPSECRET"
    assert (dest / "sub/extra.txt").read_text(encoding="utf-8") == "extra"
    assert (dest / "stale.txt").read_text(encoding="utf-8") == "old"
    assert (dest / "same.txt").read_text(encoding="utf-8") == "new"
    assert (dest / "link").is_symlink()
    assert os.readlink(dest / "link") == str(tmp_path / "outside-secret")
    assert (dest / "broken_link").is_symlink()


def test_restore_refuses_when_backup_lock_held(tmp_path, monkeypatch):
    data = _make_tree(tmp_path)
    _set_env(monkeypatch, tmp_path, data)
    arc = engine.create_legacy_archive(tmp_path / "out", root=tmp_path, data=data)
    lock = engine.BackupLock()
    lock.acquire()
    try:
        with pytest.raises(RestoreError) as exc:
            restore_legacy_archive(
                arc, force=True, root=tmp_path, safety_snapshot=False
            )
        assert exc.value.code == "backup_running"
    finally:
        lock.release()


def test_restore_aborts_when_safety_snapshot_fails(tmp_path, monkeypatch):
    data = _make_tree(tmp_path)
    _set_env(monkeypatch, tmp_path, data)
    arc = engine.create_legacy_archive(tmp_path / "out", root=tmp_path, data=data)
    con = sqlite3.connect(data / "aion.db")
    con.execute("UPDATE t SET x='mutated'")
    con.commit()
    con.close()

    from src.backup import restore as restore_mod

    def _boom(*args, **kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr(restore_mod, "create_legacy_archive", _boom)
    with pytest.raises(RestoreError) as exc:
        restore_legacy_archive(arc, force=True, root=tmp_path, safety_snapshot=True)
    assert exc.value.code == "safety_snapshot_failed"
    con = sqlite3.connect(data / "aion.db")
    assert con.execute("SELECT x FROM t").fetchall() == [("mutated",)]
    con.close()
    assert engine.backup_running() is False


# --- restic wrapper unit tests ------------------------------------------------


def test_restic_exit_code_3_is_success_with_warning(monkeypatch):
    summary = json.dumps(
        {"message_type": "summary", "snapshot_id": "abc", "data_added": 10}
    )

    def fake_run(cfg, args, **kwargs):
        return SimpleNamespace(
            returncode=3, stdout=summary + "\n", stderr="permission denied"
        )

    monkeypatch.setattr(restic, "_run", fake_run)
    res = restic.backup_snapshot(BackupConfig(), ["data"])
    assert res["snapshot_id"] == "abc"
    assert res["exit_code"] == 3
    assert "permission denied" in res["warning"]


def test_restic_timeout_raises_restic_error(monkeypatch):
    def fake_run(*args, **kwargs):
        raise subprocess.TimeoutExpired("restic", 1)

    monkeypatch.setattr(restic.subprocess, "run", fake_run)
    with pytest.raises(restic.ResticError) as exc:
        restic._run(BackupConfig(), ["backup"], timeout=1)
    assert exc.value.code == "restic_timeout"


def test_restic_forget_uses_group_by_host_tags(monkeypatch):
    captured: dict = {}

    def fake_run(cfg, args, **kwargs):
        captured["args"] = list(args)
        captured["timeout"] = kwargs.get("timeout")
        return SimpleNamespace(returncode=0, stdout="[]", stderr="")

    monkeypatch.setattr(restic, "_run", fake_run)
    restic.forget_prune(BackupConfig(keep_daily=7, keep_weekly=4, keep_monthly=12))
    args = captured["args"]
    idx = args.index("--group-by")
    assert args[idx + 1] == "host,tags"
    assert captured["timeout"] and captured["timeout"] > 0


def test_cron_day_of_week_conversion():
    from apscheduler.triggers.cron import CronTrigger

    from src.runtime.cron_expression import expand_cron_dow

    assert expand_cron_dow("0") == "sun"
    assert expand_cron_dow("7") == "sun"
    assert expand_cron_dow("1-5") == "mon,tue,wed,thu,fri"
    assert expand_cron_dow("*/2") == "sun,tue,thu,sat"
    assert expand_cron_dow("mon") == "mon"
    trigger = CronTrigger(
        timezone="UTC",
        minute="0",
        hour="2",
        day="*",
        month="*",
        day_of_week=expand_cron_dow("0"),
    )
    assert trigger is not None


# --- restic end-to-end (skipped when the binary is unavailable) ---------------


def _restic_cfg(tmp_path: Path, data: Path, name: str = "repo") -> BackupConfig:
    return BackupConfig(
        enabled=True,
        local_path=str(data / "_backups" / name),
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
    secret_link = data / "sessions/s1/uploads/secret_link"
    broken_link = data / "sessions/s1/uploads/broken_link"
    os.symlink(str(tmp_path / ".env"), secret_link)
    os.symlink(str(tmp_path / "missing-target"), broken_link)
    cfg = _restic_cfg(tmp_path, data)

    run1 = engine.run_backup(cfg, triggered_by="test", root=tmp_path, data=data)
    assert run1["status"] == "success"
    assert run1["snapshot_id"]
    assert run1["check_error"] is None
    assert run1["backup_exit_code"] == 0
    snaps = restic.list_snapshots(cfg)
    assert len(snaps) == 1

    (data / "sessions/s1/uploads/a.txt").write_text("second", encoding="utf-8")
    (data / "sessions/s1/derived/d.txt").write_text("derived-second", encoding="utf-8")

    run2 = engine.run_backup(cfg, triggered_by="test", root=tmp_path, data=data)
    assert run2["status"] == "success"
    snaps = restic.list_snapshots(cfg)
    assert len(snaps) == 1, (
        "retention keep-daily=1 must prune the previous same-day snapshot"
    )

    # mutate state, add an extra file that must survive the merge restore
    con = sqlite3.connect(data / "aion.db")
    con.execute("UPDATE t SET x='broken'")
    con.commit()
    con.close()
    (data / "sessions/s1/uploads/a.txt").write_text("broken", encoding="utf-8")
    extra = data / "sessions/s1/uploads/created_after_backup.txt"
    extra.write_text("keep-me", encoding="utf-8")
    derived_extra = data / "sessions/s1/derived/extra.txt"
    derived_extra.write_text("keep-derived", encoding="utf-8")
    secret_link.unlink()
    broken_link.unlink()

    restored = restore_restic_snapshot(
        "latest",
        force=True,
        root=tmp_path,
        cfg=cfg,
        safety_snapshot=False,
    )
    assert restored["sqlite"] >= 2
    assert (data / "sessions/s1/uploads/a.txt").read_text(encoding="utf-8") == "second"
    assert (data / "sessions/s1/derived/d.txt").read_text(
        encoding="utf-8"
    ) == "derived-second"
    assert extra.exists() and extra.read_text(encoding="utf-8") == "keep-me"
    assert derived_extra.exists()
    assert secret_link.is_symlink()
    assert os.readlink(secret_link) == str(tmp_path / ".env")
    assert broken_link.is_symlink()
    assert os.readlink(broken_link) == str(tmp_path / "missing-target")
    con = sqlite3.connect(data / "aion.db")
    assert con.execute("SELECT x FROM t").fetchall() == [("hello",)]
    con.close()


@pytest.mark.skipif(_restic_bin() is None, reason="restic binary not available")
def test_restic_dry_run_lists_entries(tmp_path, monkeypatch):
    data = _make_tree(tmp_path)
    _set_env(monkeypatch, tmp_path, data)
    cfg = _restic_cfg(tmp_path, data)
    engine.run_backup(cfg, triggered_by="test", root=tmp_path, data=data)
    dry = restore_restic_snapshot("latest", dry_run=True, root=tmp_path, cfg=cfg)
    logicals = {e["logical"] for e in dry["entries"]}
    assert "data/sessions" in logicals
    assert "data/aion.db" in logicals


@pytest.mark.skipif(_restic_bin() is None, reason="restic binary not available")
def test_restic_password_rotation(tmp_path, monkeypatch):
    data = _make_tree(tmp_path)
    _set_env(monkeypatch, tmp_path, data)
    old_cfg = _restic_cfg(tmp_path, data, name="rotate-repo")
    engine.run_backup(old_cfg, triggered_by="test", root=tmp_path, data=data)
    assert len(restic.list_snapshots(old_cfg)) == 1
    new_password = "newpassword456"
    assert restic.change_password(old_cfg, new_password) is True

    new_cfg = BackupConfig(
        enabled=True,
        local_path=str(data / "_backups/rotate-repo"),
        repo_password=new_password,
        restic_bin=_restic_bin() or "restic",
    )
    assert len(restic.list_snapshots(new_cfg)) == 1
    with pytest.raises(restic.ResticError):
        restic.list_snapshots(old_cfg, allow_missing=False)


@pytest.mark.skipif(_restic_bin() is None, reason="restic binary not available")
def test_restic_retention_when_paths_change(tmp_path, monkeypatch):
    data = _make_tree(tmp_path)
    _set_env(monkeypatch, tmp_path, data)
    cfg = _restic_cfg(tmp_path, data, name="paths-repo")
    extra_dir = data / "extra_top_dir"
    extra_dir.mkdir()
    (extra_dir / "f.txt").write_text("one", encoding="utf-8")
    engine.run_backup(cfg, triggered_by="test", root=tmp_path, data=data)
    assert len(restic.list_snapshots(cfg)) == 1
    shutil.rmtree(extra_dir)
    other_dir = data / "another_top_dir"
    other_dir.mkdir()
    (other_dir / "f.txt").write_text("two", encoding="utf-8")
    engine.run_backup(cfg, triggered_by="test", root=tmp_path, data=data)
    assert len(restic.list_snapshots(cfg)) == 1


# --- admin API & routes -------------------------------------------------------


def test_admin_backup_routes_are_superadmin():
    from src.access.admin_areas import route_requirement

    for method in ("GET", "PUT", "POST"):
        req = route_requirement(
            method, "/admin/backups/config" if method == "PUT" else "/admin/backups"
        )
        assert req is not None
        assert req.kind == "superadmin"


def test_admin_backup_password_change_rotates_repo(tmp_path, monkeypatch):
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
    monkeypatch.setenv("AION_DATA_DIR", str(fake_data))
    monkeypatch.setattr(admin_backups, "repo_root", lambda: fake_root)
    monkeypatch.setattr(admin_backups, "data_dir", lambda: fake_data)
    monkeypatch.setattr(admin_backups, "reload_env_into_process", lambda: None)
    monkeypatch.setattr(admin_backups.engine, "load_status", lambda: {"state": "idle"})
    monkeypatch.setattr(admin_backups.scheduler, "reload_backup_schedule", lambda: None)

    async def _noop_record(**kwargs):
        return None

    monkeypatch.setattr(admin_backups, "record_admin_action", _noop_record)

    rotated: dict = {}
    monkeypatch.setattr(admin_backups.restic, "repo_exists", lambda cfg: True)

    def _fake_rotate(cfg, new_password):
        rotated["old"] = cfg.repo_password
        rotated["new"] = new_password
        return True

    monkeypatch.setattr(admin_backups.restic, "change_password", _fake_rotate)

    app = FastAPI()
    app.include_router(admin_backups.router)
    app.dependency_overrides[require_admin_role] = lambda: ChatAuthIdentity(
        user_row_id="u1", identifier="admin", via="chat_token", roles=["admin"]
    )
    base = {
        "enabled": False,
        "destination": "local",
        "local_path": str(fake_data / "_backups/repo"),
    }
    with TestClient(app) as client:
        res = client.put(
            "/admin/backups/config", json={**base, "repo_password": "oldpassword123"}
        )
        assert res.status_code == 200, res.text
        res = client.put(
            "/admin/backups/config", json={**base, "repo_password": "newpassword456"}
        )
        assert res.status_code == 200, res.text
        assert rotated == {"old": "oldpassword123", "new": "newpassword456"}

        # rotation failure rejects the change and keeps old password
        def _fail(cfg, new_password):
            raise restic.ResticError("restic_password_change_failed", "nope")

        monkeypatch.setattr(admin_backups.restic, "change_password", _fail)
        res = client.put(
            "/admin/backups/config", json={**base, "repo_password": "anotherpassword"}
        )
        assert res.status_code == 409
        assert res.json()["detail"]["code"] == "restic_password_change_failed"
        res = client.get("/admin/backups")
        assert res.json()["config"]["repo_password_set"] is True
        runtime = (fake_data / "runtime.env").read_text(encoding="utf-8")
        assert "newpassword456" in runtime
        assert "anotherpassword" not in runtime


def test_admin_backup_config_endpoint_masks_secrets(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from src.api import admin_backups
    from src.api.auth_login import ChatAuthIdentity, require_admin_role
    from src.backup.config import ALL_KEYS

    recorded: list[dict] = []

    for key in ALL_KEYS:
        monkeypatch.delenv(key, raising=False)
    fake_root = tmp_path / "root"
    fake_root.mkdir()
    (fake_root / ".env").write_text("", encoding="utf-8")
    fake_data = tmp_path / "data"
    fake_data.mkdir()
    monkeypatch.setenv("AION_DATA_DIR", str(fake_data))
    monkeypatch.setattr(admin_backups, "repo_root", lambda: fake_root)
    monkeypatch.setattr(admin_backups, "data_dir", lambda: fake_data)
    monkeypatch.setattr(admin_backups, "reload_env_into_process", lambda: None)
    monkeypatch.setattr(admin_backups.engine, "load_status", lambda: {"state": "idle"})

    app = FastAPI()
    app.include_router(admin_backups.router)
    app.dependency_overrides[require_admin_role] = lambda: ChatAuthIdentity(
        user_row_id="u1", identifier="admin", via="chat_token", roles=["admin"]
    )

    async def _noop_record(**kwargs):
        recorded.append(kwargs)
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
                "local_path": str(fake_data / "_backups/repo"),
                "repo_password": "supersecret123",
                "keep_daily": 5,
            },
        )
        assert res.status_code == 200, res.text
        cfg = res.json()["config"]
        assert cfg["repo_password_set"] is True
        assert "supersecret123" not in res.text
        assert cfg["keep_daily"] == 5
        audit_update = recorded[-1]
        assert audit_update["operation"] == "backup.settings.update"
        assert audit_update["payload"]["destination"] == "local"
        assert audit_update["payload"]["local_path"] == str(fake_data / "_backups/repo")
        assert "supersecret123" not in json.dumps(audit_update)

        runtime = (fake_data / "runtime.env").read_text(encoding="utf-8")
        assert "AION_BACKUP_REPO_PASSWORD=supersecret123" in runtime
        assert "AION_BACKUP_ENABLED=0" in runtime
        assert (fake_data / "runtime.env").stat().st_mode & 0o777 == 0o600

        res = client.get("/admin/backups")
        assert res.json()["config"]["repo_password_set"] is True
        assert "supersecret123" not in res.text

        res = client.put(
            "/admin/backups/config",
            json={
                "enabled": True,
                "destination": "local",
                "local_path": str(fake_data / "_backups/repo"),
                "repo_password": None,
            },
        )
        assert res.status_code == 200, res.text
        assert res.json()["config"]["enabled"] is True
        assert res.json()["config"]["repo_password_set"] is True

        res = client.put("/admin/backups/config", json={"repo_password": "short"})
        assert res.status_code == 400
        assert res.json()["detail"]["code"] == "weak_password"

        res = client.put(
            "/admin/backups/config",
            json={"local_path": str(fake_data / "sessions/s1/uploads/evil")},
        )
        assert res.status_code == 400
        assert res.json()["detail"]["code"] == "invalid_local_path"


def test_archive_fallback_key_file_when_no_env_key(tmp_path, monkeypatch):
    data = _make_tree(tmp_path)
    _set_env(monkeypatch, tmp_path, data)
    for key in (
        "AION_BACKUP_ARCHIVE_PASSWORD",
        "AION_BACKUP_REPO_PASSWORD",
        "AION_CREDENTIAL_ENCRYPTION_KEY",
    ):
        monkeypatch.delenv(key, raising=False)
    arc = engine.create_legacy_archive(tmp_path / "out", root=tmp_path, data=data)
    key_file = data / "_backups/.archive.key"
    assert key_file.is_file()
    assert key_file.stat().st_mode & 0o777 == 0o600
    # default backup fails without a key, but the generated key file lets restore work
    dry = restore_legacy_archive(arc, dry_run=True, root=tmp_path)
    assert "data/aion.db" in dry["members"]


def test_restore_proceeds_with_missing_or_corrupt_database(tmp_path, monkeypatch):
    data = _make_tree(tmp_path)
    _set_env(monkeypatch, tmp_path, data)
    arc = engine.create_legacy_archive(tmp_path / "out", root=tmp_path, data=data)

    # missing database
    (data / "aion.db").unlink(missing_ok=True)
    res = restore_legacy_archive(arc, force=True, root=tmp_path, safety_snapshot=True)
    assert res["safety_snapshot"] and str(res["safety_snapshot"]).endswith(".enc")
    con = sqlite3.connect(data / "aion.db")
    assert con.execute("SELECT x FROM t").fetchall() == [("hello",)]
    con.close()
    sidecar = Path(res["safety_snapshot"].replace(".tar.gz.enc", ".manifest.json"))
    safety_manifest = json.loads(sidecar.read_text(encoding="utf-8"))
    assert "primary_database_missing" in safety_manifest["warnings"]

    # corrupt database
    (data / "aion.db").write_bytes(b"this is not a sqlite database")
    res2 = restore_legacy_archive(arc, force=True, root=tmp_path, safety_snapshot=True)
    assert res2["safety_snapshot"]
    con = sqlite3.connect(data / "aion.db")
    assert con.execute("SELECT x FROM t").fetchall() == [("hello",)]
    con.close()
    sidecar2 = Path(res2["safety_snapshot"].replace(".tar.gz.enc", ".manifest.json"))
    safety_manifest2 = json.loads(sidecar2.read_text(encoding="utf-8"))
    assert any(w.startswith("sqlite_raw_copy:") for w in safety_manifest2["warnings"])


def test_restore_does_not_follow_file_symlink_to_database(tmp_path, monkeypatch):
    data = _make_tree(tmp_path)
    _set_env(monkeypatch, tmp_path, data)
    arc = engine.create_legacy_archive(tmp_path / "out", root=tmp_path, data=data)
    upload = data / "sessions/s1/uploads/a.txt"
    upload.unlink()
    os.symlink("../../../aion.db", upload)
    assert upload.resolve() == (data / "aion.db").resolve()

    restore_legacy_archive(arc, force=True, root=tmp_path, safety_snapshot=False)
    assert not upload.is_symlink()
    assert upload.read_text(encoding="utf-8") == "upload"
    con = sqlite3.connect(data / "aion.db")
    try:
        assert con.execute("SELECT x FROM t").fetchall() == [("hello",)]
    finally:
        con.close()


def test_restore_does_not_follow_intermediate_directory_symlink(tmp_path, monkeypatch):
    data = _make_tree(tmp_path)
    _set_env(monkeypatch, tmp_path, data)
    arc = engine.create_legacy_archive(tmp_path / "out", root=tmp_path, data=data)
    outside = tmp_path / "outside"
    (outside / "uploads").mkdir(parents=True)
    s1 = data / "sessions/s1"
    shutil.rmtree(s1)
    os.symlink(str(outside), s1)

    restore_legacy_archive(arc, force=True, root=tmp_path, safety_snapshot=False)
    assert not s1.is_symlink()
    assert (s1 / "uploads/a.txt").read_text(encoding="utf-8") == "upload"
    assert not (outside / "uploads/a.txt").exists()


def test_cron_day_or_weekday_semantics():
    from datetime import datetime, timezone

    from src.backup.scheduler import build_backup_trigger
    from src.runtime.cron_expression import parse_cron_fields

    fields = parse_cron_fields("0 2 1 * 1")
    trigger = build_backup_trigger(fields, "UTC")
    now = datetime(2026, 1, 12, 2, 30, tzinfo=timezone.utc)
    # 2026-01-12 is a Monday: next fire is Monday 19 Jan, not "1st AND Monday"
    nxt = trigger.get_next_fire_time(None, now)
    assert nxt == datetime(2026, 1, 19, 2, 0, tzinfo=timezone.utc)
