"""Upgrade to 2.4.0: dataset stack (Qdrant service + feature keys).

Adds the Qdrant URL/API key used by the new ``qdrant`` compose service (a
random key is generated once and kept idempotently) and the dataset flags.
"""

from __future__ import annotations

import secrets

from upgrade_lib import UpgradeContext, parse_env_simple


def upgrade(ctx: UpgradeContext) -> None:
    """Ensure the dataset environment keys exist in the deployed .env."""
    entries = parse_env_simple(ctx.env_path)
    current_key = next(
        (v for k, v, _ in entries if k == "AION_QDRANT_API_KEY"), None
    )
    if current_key is None or not current_key.strip():
        # Present but empty is just as unusable as absent (Qdrant auth broken).
        ctx.rewrite_env_key("AION_QDRANT_API_KEY", secrets.token_hex(32))
    ctx.ensure_env_key("AION_QDRANT_URL", "http://qdrant:6333")
    ctx.ensure_env_key("AION_DATASETS_ENABLED", "1")
    ctx.ensure_env_key("AION_DATASET_PARSE_CONCURRENCY", "2")
