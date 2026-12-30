"""Failures seen on the first upgraded installation: collection race, template URL."""

import pytest

from src.datasets import embeddings, vector_store


class _Client:
    """Qdrant double where another job creates the collection first (409)."""

    def __init__(self, created_by_other: bool):
        self.created_by_other = created_by_other
        self.checks = 0

    async def collection_exists(self, _name):
        self.checks += 1
        return self.checks > 1 and self.created_by_other

    async def create_collection(self, **_kwargs):
        raise RuntimeError("409 Conflict")

    async def create_payload_index(self, **_kwargs):
        return None


@pytest.mark.anyio
async def test_parallel_collection_creation_is_not_an_outage(monkeypatch):
    """The loser of the race continues; a real creation failure still raises."""
    monkeypatch.setattr(vector_store, "get_client", lambda: _Client(True))
    await vector_store.ensure_collection("c", 4)

    monkeypatch.setattr(vector_store, "get_client", lambda: _Client(False))
    with pytest.raises(vector_store.VectorStoreUnavailable):
        await vector_store.ensure_collection("c", 4)


def test_untouched_template_url_uses_the_builtin_model(monkeypatch):
    """The .env.example value means "not configured"; a bare host gets http://."""
    monkeypatch.setenv("AION_EMBEDDINGS_PROVIDER", "openai")
    monkeypatch.setenv("AION_EMBEDDING_MODEL", "qwen3-embedding")
    monkeypatch.setenv("AION_EMBEDDING_URL", "localhost:11434/v1/embeddings")
    assert embeddings.current_settings_profile().provider == "builtin"

    monkeypatch.setenv("AION_EMBEDDING_URL", "gpu-host:8000/v1/embeddings")
    profile = embeddings.current_settings_profile()
    assert profile.base_url == "http://gpu-host:8000/v1/embeddings"
