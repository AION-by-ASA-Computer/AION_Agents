"""Tamper-evident audit chain (``src/audit_chain``, docs/security/audit-chain.md).

Covers: chain start (genesis key, start event, earlier rows linked), a clean
verification with signatures, the sealed genesis key (envelope with AION's
public key, sealing of chains started without it, opening with the private key
by the internal tool), detection of every tampering case (edited event,
deleted event with recomputed hashes, removed tail, rows written outside the
chain), the append-only triggers, critical vs best-effort writes, concurrent
appends, the HTTP middleware (generic admin events, chat actions, caller
details) and the exported stand-alone verifier.
"""

from __future__ import annotations

import asyncio
import io
import json
import sqlite3
import zipfile
from pathlib import Path

import pytest


@pytest.fixture
def chain_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Fresh SQLite DB with the full bootstrap schema (triggers included)."""
    db = tmp_path / "audit.db"
    monkeypatch.setenv("AION_DB_URL", f"sqlite+aiosqlite:///{db.as_posix()}")
    monkeypatch.delenv("AION_DEFAULT_TENANT_ID", raising=False)
    from src.audit_chain import store
    from src.data import engine as engine_mod
    from src.data.bootstrap import ensure_bootstrap_schema

    monkeypatch.setattr(engine_mod, "_engine", None)
    monkeypatch.setattr(engine_mod, "_session_factory", None)
    monkeypatch.setattr(store, "_LOCKS", {})
    # Default: development mode, no AION public key shipped (K0 kept in clear, so
    # the local verification checks the signatures). Sealed tests install a test key.
    from src.audit_chain import sealing

    monkeypatch.setattr(sealing, "public_key", lambda: None)
    monkeypatch.setitem(store._WRITE_FAILURES, "count", 0)

    async def _boot():
        eng = engine_mod.init_engine()
        await ensure_bootstrap_schema(eng)
        await eng.dispose()

    asyncio.run(_boot())
    monkeypatch.setattr(engine_mod, "_engine", None)
    monkeypatch.setattr(engine_mod, "_session_factory", None)
    return db


def _run(coro):
    """Run one coroutine on a fresh loop with a fresh engine (aiosqlite is loop-bound)."""
    from src.data import engine as engine_mod

    async def _wrapped():
        try:
            return await coro
        finally:
            if engine_mod._engine is not None:
                await engine_mod._engine.dispose()
            engine_mod._engine = None
            engine_mod._session_factory = None

    return asyncio.run(_wrapped())


def _record(op: str, **payload):
    from src.data.audit import record_admin_action

    return _run(
        record_admin_action(
            tenant_id="default",
            actor="admin@x",
            operation=op,
            resource_type="test",
            resource_id=op,
            payload=payload or None,
        )
    )


def _root_sql(db: Path, *statements: str) -> None:
    """Simulate a customer with root: drop the triggers, then run raw SQL."""
    con = sqlite3.connect(db)
    con.execute("DROP TRIGGER IF EXISTS audit_log_no_update")
    con.execute("DROP TRIGGER IF EXISTS audit_log_no_delete")
    for stmt in statements:
        con.execute(stmt)
    con.commit()
    con.close()


def _verify():
    from src.audit_chain import store

    return _run(store.verify())


def test_first_event_starts_chain_and_links_earlier_rows(chain_db: Path):
    """Rows written before the chain existed are linked after ``audit.chain_started``."""
    con = sqlite3.connect(chain_db)
    con.execute(
        "INSERT INTO audit_log (tenant_id, actor, operation, payload) VALUES ('default','old','legacy.op','{\"a\": 1}')"
    )
    con.commit()
    con.close()

    seq = _record("settings.update", field="x")

    con = sqlite3.connect(chain_db)
    rows = con.execute(
        "SELECT seq, operation, key_index FROM audit_log ORDER BY seq"
    ).fetchall()
    state = con.execute(
        "SELECT head_seq, genesis_key IS NOT NULL FROM audit_chain_state"
    ).fetchone()
    con.close()
    assert rows == [
        (1, "audit.chain_started", 0),
        (2, "legacy.op", 1),
        (3, "settings.update", 2),
    ]
    assert seq == 3 and state == (3, 1)
    result = _verify()
    assert result["ok"] and result["checked"] == 3 and result["signatures_checked"]


def test_edited_event_is_detected(chain_db: Path):
    """Changing who did something breaks the hash of that event."""
    for i in range(4):
        _record(f"op.{i}")
    _root_sql(chain_db, "UPDATE audit_log SET actor='someone-else' WHERE seq=3")
    result = _verify()
    assert (
        not result["ok"]
        and result["first_broken_seq"] == 3
        and result["reason"] == "hash_mismatch"
    )


def test_deleted_event_with_recomputed_hashes_fails_on_signatures(chain_db: Path):
    """Root removes an event and recomputes every later hash and the head: the
    hash chain is consistent again, but the old keys are gone, so the signatures
    of the rewritten events cannot match."""
    from src.audit_chain import crypto, store
    from src.data.models import AuditLog  # noqa: F401  (schema reference)

    for i in range(5):
        _record(f"op.{i}")
    con = sqlite3.connect(chain_db)
    con.execute("DROP TRIGGER audit_log_no_update")
    con.execute("DROP TRIGGER audit_log_no_delete")
    con.execute("DELETE FROM audit_log WHERE seq=3")
    con.row_factory = sqlite3.Row
    rows = con.execute("SELECT * FROM audit_log WHERE seq > 3 ORDER BY seq").fetchall()
    prev = con.execute("SELECT entry_hash FROM audit_log WHERE seq=2").fetchone()[0]
    current_key = bytes.fromhex(
        con.execute("SELECT current_key FROM audit_chain_state").fetchone()[0]
    )
    for r in rows:
        new_seq = r["seq"] - 1
        ev = {k: r[k] for k in r.keys()}
        ev.update(seq=new_seq, prev_hash=prev, key_index=new_seq - 1)
        ev["payload"] = store._decode(r["payload"])
        ev["actor_roles"] = store._decode(r["actor_roles"])
        h = crypto.entry_hash(ev)
        con.execute(
            "UPDATE audit_log SET seq=?, prev_hash=?, entry_hash=?, key_index=?, signature=? WHERE id=?",
            (new_seq, prev, h, new_seq - 1, crypto.sign(current_key, h), r["id"]),
        )
        prev = h
    con.execute(
        "UPDATE audit_chain_state SET head_seq=head_seq-1, head_hash=?", (prev,)
    )
    con.commit()
    con.close()

    result = _verify()
    assert not result["ok"]
    assert result["reason"] == "signature_mismatch" and result["first_broken_seq"] == 3
    # Without the genesis key (hashes only) the same rewrite passes: this is why
    # the signatures matter.
    _root_sql(chain_db, "UPDATE audit_chain_state SET genesis_key=NULL")
    assert _verify()["ok"]


def test_removed_tail_is_detected_by_the_head(chain_db: Path):
    """Deleting the last events without fixing the head row is caught."""
    for i in range(4):
        _record(f"op.{i}")
    _root_sql(chain_db, "DELETE FROM audit_log WHERE seq >= 4")
    result = _verify()
    assert (
        not result["ok"]
        and result["reason"] == "head_mismatch"
        and result["first_broken_seq"] == 4
    )


def test_rows_outside_the_chain_are_reported(chain_db: Path):
    """A row slipped in with raw SQL (no seq) is flagged once the chain exists."""
    _record("op.a")
    _root_sql(
        chain_db,
        "INSERT INTO audit_log (tenant_id, actor, operation) VALUES ('default','x','fake.op')",
    )
    result = _verify()
    assert not result["ok"] and result["reason"] == "unchained_rows"


def test_triggers_make_the_log_append_only(chain_db: Path):
    """Ordinary SQL cannot update a chained row or delete any row."""
    _record("op.a")
    con = sqlite3.connect(chain_db)
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        con.execute("UPDATE audit_log SET actor='x' WHERE seq=2")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        con.execute("DELETE FROM audit_log WHERE seq=2")
    con.close()


def test_critical_events_fail_closed_others_are_counted(
    chain_db: Path, monkeypatch: pytest.MonkeyPatch
):
    """A critical event that cannot be written raises; an ordinary one is counted."""
    from src.audit_chain import store
    from src.data import audit
    from src.data.audit import AuditWriteError, record_admin_action

    async def broken_append(**kw):
        raise RuntimeError("disk full")

    monkeypatch.setattr(audit, "append", broken_append)
    with pytest.raises(AuditWriteError):
        _run(
            record_admin_action(
                tenant_id="default", actor="a", operation="x.critical", critical=True
            )
        )
    assert (
        _run(record_admin_action(tenant_id="default", actor="a", operation="x.normal"))
        is None
    )
    assert store._WRITE_FAILURES["count"] == 1


def test_concurrent_appends_get_gap_free_sequence(chain_db: Path):
    """Many events written at once: unique, consecutive positions and an intact chain."""
    from src.data.audit import record_admin_action

    async def burst():
        return await asyncio.gather(
            *(
                record_admin_action(tenant_id="default", actor="a", operation=f"op.{i}")
                for i in range(25)
            )
        )

    seqs = _run(burst())
    assert sorted(seqs) == list(range(2, 27))
    assert _verify()["ok"]


def test_middleware_records_admin_changes_and_chat_actions(
    chain_db: Path, monkeypatch: pytest.MonkeyPatch
):
    """Generic event for an admin change (with caller details), skipped when the
    endpoint recorded an explicit one; named event for a chat action; reads and
    failed requests are not recorded."""
    from fastapi import FastAPI, HTTPException

    from src.audit_chain import context, middleware
    from src.data.audit import record_admin_action

    class _Identity:
        via = "chat_token"
        identifier = "mario"
        user_row_id = "u1"
        roles = ["admin"]

    app = FastAPI()
    app.add_middleware(middleware.AuditChainMiddleware)

    @app.post("/admin/settings/{key}")
    async def change_setting(key: str):
        context.bind_identity(_Identity())
        return {"ok": True}

    @app.post("/admin/explicit")
    async def explicit():
        context.bind_identity(_Identity())
        await record_admin_action(
            tenant_id="default", actor=None, operation="detail.event"
        )
        return {"ok": True}

    @app.get("/admin/settings")
    async def read_settings():
        return {}

    @app.post("/admin/fails")
    async def fails():
        raise HTTPException(400, "no")

    @app.post("/v1/projects")
    async def create_project():
        context.bind_identity(_Identity())
        return {"slug": "alpha", "name": "Alpha", "secret_note": "not copied"}

    monkeypatch.setitem(
        middleware.CHAT_ACTIONS,
        (create_project.__module__, "create_project"),
        "project.create",
    )

    async def scenario():
        from httpx import ASGITransport, AsyncClient

        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://t"
        ) as client:
            headers = {"x-forwarded-for": "203.0.113.9", "user-agent": "pytest-agent"}
            assert (
                await client.post("/admin/settings/smtp", headers=headers)
            ).status_code == 200
            assert (await client.post("/admin/explicit")).status_code == 200
            assert (await client.get("/admin/settings")).status_code == 200
            assert (await client.post("/admin/fails")).status_code == 400
            assert (await client.post("/v1/projects")).status_code == 200

    _run(scenario())
    con = sqlite3.connect(chain_db)
    con.row_factory = sqlite3.Row
    rows = con.execute(
        "SELECT operation, actor, actor_user_id, client_ip, user_agent, resource_type, resource_id, payload "
        "FROM audit_log WHERE seq > 1 ORDER BY seq"
    ).fetchall()
    con.close()
    assert [r["operation"] for r in rows] == [
        "admin.change",
        "detail.event",
        "project.create",
    ]
    change = rows[0]
    assert (
        change["actor"],
        change["actor_user_id"],
        change["client_ip"],
        change["user_agent"],
    ) == (
        "mario",
        "u1",
        "203.0.113.9",
        "pytest-agent",
    )
    assert change["resource_type"] == "settings" and change["resource_id"] == "smtp"
    assert json.loads(change["payload"])["route"] == "/admin/settings/{key}"
    assert rows[1]["actor"] == "mario"
    project = json.loads(rows[2]["payload"])
    assert (
        rows[2]["resource_id"] == "alpha"
        and project["name"] == "Alpha"
        and "secret_note" not in project
    )
    assert _verify()["ok"]


def test_export_verifier_runs_stand_alone(
    chain_db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """The exported zip verifies with its own script; an edited line is caught."""
    from src.audit_chain import crypto, store

    for i in range(3):
        _record(f"op.{i}", n=i)
    data = _run(store.export_zip())
    out = tmp_path / "export"
    zipfile.ZipFile(io.BytesIO(data)).extractall(out)
    assert {p.name for p in out.iterdir()} == {
        "events.jsonl",
        "head.json",
        "verify_chain.py",
        "README.txt",
    }
    monkeypatch.chdir(out)
    assert crypto.main([]) == 0
    k0 = (
        sqlite3.connect(chain_db)
        .execute("SELECT genesis_key FROM audit_chain_state")
        .fetchone()[0]
    )
    assert crypto.main(["--k0", k0]) == 0

    lines = (out / "events.jsonl").read_text(encoding="utf-8").splitlines()
    ev = json.loads(lines[2])
    ev["actor"] = "nobody"
    lines[2] = json.dumps(ev)
    (out / "events.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert crypto.main([]) == 1


# ───────────────────────── sealed genesis key ─────────────────────────


def _rsa_keypair(tmp_path: Path, bits: int = 3072, passphrase: bytes = b"s3cret"):
    """Test key pair as produced by ``ssh-keygen -t rsa``: (public key tuple, private key file)."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    from src.audit_chain import sealing

    priv = rsa.generate_private_key(public_exponent=65537, key_size=bits)
    pub_line = (
        priv.public_key()
        .public_bytes(
            serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH
        )
        .decode("ascii")
    )
    key_file = tmp_path / f"aion_audit_key_{bits}"
    key_file.write_bytes(
        priv.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.OpenSSH,
            serialization.BestAvailableEncryption(passphrase),
        )
    )
    return (sealing._load_public(pub_line), sealing.key_id_for(pub_line)), key_file


def _unseal_tool(
    monkeypatch, export: Path, key_file: Path, passphrase: str, capsys
) -> tuple:
    """Run scripts/aion_audit_unseal.py on an export; returns (exit code, JSON output)."""
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "aion_audit_unseal",
        Path(__file__).resolve().parents[2] / "scripts" / "aion_audit_unseal.py",
    )
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    monkeypatch.setattr(tool.getpass, "getpass", lambda prompt="": passphrase)
    capsys.readouterr()
    code = tool.main([str(export), "--private-key", str(key_file), "--print-k0"])
    return code, json.loads(capsys.readouterr().out)


def _export(tmp_path: Path, name: str = "export.zip") -> Path:
    from src.audit_chain import store

    path = tmp_path / name
    path.write_bytes(_run(store.export_zip()))
    return path


def test_new_chain_keeps_only_the_sealed_genesis_key(
    chain_db: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys
):
    """With AION's public key shipped, K0 is stored only as an envelope: the
    server verifies hashes only, AION opens the envelope and checks signatures."""
    from src.audit_chain import sealing

    key, key_file = _rsa_keypair(tmp_path)
    monkeypatch.setattr(sealing, "public_key", lambda: key)
    for i in range(3):
        _record(f"op.{i}")

    row = (
        sqlite3.connect(chain_db)
        .execute(
            "SELECT genesis_key, genesis_sealed, sealed_key_id FROM audit_chain_state"
        )
        .fetchone()
    )
    assert row[0] is None and row[2] == key[1]
    assert json.loads(row[1])["alg"] == sealing.ENVELOPE_ALG
    local = _verify()
    assert local["ok"] and local["signatures_checked"] is False

    code, out = _unseal_tool(monkeypatch, _export(tmp_path), key_file, "s3cret", capsys)
    assert code == 0 and out["ok"] and out["signatures_checked"] and out["checked"] == 4


def test_recomputed_chain_passes_locally_but_not_for_aion(
    chain_db: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys
):
    """Root deletes an event and recomputes the hashes and the head: with K0
    sealed the server cannot tell, AION's signature check can."""
    from src.audit_chain import crypto, sealing, store

    key, key_file = _rsa_keypair(tmp_path)
    monkeypatch.setattr(sealing, "public_key", lambda: key)
    for i in range(4):
        _record(f"op.{i}")
    con = sqlite3.connect(chain_db)
    con.row_factory = sqlite3.Row
    con.execute("DROP TRIGGER audit_log_no_update")
    con.execute("DROP TRIGGER audit_log_no_delete")
    con.execute("DELETE FROM audit_log WHERE seq=2")
    prev = con.execute("SELECT entry_hash FROM audit_log WHERE seq=1").fetchone()[0]
    current_key = bytes.fromhex(
        con.execute("SELECT current_key FROM audit_chain_state").fetchone()[0]
    )
    for r in con.execute(
        "SELECT * FROM audit_log WHERE seq > 2 ORDER BY seq"
    ).fetchall():
        new_seq = r["seq"] - 1
        ev = {k: r[k] for k in r.keys()}
        ev.update(seq=new_seq, prev_hash=prev, key_index=new_seq - 1)
        ev["payload"] = store._decode(r["payload"])
        ev["actor_roles"] = store._decode(r["actor_roles"])
        h = crypto.entry_hash(ev)
        con.execute(
            "UPDATE audit_log SET seq=?, prev_hash=?, entry_hash=?, key_index=?, signature=? WHERE id=?",
            (new_seq, prev, h, new_seq - 1, crypto.sign(current_key, h), r["id"]),
        )
        prev = h
    con.execute(
        "UPDATE audit_chain_state SET head_seq=head_seq-1, head_hash=?", (prev,)
    )
    con.commit()
    con.close()

    assert _verify()["ok"]
    code, out = _unseal_tool(monkeypatch, _export(tmp_path), key_file, "s3cret", capsys)
    assert (
        code == 1
        and out["reason"] == "signature_mismatch"
        and out["first_broken_seq"] == 2
    )


def test_chain_started_in_clear_is_sealed_when_the_key_arrives(
    chain_db: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys
):
    """A chain started without the public key (development) gets its K0 sealed
    at the next start and the clear copy removed; the envelope holds that K0."""
    from src.audit_chain import sealing, store

    _record("op.dev")
    clear_k0 = (
        sqlite3.connect(chain_db)
        .execute("SELECT genesis_key FROM audit_chain_state")
        .fetchone()[0]
    )
    assert clear_k0

    key, key_file = _rsa_keypair(tmp_path)
    monkeypatch.setattr(sealing, "public_key", lambda: key)
    assert _run(store.seal_pending_genesis()) is True
    assert _run(store.seal_pending_genesis()) is False  # nothing left to seal
    row = (
        sqlite3.connect(chain_db)
        .execute("SELECT genesis_key, sealed_key_id FROM audit_chain_state")
        .fetchone()
    )
    assert row == (None, key[1])
    _record("op.after")
    code, out = _unseal_tool(monkeypatch, _export(tmp_path), key_file, "s3cret", capsys)
    assert code == 0 and out["k0"] == clear_k0 and out["checked"] == 3


def test_envelope_opens_only_with_the_right_key_and_passphrase(
    chain_db: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys
):
    """Another private key, or a wrong passphrase, cannot open the envelope."""
    from src.audit_chain import sealing

    key, key_file = _rsa_keypair(tmp_path)
    _, other_file = _rsa_keypair(tmp_path, bits=4096)
    monkeypatch.setattr(sealing, "public_key", lambda: key)
    _record("op.a")
    export = _export(tmp_path)
    code, out = _unseal_tool(monkeypatch, export, other_file, "s3cret", capsys)
    assert (
        code == 2
        and out["reason"] == "unseal_failed"
        and "did not seal" in out["detail"]
    )
    code, out = _unseal_tool(monkeypatch, export, key_file, "wrong", capsys)
    assert code == 2 and out["reason"] == "unseal_failed"


def test_only_strong_rsa_public_keys_are_accepted():
    """Ed25519 keys cannot encrypt and short RSA keys are refused, with a clear message."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ed25519, rsa

    from src.audit_chain import sealing

    def line(pub) -> str:
        return pub.public_bytes(
            serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH
        ).decode()

    with pytest.raises(sealing.SealingError, match="must be RSA"):
        sealing._load_public(line(ed25519.Ed25519PrivateKey.generate().public_key()))
    with pytest.raises(sealing.SealingError, match="at least 3072"):
        sealing._load_public(
            line(
                rsa.generate_private_key(
                    public_exponent=65537, key_size=2048
                ).public_key()
            )
        )
