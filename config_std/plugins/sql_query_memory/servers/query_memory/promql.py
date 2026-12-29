"""PromQL cache tools of the ``query_memory`` server, for older installations.

AION no longer ships the Prometheus server. ``server.py`` adds these tools only
where one is still registered, so agents that use it keep their saved queries;
everywhere else they would only be noise in the tool list.
"""

from __future__ import annotations

from pathlib import Path

from src.mcp_registry_io import load_registry_file
from src.query_memory import memory

_REGISTRIES = (
    "config/mcp_registry.yaml",
    "config/mcp_registry.local.yaml",
    "data/mcp_registry.local.yaml",
)


def prometheus_installed(root: Path) -> bool:
    """True when a registry of the installation has a Prometheus server."""
    for rel in _REGISTRIES:
        path = root / rel
        if not path.is_file():
            continue
        try:
            slugs = load_registry_file(str(path))
        except Exception:  # an unreadable file must not stop the SQL tools
            continue
        if any("prometheus" in str(slug).lower() for slug in slugs):
            return True
    return False


async def search_known_query(
    request: str, namespace: str = "default", verified_only: bool = False
) -> str:
    """
    [PROMQL CACHE ONLY] Search the validated PromQL query cache.
    This tool is EXCLUSIVELY for Prometheus/PromQL queries —
    Do NOT use it to search past conversations or generic memory.
    To search facts and preferences, use `memory_recall` (Mnemos).
    """
    results = await memory.search(
        request, limit=5, namespace=namespace, verified_only=verified_only
    )
    if not results:
        return "No similar PromQL query found in cache. Proceed with generating a new PromQL query."

    output = "PromQL queries found in cache (sorted by relevance). Check whether any match the request:\n\n"
    for r in results:
        status = "✅ Verified" if r["is_verified"] else "⏳ Suggested"
        output += f"- ID: {r['id']} [{status}] (Score: {r['score']:.2f})\n"
        output += f'  Request: "{r["user_request"]}"\n'
        output += f"  Query PromQL: {r['promql_query']}\n\n"
    return output


async def save_successful_query(
    request: str, query: str, namespace: str = "default", is_verified: bool = False
) -> str:
    """
    [PROMQL CACHE ONLY] Save a verified PromQL query to the cache for future use.
    This tool is EXCLUSIVELY for Prometheus/PromQL queries —
    Do NOT use it to save conversations, generic facts, or user preferences.
    To persist facts and preferences, use `memory_note` (Mnemos).
    Use is_verified=True only if the PromQL query already produced correct results.
    """
    success = await memory.add(
        request, query, namespace=namespace, is_verified=is_verified
    )
    return (
        f"Saved successfully: '{request}' -> '{query}'"
        if success
        else "Error while saving to memory."
    )


async def mark_query_as_successful(id: int) -> str:
    """
    [PROMQL CACHE ONLY] Increment the success counter for a cached PromQL query.
    Use only to confirm a PromQL query produced correct results.
    After enough successes the query is verified automatically.
    """
    await memory.increment_success(id)
    return f"Success recorded for query ID {id}."


async def delete_memory_entry(id: int) -> str:
    """Permanently delete a memory entry (requires ID)."""
    success = await memory.delete_entry(id)
    return f"Entry {id} deleted." if success else "Entry not found."


async def update_memory_entry(
    id: int,
    user_request: str = None,
    promql_query: str = None,
    is_verified: bool = None,
) -> str:
    """Update an existing PromQL entry in memory."""
    success = await memory.update_entry(id, user_request, promql_query, is_verified)
    return f"Entry {id} updated." if success else "Update error or entry not found."


TOOLS = (
    search_known_query,
    save_successful_query,
    mark_query_as_successful,
    delete_memory_entry,
    update_memory_entry,
)
