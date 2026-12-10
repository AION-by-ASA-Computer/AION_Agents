"""Personal access rules, optional default group, service accounts without groups.

Revision ID: z4w5c6u054
Revises: y3v4b5t053, m2g3h4e045

Access-control revision "permessi personali" (``STUDIO_permessi_utente.md``,
``docs/security/groups-and-permissions.md``):

- ``access_grants`` now also holds **personal rules** (``subject_type='user'``,
  ``subject_id = users.id``). No schema change is needed: the column was
  designed for it (migration ``j8g9m0e038``).
- ``user_groups.is_default`` (new): the optional group every new account joins
  (manual creation, SSO first login). At most one per tenant. The former
  system group "Nuovi utenti" (slug ``new-users``) becomes an ordinary group
  flagged as default, so existing installations keep their behaviour; admins
  can now rename it, delete it or move the flag.
- Users no longer need to belong to a group: nothing to migrate.
- Service accounts are unrestricted in chat and never reach the admin API:
  their memberships are removed and the ``admin:areas`` scope is stripped from
  every key (it is no longer assignable).
- ``users.can_create_api_keys`` is replaced by the ``chat_feature`` permission
  ``api_keys``: every non-super-admin human user with the flag on gets a
  personal "allow" rule. The column is left in place (unused, not in the ORM
  model) to avoid recreating the ``users`` table on SQLite.

Also merges the two Alembic heads (``y3v4b5t053`` and ``m2g3h4e045``): with two
heads ``alembic upgrade head`` fails, so no newer migration was applied.

Idempotent; tables missing on a fresh database are skipped (bootstrap creates
them from the models). Data steps are not reversible.
"""

from __future__ import annotations

import json
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "z4w5c6u054"
down_revision: Union[str, Sequence[str], None] = ("y3v4b5t053", "m2g3h4e045")
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

LEGACY_DEFAULT_SLUG = "new-users"
# Description seeded by m1j2p3h041 for the old system group (cleared below).
LEGACY_DEFAULT_DESCRIPTION = (
    "Gruppo di sistema per i nuovi account: non concede nulla "
    "finché un amministratore non lo modifica."
)
SERVICE_ADMIN_SCOPE = "admin:areas"


def _tables(bind) -> set[str]:
    return set(sa.inspect(bind).get_table_names())


def _columns(bind, table: str) -> set[str]:
    return {c["name"] for c in sa.inspect(bind).get_columns(table)}


def _is_superadmin(roles_json) -> bool:
    """``admin`` in the JSON roles list (same rule as ``src.access.principal``)."""
    try:
        roles = json.loads(roles_json or "[]")
    except (TypeError, ValueError):
        return False
    return isinstance(roles, list) and "admin" in roles


def upgrade() -> None:
    bind = op.get_bind()
    tables = _tables(bind)

    # 1. Optional default group: new column, then the legacy system group
    #    becomes the default of its tenant (behaviour unchanged after upgrade).
    if "user_groups" in tables:
        if "is_default" not in _columns(bind, "user_groups"):
            op.add_column(
                "user_groups",
                sa.Column(
                    "is_default", sa.Boolean(), nullable=False, server_default="0"
                ),
            )
        tenants_with_default = {
            r[0]
            for r in bind.execute(
                sa.text("SELECT tenant_id FROM user_groups WHERE is_default = 1")
            )
        }
        for gid, tenant in bind.execute(
            sa.text("SELECT id, tenant_id FROM user_groups WHERE slug = :s"),
            {"s": LEGACY_DEFAULT_SLUG},
        ).all():
            if tenant in tenants_with_default:
                continue
            bind.execute(
                sa.text("UPDATE user_groups SET is_default = 1 WHERE id = :id"),
                {"id": gid},
            )
            tenants_with_default.add(tenant)
        # The description seeded by m1j2p3h041 ("Gruppo di sistema …") is no
        # longer true: the group is now ordinary and deletable. Clear it only
        # when the admin never changed it.
        bind.execute(
            sa.text(
                "UPDATE user_groups SET description = '' "
                "WHERE slug = :s AND description = :d"
            ),
            {"s": LEGACY_DEFAULT_SLUG, "d": LEGACY_DEFAULT_DESCRIPTION},
        )

    if "users" not in tables:
        return
    user_cols = _columns(bind, "users")

    # 2. Service accounts: no groups, no admin scope on their keys.
    service_ids = []
    if "account_type" in user_cols:
        service_ids = [
            r[0]
            for r in bind.execute(
                sa.text("SELECT id FROM users WHERE account_type = 'service'")
            )
        ]
    if service_ids and "user_group_members" in tables:
        for uid in service_ids:
            bind.execute(
                sa.text("DELETE FROM user_group_members WHERE user_id = :u"),
                {"u": uid},
            )
    if service_ids and "api_keys" in tables:
        for uid in service_ids:
            for kid, raw in bind.execute(
                sa.text("SELECT id, scopes FROM api_keys WHERE user_id = :u"),
                {"u": uid},
            ).all():
                try:
                    scopes = json.loads(raw or "[]")
                except (TypeError, ValueError):
                    continue
                if not isinstance(scopes, list) or SERVICE_ADMIN_SCOPE not in scopes:
                    continue
                kept = [s for s in scopes if s != SERVICE_ADMIN_SCOPE]
                bind.execute(
                    sa.text("UPDATE api_keys SET scopes = :s WHERE id = :id"),
                    {"s": json.dumps(kept), "id": kid},
                )

    # 3. API key permission: users.can_create_api_keys -> personal rule
    #    chat_feature:api_keys (super-admins and service accounts need none).
    if "can_create_api_keys" in user_cols and "access_grants" in tables:
        type_col = "account_type" if "account_type" in user_cols else "'human'"
        rows = bind.execute(
            sa.text(
                f"SELECT id, tenant_id, roles, {type_col} FROM users "
                "WHERE can_create_api_keys = 1"
            )
        ).all()
        for uid, tenant, roles, account_type in rows:
            if account_type == "service" or _is_superadmin(roles):
                continue
            exists = bind.execute(
                sa.text(
                    "SELECT 1 FROM access_grants WHERE tenant_id = :t "
                    "AND subject_type = 'user' AND subject_id = :u "
                    "AND resource_type = 'chat_feature' AND resource_id = 'api_keys'"
                ),
                {"t": tenant or "default", "u": uid},
            ).first()
            if exists:
                continue
            bind.execute(
                sa.text(
                    "INSERT INTO access_grants (tenant_id, subject_type, subject_id, "
                    "resource_type, resource_id, action, created_by) VALUES "
                    "(:t, 'user', :u, 'chat_feature', 'api_keys', 'allow', 'migration')"
                ),
                {"t": tenant or "default", "u": uid},
            )


def downgrade() -> None:
    """Drop the default flag and the personal rules (data steps are lost)."""
    bind = op.get_bind()
    tables = _tables(bind)
    if "access_grants" in tables:
        op.execute(sa.text("DELETE FROM access_grants WHERE subject_type = 'user'"))
    if "user_groups" in tables and "is_default" in _columns(bind, "user_groups"):
        with op.batch_alter_table("user_groups") as batch:
            batch.drop_column("is_default")
