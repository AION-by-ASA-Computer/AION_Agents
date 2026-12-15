"""Personal SQL QueryMemory (projects phase 4): save, search, update, delete.

Runs the real service on an isolated SQLite DB (helpers of
``test_access_groups.py``) with a deterministic fake embedding. Covers:
- a query belongs to its author: other users never see, update, delete or
  touch it (``not_found``, like a missing id);
- queries are tagged with their database; the search and the list are
  filtered by the databases of the profile, rows of unknown database stay
  visible everywhere;
- the same SQL saved on two databases makes two rows; saved twice on the
  same database it is refreshed, not duplicated;
- super-admins (``admin=True``) can verify / delete any row of the tenant;
- error messages for the agent.
"""

from __future__ import annotations

import hashlib

import numpy as np
import pytest

from src.memory.sql_query_memory.service import SqlQueryMemoryService
from test_access_groups import _setup

DB_A = "toolbox-postgres:pg.local/sales"
DB_B = "toolbox-postgres:pg.local/hr"


def _fake_embedding(text):
    """Bag-of-words vector: similar texts -> high cosine, no model needed."""
    vec = np.zeros(64, dtype=np.float32)
    for word in (text or "").lower().split():
        vec[int(hashlib.md5(word.encode()).hexdigest(), 16) % 64] += 1.0
    return vec if vec.any() else None


@pytest.fixture()
def fake_embeddings(monkeypatch):
    import src.memory.sql_query_memory.service as svc_mod

    monkeypatch.setattr(svc_mod, "get_embedding", _fake_embedding)
    monkeypatch.setenv("AION_SQL_QM_ENABLED", "1")


def test_format_mutation_error_not_found():
    """The agent is told the id is not among *its* queries."""
    msg = SqlQueryMemoryService.format_mutation_error("not_found", entry_id=22)
    assert "id=22" in msg
    assert "not found" in msg.lower()


@pytest.mark.anyio
async def test_queries_are_personal_and_per_database(
    monkeypatch, tmp_path, fake_embeddings
):
    """Anna's queries are hers only, split by database; Bruno sees none."""
    await _setup(monkeypatch, tmp_path)
    svc = SqlQueryMemoryService()
    sql = "SELECT region, SUM(total) FROM orders GROUP BY region"
    a1 = await svc.save(
        request_text="sales by region", sql_text=sql, user_id="anna", database_key=DB_A
    )
    a2 = await svc.save(
        request_text="sales by region", sql_text=sql, user_id="anna", database_key=DB_B
    )
    assert a1 != a2  # same SQL on another database: a separate row
    again = await svc.save(
        request_text="sales by region", sql_text=sql, user_id="anna", database_key=DB_A
    )
    assert again == a1  # same database: refreshed, not duplicated
    unknown = await svc.save(
        request_text="count customers",
        sql_text="SELECT COUNT(*) FROM customers",
        user_id="anna",
    )

    rows = await svc.list_queries(user_id="anna", database_keys=[DB_A])
    assert {r["id"] for r in rows} == {a1, unknown}  # unknown database stays visible
    assert {r["id"] for r in await svc.list_queries(user_id="anna")} == {
        a1,
        a2,
        unknown,
    }
    assert await svc.list_queries(user_id="bruno") == []

    hits = await svc.search(
        request_text="sales by region", user_id="anna", database_keys=[DB_B]
    )
    assert hits and hits[0].id == a2 and hits[0].database_key == DB_B
    assert await svc.search(request_text="sales by region", user_id="bruno") == []


@pytest.mark.anyio
async def test_only_the_owner_mutates_a_query(monkeypatch, tmp_path, fake_embeddings):
    """Bruno cannot update / delete / touch Anna's query; Anna and a
    super-admin can."""
    await _setup(monkeypatch, tmp_path)
    svc = SqlQueryMemoryService()
    qid = await svc.save(
        request_text="open invoices",
        sql_text="SELECT * FROM invoices WHERE paid = 0",
        user_id="anna",
        database_key=DB_A,
    )
    assert await svc.update_entry(qid, sql_text="SELECT 1", user_id="bruno") == (
        False,
        "not_found",
    )
    assert await svc.delete_entry(qid, user_id="bruno") == (False, "not_found")
    assert await svc.touch_used(qid, user_id="bruno") is False

    ok, _ = await svc.update_entry(qid, is_verified=True, user_id="anna")
    assert ok
    assert await svc.touch_used(qid, user_id="anna") is True
    ok, _ = await svc.delete_entry(qid, admin=True)
    assert ok
    assert await svc.list_queries(user_id="anna") == []
