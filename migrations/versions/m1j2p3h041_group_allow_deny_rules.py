"""Group-only allow / deny permissions (access control redesign).

Revision ID: m1j2p3h041
Revises: l0i1o2g040

New model (``src/access/store.py``): rules belong to groups only and each
resource is allowed, denied or not mentioned; by default a user can do
nothing; every non-super-admin user is in at least one group; super-admins
are in none. The old rules ("no rule = no limit" allow-lists, personal user
rules, legacy ``user_profile_access`` rows) have a different meaning and are
**deleted** (this access-control work was never released).

Steps, per tenant that has users:

1. delete every ``access_grants`` row and every ``user_profile_access`` row;
2. create the system group "Nuovi utenti" (slug ``new-users``) if missing;
3. drop the memberships of super-admins (``admin`` role);
4. put every other user without a group in "Nuovi utenti".

Idempotent; tables missing on a fresh database are skipped (bootstrap
creates them later). Not reversible.
"""

import json
import uuid
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "m1j2p3h041"
down_revision: Union[str, Sequence[str], None] = "l0i1o2g040"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

DEFAULT_GROUP_SLUG = "new-users"
DEFAULT_GROUP_NAME = "Nuovi utenti"


def _is_superadmin(roles_json) -> bool:
    try:
        roles = json.loads(roles_json or "[]")
    except (TypeError, ValueError):
        return False
    return isinstance(roles, list) and "admin" in roles


def upgrade() -> None:
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    # 1. Old rules have a different meaning: start from a clean slate.
    if "access_grants" in tables:
        op.execute(sa.text("DELETE FROM access_grants"))
    if "user_profile_access" in tables:
        op.execute(sa.text("DELETE FROM user_profile_access"))
    if not {"users", "user_groups", "user_group_members"} <= tables:
        return

    users = bind.execute(
        sa.text("SELECT id, tenant_id, roles FROM users")
    ).fetchall()
    for tenant in sorted({(u[1] or "default") for u in users}):
        # 2. System group of the tenant.
        row = bind.execute(
            sa.text(
                "SELECT id FROM user_groups WHERE tenant_id = :t AND slug = :s"
            ),
            {"t": tenant, "s": DEFAULT_GROUP_SLUG},
        ).first()
        if row:
            group_id = row[0]
        else:
            group_id = str(uuid.uuid4())
            bind.execute(
                sa.text(
                    "INSERT INTO user_groups (id, tenant_id, slug, name, description, created_by) "
                    "VALUES (:id, :t, :s, :n, :d, 'system')"
                ),
                {
                    "id": group_id,
                    "t": tenant,
                    "s": DEFAULT_GROUP_SLUG,
                    "n": DEFAULT_GROUP_NAME,
                    "d": "Gruppo di sistema per i nuovi account: non concede nulla "
                    "finché un amministratore non lo modifica.",
                },
            )
        for uid, utenant, roles in users:
            if (utenant or "default") != tenant:
                continue
            if _is_superadmin(roles):
                # 3. Super-admins are never in a group.
                bind.execute(
                    sa.text("DELETE FROM user_group_members WHERE user_id = :u"),
                    {"u": uid},
                )
                continue
            # 4. Every other user needs at least one group.
            has_group = bind.execute(
                sa.text("SELECT 1 FROM user_group_members WHERE user_id = :u LIMIT 1"),
                {"u": uid},
            ).first()
            if not has_group:
                bind.execute(
                    sa.text(
                        "INSERT INTO user_group_members (group_id, user_id, tenant_id, added_by) "
                        "VALUES (:g, :u, :t, 'system')"
                    ),
                    {"g": group_id, "u": uid, "t": tenant},
                )


def downgrade() -> None:
    # The deleted rules cannot be rebuilt.
    pass
