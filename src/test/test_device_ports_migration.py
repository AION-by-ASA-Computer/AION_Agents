"""Migration g1c2b3e060: ports are derived from the bindings that exist.

Upgrade from the previous revision with company, personal and shadowed
bindings, check the result, then downgrade and upgrade again.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import command
from alembic.config import Config

PREVIOUS = "f0b1a2d059"


def _seed(engine) -> None:
    """Two children and the bindings of three ports (no users needed)."""
    with engine.begin() as db:
        db.execute(sa.text("PRAGMA foreign_keys=OFF"))
        device = sa.text(
            "INSERT INTO devices (id, tenant_id, owner_user_id, parent_id, name, "
            "device_class, manifest, tools, event_cursors, granted, consent_policy, "
            "approval_state, confirmation_attempts) VALUES (:id, 'default', "
            ":owner, 'node', :id, :cls, '{}', '[]', '{}', '{}', 'ask', 'approved', 0)"
        )
        for row in (
            {"id": "company-cam", "owner": None, "cls": "camera"},
            {"id": "alice-cam", "owner": "alice", "cls": "camera"},
            {"id": "bob-mic", "owner": "bob", "cls": "microphone"},
        ):
            db.execute(device, row)
        binding = sa.text(
            "INSERT INTO device_bindings (id, tenant_id, profile_slug, port_name, "
            "device_id, scope) VALUES (:id, 'default', 'agent', :port, :device, "
            ":scope)"
        )
        for n, (port, dev, scope) in enumerate(
            [
                ("door", "company-cam", ""),
                ("door", "alice-cam", "alice"),  # shadowed: must go
                ("eyes", "alice-cam", "alice"),
                ("eyes", "bob-mic", "bob"),  # another kind: must go
            ]
        ):
            db.execute(
                binding, {"id": f"b{n}", "port": port, "device": dev, "scope": scope}
            )


def _state(engine):
    with engine.connect() as db:
        ports = db.execute(
            sa.text("SELECT name, kind, provided_by FROM device_ports ORDER BY name")
        ).fetchall()
        bindings = db.execute(
            sa.text("SELECT port_name, scope FROM device_bindings ORDER BY 1, 2")
        ).fetchall()
    return [tuple(r) for r in ports], [tuple(r) for r in bindings]


def test_upgrade_derives_ports_and_downgrade_keeps_bindings(monkeypatch, tmp_path):
    url = f"sqlite:///{tmp_path}/m.db"
    monkeypatch.setenv("AION_DB_URL", url)
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", url)
    engine = sa.create_engine(url)
    # The device tables as the previous revision leaves them: the ORM makes the
    # current shape, so the columns this revision adds are removed again.
    from src.data.models import Base

    names = [
        "tenants",
        "users",
        "devices",
        "device_bindings",
        "device_settings",
    ]
    Base.metadata.create_all(engine, tables=[Base.metadata.tables[n] for n in names])
    with engine.begin() as db:
        db.execute(sa.text("ALTER TABLE device_settings DROP COLUMN personal_kinds"))
        db.execute(sa.text("ALTER TABLE device_settings DROP COLUMN vision_check"))
    command.stamp(config, PREVIOUS)
    _seed(engine)

    command.upgrade(config, "g1c2b3e060")
    expected = (
        [("door", "camera", "company"), ("eyes", "camera", "user")],
        [("door", ""), ("eyes", "alice")],
    )
    assert _state(engine) == expected

    command.downgrade(config, PREVIOUS)
    inspector = sa.inspect(engine)
    assert not inspector.has_table("device_ports")
    columns = {c["name"] for c in inspector.get_columns("device_settings")}
    assert "personal_kinds" not in columns

    command.upgrade(config, "g1c2b3e060")
    assert _state(engine) == expected
    engine.dispose()
