"""Device triggers: several events per rule, keep looking, reasoning level.

``kind`` + ``params`` become ``events``, a JSON list of ``{kind, params}``.
A rule that already had a picture check keeps looking while the scene lasts.

Revision ID: m7c8h9d076
Revises: l6b7g8c075
"""

from __future__ import annotations

import json
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "m7c8h9d076"
down_revision: Union[str, None] = "l6b7g8c075"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_RULES = "device_triggers"
_RUNS = "device_trigger_runs"


def _columns(table: str) -> set:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def _load(raw: object, empty: object) -> object:
    try:
        return json.loads(str(raw)) if raw else empty
    except ValueError:
        return empty


def upgrade() -> None:
    # Idempotent: a database created from the models already has the new shape.
    have = _columns(_RULES)
    new = (
        sa.Column("events", sa.Text(), nullable=False, server_default="[]"),
        sa.Column(
            "keep_looking", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column("reasoning", sa.String(16), nullable=True),
    )
    for column in new:
        if column.name not in have:
            op.add_column(_RULES, column)
    if "look_count" not in _columns(_RUNS):
        op.add_column(
            _RUNS,
            sa.Column("look_count", sa.Integer(), nullable=False, server_default="0"),
        )
    if "kind" not in have:
        return
    bind = op.get_bind()
    rows = bind.execute(
        sa.text(f"SELECT id, kind, params, check_text FROM {_RULES}")
    ).all()
    for row in rows:
        events = [{"kind": row.kind, "params": _load(row.params, {})}]
        bind.execute(
            sa.text(
                f"UPDATE {_RULES} SET events = :events, keep_looking = :keep "
                "WHERE id = :id"
            ),
            {"events": json.dumps(events), "keep": bool(row.check_text), "id": row.id},
        )
    with op.batch_alter_table(_RULES) as batch:
        batch.drop_column("kind")
        batch.drop_column("params")


def downgrade() -> None:
    if "kind" not in _columns(_RULES):
        op.add_column(
            _RULES,
            sa.Column("kind", sa.String(32), nullable=False, server_default=""),
        )
        op.add_column(
            _RULES, sa.Column("params", sa.Text(), nullable=False, server_default="{}")
        )
        bind = op.get_bind()
        for row in bind.execute(sa.text(f"SELECT id, events FROM {_RULES}")).all():
            # Only the first event fits the old shape.
            first = (_load(row.events, []) or [{}])[0]
            bind.execute(
                sa.text(f"UPDATE {_RULES} SET kind = :k, params = :p WHERE id = :id"),
                {
                    "k": first.get("kind", ""),
                    "p": json.dumps(first.get("params") or {}),
                    "id": row.id,
                },
            )
    with op.batch_alter_table(_RULES) as batch:
        for name in ("events", "keep_looking", "reasoning"):
            batch.drop_column(name)
    with op.batch_alter_table(_RUNS) as batch:
        batch.drop_column("look_count")
