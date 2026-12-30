"""Per-dataset model override settings (embedding, rerank, OCR).

Revision ID: e2t3s4m067
Revises: d1s2e3t066

Adds ``dataset_model_settings``: one row per dataset with ``default`` or
``custom`` endpoints/models/encrypted keys for embedding, reranking and OCR.
Custom settings override the global AION Settings only for that dataset
(hidden project datasets included).
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "e2t3s4m067"
down_revision: Union[str, Sequence[str], None] = "d1s2e3t066"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "dataset_model_settings"


def upgrade() -> None:
    bind = op.get_bind()
    if TABLE in set(sa.inspect(bind).get_table_names()):
        return
    op.create_table(
        TABLE,
        sa.Column(
            "dataset_id",
            sa.String(64),
            sa.ForeignKey("datasets.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("embedding_mode", sa.String(16), nullable=False, server_default="default"),
        sa.Column("embedding_provider", sa.String(32), nullable=False, server_default="openai"),
        sa.Column("embedding_base_url", sa.String(512), nullable=True),
        sa.Column("embedding_model", sa.String(256), nullable=True),
        sa.Column("embedding_api_key_encrypted", sa.Text(), nullable=True),
        sa.Column("rerank_mode", sa.String(16), nullable=False, server_default="default"),
        sa.Column("rerank_base_url", sa.String(512), nullable=True),
        sa.Column("rerank_model", sa.String(256), nullable=True),
        sa.Column("rerank_api_key_encrypted", sa.Text(), nullable=True),
        sa.Column("ocr_mode", sa.String(16), nullable=False, server_default="default"),
        sa.Column("ocr_base_url", sa.String(512), nullable=True),
        sa.Column("ocr_model", sa.String(256), nullable=True),
        sa.Column("ocr_api_key_encrypted", sa.Text(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=True),
    )


def downgrade() -> None:
    bind = op.get_bind()
    if TABLE in set(sa.inspect(bind).get_table_names()):
        op.drop_table(TABLE)
