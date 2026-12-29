"""Look of the cards (``src/ui_look.py``): colours and symbols of private
agents, projects and automations.

Covers: unknown ids are refused, a client that does not send the look never
wipes the stored one, chat-ui offers exactly the ids the backend accepts, and
the migration is idempotent in both directions.
"""

from __future__ import annotations

import importlib
import re
from pathlib import Path

import pytest
import sqlalchemy as sa

from src.access import private_profiles as pp
from src.access.principal import load_principal
from src.ui_look import COLORS, SYMBOLS, clean_color, clean_symbol
from test_access_groups import ANNA
from test_access_private_profiles import _setup

ROOT = Path(__file__).resolve().parents[2]


def test_unknown_ids_are_refused():
    """Only the listed ids pass; empty means "not chosen"."""
    assert clean_color(" teal ") == "teal"
    assert clean_color("") is None and clean_symbol(None) is None
    for bad in ("#ff0000", "url(x)", "Teal"):
        with pytest.raises(ValueError):
            clean_color(bad)
    with pytest.raises(ValueError):
        clean_symbol("<svg>")


def test_chat_ui_has_the_same_ids():
    """``chat-ui/lib/look.ts`` mirrors the lists: an id missing here would make
    saving fail, one missing there would draw nothing."""
    text = (ROOT / "chat-ui" / "lib" / "look.ts").read_text(encoding="utf-8")
    for name, ids in (("CARD_COLORS", COLORS), ("AGENT_SYMBOLS", SYMBOLS)):
        body = re.search(rf"{name} = \[(.*?)\]", text, re.S).group(1)
        assert tuple(re.findall(r"[\"']([\w-]+)[\"']", body)) == ids


@pytest.mark.anyio
async def test_private_profile_look(monkeypatch, tmp_path):
    """Create stores it, an update without look fields keeps it, an explicit
    null clears it, an unknown id is a client error."""
    from src.api.v1.me_profiles import ProfileBody, _input

    await _setup(monkeypatch, tmp_path)
    anna = await load_principal(ANNA)
    row = await pp.create(
        anna, _input(ProfileBody(name="Report", color="teal", symbol="mail"))
    )
    assert pp.profile_to_dict(row, anna)["color"] == "teal"

    row = await pp.update(anna, row.slug, _input(ProfileBody(name="Report 2")))
    assert (row.name, row.color, row.symbol) == ("Report 2", "teal", "mail")

    row = await pp.update(
        anna, row.slug, _input(ProfileBody(name="Report 2", color=None))
    )
    assert (row.color, row.symbol) == (None, "mail")

    with pytest.raises(pp.InvalidContent) as err:
        await pp.update(anna, row.slug, _input(ProfileBody(name="R", color="pink")))
    assert err.value.extra["field"] == "color"


@pytest.mark.anyio
async def test_project_and_job_color(monkeypatch, tmp_path):
    """Projects and automations keep their colour when a patch omits it."""
    from src.projects import service
    from src.runtime import cron_db

    await _setup(monkeypatch, tmp_path)
    project = await service.create_project(
        name="Vendite", owner_user_id=ANNA, color="ochre"
    )
    project = await service.update_project(project.id, name="Vendite 2")
    assert project.color == "ochre"
    with pytest.raises(service.ProjectError):
        await service.update_project(project.id, color="pink")

    job = await cron_db.create_job(
        user_id="anna",
        name="Briefing",
        cron_expression="0 8 * * *",
        prompt="Ciao",
        profile_slug="aion_std",
        color="violet",
    )
    job = await cron_db.update_job(job["job_id"], patch={"name": "Altro"})
    assert job["color"] == "violet"
    with pytest.raises(ValueError):
        await cron_db.update_job(job["job_id"], patch={"color": "pink"})


def test_migration_is_idempotent(tmp_path, monkeypatch):
    """Runs twice each way on a database that has only some of the tables."""
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    mig = importlib.import_module(
        "migrations.versions.l0o1o2k066_card_colors_and_symbols"
    )
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'm.db'}")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE user_profiles (id VARCHAR(64) PRIMARY KEY)"))
        conn.execute(sa.text("CREATE TABLE projects (id INTEGER PRIMARY KEY)"))
        monkeypatch.setattr(mig, "op", Operations(MigrationContext.configure(conn)))

        def columns(table: str) -> set:
            return {c["name"] for c in sa.inspect(conn).get_columns(table)}

        mig.upgrade()
        mig.upgrade()
        assert columns("user_profiles") == {"id", "color", "symbol"}
        assert columns("projects") == {"id", "color"}
        mig.downgrade()
        mig.downgrade()
        assert columns("user_profiles") == {"id"}
