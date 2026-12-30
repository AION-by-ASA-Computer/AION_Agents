"""Datasets (RAG) tables: settings, datasets, documents, pages, generations.

Revision ID: d1s2e3t066
Revises: c0h1a2t3s065

Creates the new tables of the datasets plan (§6) and nothing else: the old
``agent_documents`` / ``project_documents`` tables stay for one release so a
rollback remains possible. Idempotent because SQLite bootstraps may already
have created the tables through ``Base.metadata.create_all``.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "d1s2e3t066"
down_revision: Union[str, Sequence[str], None] = "c0h1a2t3s065"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _table_exists(bind, name: str) -> bool:
    return name in set(sa.inspect(bind).get_table_names())


def upgrade() -> None:
    bind = op.get_bind()

    if not _table_exists(bind, "dataset_settings"):
        op.create_table(
            "dataset_settings",
            sa.Column("tenant_id", sa.String(64), primary_key=True),
            sa.Column("score_threshold", sa.Float(), nullable=False, server_default="0.30"),
            sa.Column("candidates_per_query", sa.Integer(), nullable=False, server_default="20"),
            sa.Column("results_top_k", sa.Integer(), nullable=False, server_default="8"),
            sa.Column("max_file_mb", sa.Integer(), nullable=False, server_default="200"),
            sa.Column("max_documents_per_dataset", sa.Integer(), nullable=False, server_default="5000"),
            sa.Column("max_dataset_mb", sa.Integer(), nullable=False, server_default="10240"),
            sa.Column("max_pages_per_document", sa.Integer(), nullable=False, server_default="3000"),
            sa.Column("max_archive_files", sa.Integer(), nullable=False, server_default="2000"),
            sa.Column("max_archive_unpacked_mb", sa.Integer(), nullable=False, server_default="2048"),
            sa.Column("parse_concurrency", sa.Integer(), nullable=False, server_default="2"),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        )

    if not _table_exists(bind, "datasets"):
        op.create_table(
            "datasets",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("tenant_id", sa.String(64), nullable=False, server_default="default"),
            sa.Column("kind", sa.String(16), nullable=False, server_default="library"),
            sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=True, unique=True),
            sa.Column("name", sa.String(256), nullable=False),
            sa.Column("slug", sa.String(128), nullable=False),
            sa.Column("description", sa.Text(), nullable=True),
            sa.Column("chunk_size", sa.Integer(), nullable=True),
            sa.Column("chunk_overlap", sa.Integer(), nullable=True),
            sa.Column("language", sa.String(8), nullable=False, server_default="it"),
            sa.Column("active_generation", sa.Integer(), nullable=True),
            sa.Column("users_can_download", sa.Boolean(), nullable=False, server_default="1"),
            sa.Column("created_by", sa.String(64), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
            sa.UniqueConstraint("tenant_id", "slug", name="uq_datasets_tenant_slug"),
        )
        op.create_index("ix_datasets_tenant_id", "datasets", ["tenant_id"])

    # Preserve customized project limits across the upgrade: the old
    # per-tenant project_settings columns were migrated into dataset_settings
    # (only values that differ from the old defaults are copied, so untouched
    # installs get the new larger dataset defaults).
    if _table_exists(bind, "dataset_settings") and _table_exists(bind, "project_settings"):
        pcols = {c["name"] for c in sa.inspect(bind).get_columns("project_settings")}
        if {"max_document_mb", "max_documents", "max_storage_mb", "max_pages"} <= pcols:
            existing_tenants = {
                str(r[0])
                for r in bind.execute(sa.text("SELECT tenant_id FROM dataset_settings")).fetchall()
            }
            rows = bind.execute(
                sa.text(
                    "SELECT tenant_id, max_document_mb, max_documents, max_storage_mb, max_pages "
                    "FROM project_settings"
                )
            ).fetchall()
            for tenant_id, max_file_mb, max_docs, max_mb, max_pages in rows:
                if str(tenant_id) in existing_tenants:
                    continue
                values = {
                    "tenant_id": tenant_id,
                    "max_file_mb": int(max_file_mb) if int(max_file_mb) != 50 else 200,
                    "max_documents_per_dataset": int(max_docs) if int(max_docs) != 200 else 5000,
                    "max_dataset_mb": int(max_mb) if int(max_mb) != 1024 else 10240,
                    "max_pages_per_document": int(max_pages) if int(max_pages) != 1000 else 3000,
                }
                if (
                    values["max_file_mb"] != 200
                    or values["max_documents_per_dataset"] != 5000
                    or values["max_dataset_mb"] != 10240
                    or values["max_pages_per_document"] != 3000
                ):
                    bind.execute(
                        sa.text(
                            "INSERT INTO dataset_settings (tenant_id, max_file_mb, max_documents_per_dataset, "
                            "max_dataset_mb, max_pages_per_document) VALUES (:tenant_id, :max_file_mb, "
                            ":max_documents_per_dataset, :max_dataset_mb, :max_pages_per_document)"
                        ),
                        values,
                    )

    if not _table_exists(bind, "dataset_documents"):
        op.create_table(
            "dataset_documents",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("tenant_id", sa.String(64), nullable=False, server_default="default"),
            sa.Column("dataset_id", sa.String(64), sa.ForeignKey("datasets.id", ondelete="CASCADE"), nullable=False),
            sa.Column("folder_path", sa.String(1024), nullable=False, server_default=""),
            sa.Column("original_name", sa.String(512), nullable=False),
            sa.Column("stored_name", sa.String(255), nullable=False),
            sa.Column("mime", sa.String(128), nullable=True),
            sa.Column("size_bytes", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("sha256", sa.String(64), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("status", sa.String(16), nullable=False, server_default="queued"),
            sa.Column("parser", sa.String(64), nullable=True),
            sa.Column("parser_version", sa.String(32), nullable=True),
            sa.Column("page_count", sa.Integer(), nullable=True),
            sa.Column("pages_done", sa.Integer(), nullable=True),
            sa.Column("pages_failed", sa.Integer(), nullable=True),
            sa.Column("error_code", sa.String(64), nullable=True),
            sa.Column("error_message", sa.Text(), nullable=True),
            sa.Column("warning", sa.Text(), nullable=True),
            sa.Column("source_type", sa.String(16), nullable=False, server_default="upload"),
            sa.Column("external_id", sa.String(512), nullable=True),
            sa.Column("external_version", sa.String(128), nullable=True),
            sa.Column("external_url", sa.Text(), nullable=True),
            sa.Column("uploaded_by", sa.String(64), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
            sa.Column("uploaded_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("parsed_at", sa.DateTime(timezone=True), nullable=True),
            sa.UniqueConstraint("dataset_id", "folder_path", "original_name", name="uq_dataset_doc_name"),
        )
        op.create_index("ix_dataset_documents_dataset_id", "dataset_documents", ["dataset_id"])
        op.create_index("ix_dataset_documents_sha256", "dataset_documents", ["sha256"])
        op.create_index("ix_dataset_documents_dataset_sha", "dataset_documents", ["dataset_id", "sha256"])

    if not _table_exists(bind, "dataset_pages"):
        op.create_table(
            "dataset_pages",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("document_id", sa.String(64), sa.ForeignKey("dataset_documents.id", ondelete="CASCADE"), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("page_no", sa.Integer(), nullable=False),
            sa.Column("kind", sa.String(16), nullable=False, server_default="text"),
            sa.Column("status", sa.String(16), nullable=False, server_default="ok"),
            sa.Column("char_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("section", sa.String(512), nullable=True),
            sa.UniqueConstraint("document_id", "version", "page_no", name="uq_dataset_page_doc_ver_no"),
        )
        op.create_index("ix_dataset_pages_document_id", "dataset_pages", ["document_id"])

    if not _table_exists(bind, "dataset_index_generations"):
        op.create_table(
            "dataset_index_generations",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("dataset_id", sa.String(64), sa.ForeignKey("datasets.id", ondelete="CASCADE"), nullable=False),
            sa.Column("generation", sa.Integer(), nullable=False),
            sa.Column("provider", sa.String(32), nullable=False),
            sa.Column("base_url", sa.String(512), nullable=True),
            sa.Column("model", sa.String(256), nullable=False),
            sa.Column("dimension", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("api_key_encrypted", sa.Text(), nullable=True),
            sa.Column("probe_vector", sa.Text(), nullable=True),
            sa.Column("collection", sa.String(128), nullable=False),
            sa.Column("chunk_size", sa.Integer(), nullable=False),
            sa.Column("chunk_overlap", sa.Integer(), nullable=False),
            sa.Column("language", sa.String(8), nullable=False, server_default="it"),
            sa.Column("status", sa.String(16), nullable=False, server_default="building"),
            sa.Column("documents_total", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("documents_done", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("documents_failed", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("created_by", sa.String(64), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("activated_at", sa.DateTime(timezone=True), nullable=True),
            sa.UniqueConstraint("dataset_id", "generation", name="uq_dataset_generation"),
        )
        op.create_index("ix_dataset_index_generations_dataset_id", "dataset_index_generations", ["dataset_id"])

    if not _table_exists(bind, "dataset_document_index"):
        op.create_table(
            "dataset_document_index",
            sa.Column("document_id", sa.String(64), sa.ForeignKey("dataset_documents.id", ondelete="CASCADE"), primary_key=True),
            sa.Column("generation", sa.Integer(), primary_key=True),
            sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
            sa.Column("chunk_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("indexed_version", sa.Integer(), nullable=True),
            sa.Column("indexed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("error", sa.Text(), nullable=True),
        )

    if not _table_exists(bind, "dataset_jobs"):
        op.create_table(
            "dataset_jobs",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("tenant_id", sa.String(64), nullable=False, server_default="default"),
            sa.Column("dataset_id", sa.String(64), sa.ForeignKey("datasets.id", ondelete="CASCADE"), nullable=True),
            sa.Column("document_id", sa.String(64), nullable=True),
            sa.Column("generation", sa.Integer(), nullable=True),
            sa.Column("type", sa.String(32), nullable=False),
            sa.Column("status", sa.String(16), nullable=False, server_default="queued"),
            sa.Column("priority", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="5"),
            sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
            sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("progress_done", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("progress_total", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("stage", sa.String(64), nullable=True),
            sa.Column("error_code", sa.String(64), nullable=True),
            sa.Column("error_message", sa.Text(), nullable=True),
            sa.Column("payload_json", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        )
        op.create_index("ix_dataset_jobs_dataset_id", "dataset_jobs", ["dataset_id"])
        op.create_index("ix_dataset_jobs_status", "dataset_jobs", ["status"])
        op.create_index("ix_dataset_jobs_status_next", "dataset_jobs", ["status", "next_run_at"])

    if not _table_exists(bind, "agent_datasets"):
        op.create_table(
            "agent_datasets",
            sa.Column("tenant_id", sa.String(64), primary_key=True),
            sa.Column("profile_slug", sa.String(128), primary_key=True),
            sa.Column("dataset_id", sa.String(64), sa.ForeignKey("datasets.id", ondelete="CASCADE"), primary_key=True),
            sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("created_by", sa.String(64), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        )


def downgrade() -> None:
    bind = op.get_bind()
    for table in (
        "agent_datasets",
        "dataset_jobs",
        "dataset_document_index",
        "dataset_index_generations",
        "dataset_pages",
        "dataset_documents",
        "datasets",
        "dataset_settings",
    ):
        if _table_exists(bind, table):
            op.drop_table(table)
