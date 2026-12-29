"""Per-dataset model endpoint overrides (embedding, rerank, OCR).

Each dataset can keep its own endpoint/model/key for embedding, reranking and
OCR with a ``default``/``custom`` switch. ``default`` uses the global AION
Settings; ``custom`` overrides them **only** for that dataset (including the
hidden dataset of a project). API keys are stored encrypted and never returned
in clear (the GET payload masks them as ``***``).
"""

from __future__ import annotations

import base64
import json
import logging
import os
from dataclasses import dataclass
from typing import Any, Dict, Optional, Sequence, Tuple
from urllib.parse import urlsplit

from sqlalchemy import delete, select

from src.data.engine import get_async_session_maker
from src.data.models import Dataset, DatasetIndexGeneration, DatasetModelSettings
from src.datasets import errors as E
from src.datasets.embeddings import (
    EmbeddingProfile,
    current_settings_profile,
    external_configured,
)
from src.datasets.errors import DatasetError
from src.datasets.rerank import (
    RerankSettings,
    current_settings as current_rerank_settings,
)

logger = logging.getLogger("aion.datasets.model_settings")

MODES = ("default", "custom")
EMBEDDING_PROVIDERS = ("openai", "vllm", "ollama", "google", "gemini")
MASK = "***"


def normalize_api_key_input(raw: Any) -> Optional[str]:
    """Normalize a browser-submitted key.

    The edit forms show the stored mask as a placeholder; older clients could
    submit the mask plus the newly typed suffix (``***sk-...``). Treat it as the
    typed key without the mask (and reject a bare mask, which means "keep").
    """
    if raw is None:
        return None
    text = str(raw).strip()
    if text == MASK:
        return MASK
    while text.startswith(MASK) and len(text) > len(MASK):
        text = text[len(MASK) :].lstrip()
    return text


@dataclass(frozen=True)
class ModelOverride:
    """Internal effective override values (api keys decrypted, memory only)."""

    embedding_mode: str = "default"
    embedding_provider: str = "openai"
    embedding_base_url: str = ""
    embedding_model: str = ""
    embedding_api_key: str = ""
    rerank_mode: str = "default"
    rerank_base_url: str = ""
    rerank_model: str = ""
    rerank_api_key: str = ""
    ocr_mode: str = "default"
    ocr_base_url: str = ""
    ocr_model: str = ""
    ocr_api_key: str = ""


def _encrypt(secret: str) -> Optional[str]:
    if not secret:
        return None
    try:
        from src.runtime.credential_store import encrypt_value

        return encrypt_value(secret)
    except Exception:  # noqa: BLE001 - development fallback
        return base64.b64encode(secret.encode("utf-8")).decode("ascii")


def _decrypt(value: Optional[str]) -> str:
    if not value:
        return ""
    try:
        from src.runtime.credential_store import decrypt_value

        return decrypt_value(value)
    except Exception:  # noqa: BLE001
        return ""


def override_from_row(row: Optional[DatasetModelSettings]) -> ModelOverride:
    if row is None:
        return ModelOverride()
    return ModelOverride(
        embedding_mode=(row.embedding_mode or "default").lower(),
        embedding_provider=(row.embedding_provider or "openai").lower(),
        embedding_base_url=(row.embedding_base_url or "").strip(),
        embedding_model=(row.embedding_model or "").strip(),
        embedding_api_key=_decrypt(row.embedding_api_key_encrypted),
        rerank_mode=(row.rerank_mode or "default").lower(),
        rerank_base_url=(row.rerank_base_url or "").strip(),
        rerank_model=(row.rerank_model or "").strip(),
        rerank_api_key=_decrypt(row.rerank_api_key_encrypted),
        ocr_mode=(row.ocr_mode or "default").lower(),
        ocr_base_url=(row.ocr_base_url or "").strip(),
        ocr_model=(row.ocr_model or "").strip(),
        ocr_api_key=_decrypt(row.ocr_api_key_encrypted),
    )


def _masked(value: Optional[str]) -> str:
    return MASK if value else ""


def safe_row(row: Optional[DatasetModelSettings]) -> Dict[str, Any]:
    """API-safe stored values (encrypted keys masked, never decrypted)."""
    if row is None:
        return {
            "embedding": {
                "mode": "default",
                "provider": "openai",
                "base_url": "",
                "model": "",
                "api_key": "",
                "has_api_key": False,
            },
            "rerank": {
                "mode": "default",
                "base_url": "",
                "model": "",
                "api_key": "",
                "has_api_key": False,
            },
            "ocr": {
                "mode": "default",
                "base_url": "",
                "model": "",
                "api_key": "",
                "has_api_key": False,
            },
        }
    return {
        "embedding": {
            "mode": (row.embedding_mode or "default").lower(),
            "provider": (row.embedding_provider or "openai").lower(),
            "base_url": row.embedding_base_url or "",
            "model": row.embedding_model or "",
            "api_key": _masked(row.embedding_api_key_encrypted),
            "has_api_key": bool(row.embedding_api_key_encrypted),
        },
        "rerank": {
            "mode": (row.rerank_mode or "default").lower(),
            "base_url": row.rerank_base_url or "",
            "model": row.rerank_model or "",
            "api_key": _masked(row.rerank_api_key_encrypted),
            "has_api_key": bool(row.rerank_api_key_encrypted),
        },
        "ocr": {
            "mode": (row.ocr_mode or "default").lower(),
            "base_url": row.ocr_base_url or "",
            "model": row.ocr_model or "",
            "api_key": _masked(row.ocr_api_key_encrypted),
            "has_api_key": bool(row.ocr_api_key_encrypted),
        },
    }


async def get_row(dataset_id: str) -> Optional[DatasetModelSettings]:
    async with get_async_session_maker()() as session:
        return await session.get(DatasetModelSettings, dataset_id)


async def load_overrides(dataset_ids: Sequence[str]) -> Dict[str, ModelOverride]:
    ids = [i for i in set(dataset_ids) if i]
    if not ids:
        return {}
    async with get_async_session_maker()() as session:
        rows = (
            (
                await session.execute(
                    select(DatasetModelSettings).where(
                        DatasetModelSettings.dataset_id.in_(ids)
                    )
                )
            )
            .scalars()
            .all()
        )
    return {r.dataset_id: override_from_row(r) for r in rows}


def embedding_override_profile(
    override: Optional[ModelOverride],
) -> Optional[EmbeddingProfile]:
    """Custom embedding profile, or None when the dataset uses the default."""
    if override is None or override.embedding_mode != "custom":
        return None
    if not override.embedding_base_url or not override.embedding_model:
        return None
    provider = override.embedding_provider or "openai"
    if provider == "gemini":
        provider = "google"
    return EmbeddingProfile(
        provider=provider,
        base_url=override.embedding_base_url,
        model=override.embedding_model,
        api_key=override.embedding_api_key,
        dimension=0,
        allow_private=False,
    )


def embedding_profile_for_override(
    override: Optional[ModelOverride],
) -> EmbeddingProfile:
    """Effective embedding profile for indexing a dataset."""
    custom = embedding_override_profile(override)
    return custom if custom is not None else current_settings_profile()


async def embedding_profile_for_dataset(dataset: Dataset) -> EmbeddingProfile:
    row = await get_row(dataset.id)
    return embedding_profile_for_override(override_from_row(row))


def rerank_settings_for_override(
    override: Optional[ModelOverride],
) -> Optional[RerankSettings]:
    """Custom reranker settings, or None = use global Settings/logic."""
    if override is None or override.rerank_mode != "custom":
        return None
    if not override.rerank_base_url or not override.rerank_model:
        return None
    return RerankSettings(
        base_url=override.rerank_base_url,
        model=override.rerank_model,
        api_key=override.rerank_api_key,
        allow_private=False,
    )


def ocr_custom_config(override: Optional[ModelOverride]) -> Optional[Dict[str, str]]:
    if override is None or override.ocr_mode != "custom":
        return None
    if not override.ocr_base_url or not override.ocr_model:
        return None
    return {
        "base_url": override.ocr_base_url,
        "model": override.ocr_model,
        "api_key": override.ocr_api_key,
    }


async def parse_child_env(dataset_id: str) -> Dict[str, str]:
    """Extra env passed to the parse child process (custom OCR endpoint only)."""
    row = await get_row(dataset_id)
    cfg = ocr_custom_config(override_from_row(row))
    if not cfg:
        return {}
    return {"AION_DATASET_OCR_OVERRIDE": json.dumps(cfg, ensure_ascii=False)}


def _validate_url_field(
    section: str, field: str, value: str, *, allow_private: bool = True
) -> None:
    if not value.strip():
        raise DatasetError(
            E.ERR_INVALID_MODEL_SETTINGS, 422, field=f"{section}.{field}"
        )
    if field != "base_url":
        return
    validate_endpoint_url(section, value, allow_private=allow_private)


def validate_endpoint_url(
    section: str, value: str, *, allow_private: bool = True
) -> str:
    """Validate an embedding/rerank/OCR endpoint URL (resolved-IP SSRF guard)."""
    from src.security.endpoint_url import validate_endpoint_url as _validate

    try:
        return _validate(value, allow_private=allow_private)
    except ValueError as exc:
        reason = str(exc)
        if reason not in ("invalid_url", "url_not_allowed", "private_url_not_allowed"):
            reason = "invalid_url"
        raise DatasetError(
            E.ERR_INVALID_MODEL_SETTINGS,
            422,
            field=f"{section}.base_url",
            reason=reason,
        ) from exc


async def update_model_settings(
    dataset: Dataset,
    payload: Dict[str, Any],
    *,
    allow_private: bool = True,
) -> Tuple[DatasetModelSettings, bool]:
    """Apply a partial override update; returns (row, embedding_effective_changed).

    ``embedding_effective_changed`` is True when the effective embedding
    provider/URL/model/key changed and the dataset must be reindexed.
    """
    async with get_async_session_maker()() as session:
        row = await session.get(DatasetModelSettings, dataset.id)
    before = override_from_row(row)
    before_emb = embedding_profile_for_override(before)
    old_modes = {
        "embedding": (row.embedding_mode or "default").lower()
        if row is not None
        else "default",
        "rerank": (row.rerank_mode or "default").lower()
        if row is not None
        else "default",
        "ocr": (row.ocr_mode or "default").lower() if row is not None else "default",
    }
    old_endpoints = {
        "embedding": (
            (row.embedding_base_url or "").strip() if row is not None else "",
            (row.embedding_provider or "openai").lower()
            if row is not None
            else "openai",
        ),
        "rerank": (
            (row.rerank_base_url or "").strip() if row is not None else "",
            "openai",
        ),
        "ocr": ((row.ocr_base_url or "").strip() if row is not None else "", "openai"),
    }

    if row is None:
        row = DatasetModelSettings(
            dataset_id=dataset.id,
            embedding_mode="default",
            embedding_provider="openai",
            rerank_mode="default",
            ocr_mode="default",
        )
        await _ensure_row(row)
        row = await get_row(dataset.id) or row

    # Merge fields in memory first (validate before persisting).
    values = {
        "embedding_mode": row.embedding_mode or "default",
        "embedding_provider": row.embedding_provider or "openai",
        "embedding_base_url": row.embedding_base_url or "",
        "embedding_model": row.embedding_model or "",
        "rerank_mode": row.rerank_mode or "default",
        "rerank_base_url": row.rerank_base_url or "",
        "rerank_model": row.rerank_model or "",
        "ocr_mode": row.ocr_mode or "default",
        "ocr_base_url": row.ocr_base_url or "",
        "ocr_model": row.ocr_model or "",
    }
    encrypted = {
        "embedding": row.embedding_api_key_encrypted,
        "rerank": row.rerank_api_key_encrypted,
        "ocr": row.ocr_api_key_encrypted,
    }
    had_stored_key = {k: bool(v) for k, v in encrypted.items()}
    key_kept_masked: Dict[str, bool] = {}

    for section in ("embedding", "rerank", "ocr"):
        data = payload.get(section)
        if data is None:
            continue
        if not isinstance(data, dict):
            raise DatasetError(E.ERR_INVALID_MODEL_SETTINGS, 422, field=section)
        mode = str(data.get("mode") or values[f"{section}_mode"]).lower()
        if mode not in MODES:
            raise DatasetError(
                E.ERR_INVALID_MODEL_SETTINGS, 422, field=f"{section}.mode"
            )
        values[f"{section}_mode"] = mode
        if "base_url" in data and data["base_url"] is not None:
            values[f"{section}_base_url"] = str(data["base_url"]).strip()[:512]
        if "model" in data and data["model"] is not None:
            values[f"{section}_model"] = str(data["model"]).strip()[:256]
        if section == "embedding" and "provider" in data and data["provider"]:
            provider = str(data["provider"]).strip().lower()[:32]
            if provider not in EMBEDDING_PROVIDERS:
                raise DatasetError(
                    E.ERR_INVALID_MODEL_SETTINGS,
                    422,
                    field="embedding.provider",
                )
            values["embedding_provider"] = provider
        if "api_key" in data:
            key_val = normalize_api_key_input(data.get("api_key"))
            if key_val is None or key_val == MASK:
                key_kept_masked[section] = True  # keep stored secret
            elif key_val == "":
                encrypted[section] = None
                key_kept_masked[section] = False
            else:
                encrypted[section] = _encrypt(key_val)
                key_kept_masked[section] = False
        else:
            key_kept_masked[section] = True
        old_url, old_provider = old_endpoints[section]
        new_url_value = (values[f"{section}_base_url"] or "").strip()
        if mode == "custom":
            # Re-validate only a newly changed custom endpoint: an existing
            # endpoint already accepted when saved (e.g. a private URL set by a
            # super-admin) must not block a project owner saving other fields.
            unchanged_custom = (
                old_modes.get(section) == "custom"
                and bool(old_url.strip())
                and new_url_value == old_url.strip()
            )
            if not unchanged_custom:
                _validate_url_field(
                    section,
                    "base_url",
                    new_url_value,
                    allow_private=allow_private,
                )
            _validate_url_field(section, "model", values[f"{section}_model"])
            if section == "embedding":
                _validate_url_field(
                    "embedding", "provider", values["embedding_provider"]
                )
        # In "default" mode the stored custom URL is inactive: never validate
        # it as the caller's own endpoint (it may be a trusted private URL).
        new_url = values[f"{section}_base_url"].strip()
        new_provider = (
            values["embedding_provider"] if section == "embedding" else old_provider
        )
        endpoint_changed = new_url != old_url or new_provider != old_provider
        if (
            endpoint_changed
            and had_stored_key.get(section)
            and key_kept_masked.get(section, True)
        ):
            # Never send the previously stored API key to a different URL or
            # provider: the caller must explicitly provide the new key (or
            # clear it with an empty string).
            raise DatasetError(
                E.ERR_INVALID_MODEL_SETTINGS,
                422,
                field=f"{section}.api_key",
                reason="api_key_required",
            )

    async with get_async_session_maker()() as session:
        r = await session.get(DatasetModelSettings, dataset.id)
        if r is None:
            r = DatasetModelSettings(dataset_id=dataset.id)
            session.add(r)
        r.embedding_mode = values["embedding_mode"]
        r.embedding_provider = values["embedding_provider"]
        r.embedding_base_url = values["embedding_base_url"] or None
        r.embedding_model = values["embedding_model"] or None
        r.embedding_api_key_encrypted = encrypted["embedding"]
        r.rerank_mode = values["rerank_mode"]
        r.rerank_base_url = values["rerank_base_url"] or None
        r.rerank_model = values["rerank_model"] or None
        r.rerank_api_key_encrypted = encrypted["rerank"]
        r.ocr_mode = values["ocr_mode"]
        r.ocr_base_url = values["ocr_base_url"] or None
        r.ocr_model = values["ocr_model"] or None
        r.ocr_api_key_encrypted = encrypted["ocr"]
        await session.commit()
        await session.refresh(r)
    after = override_from_row(r)
    after_emb = embedding_profile_for_override(after)
    changed = (
        before_emb.provider,
        before_emb.base_url,
        before_emb.model,
        before_emb.api_key,
    ) != (
        after_emb.provider,
        after_emb.base_url,
        after_emb.model,
        after_emb.api_key,
    )
    return r, changed


async def _ensure_row(row: DatasetModelSettings) -> None:
    try:
        async with get_async_session_maker()() as session:
            session.add(row)
            await session.commit()
    except Exception:  # noqa: BLE001 - concurrent create: the other row wins
        pass


def normalize_probe_base_url(section: str, base_url: str) -> str:
    """Strip the endpoint suffix so the probe hits ``<base>/models`` once."""
    url = (base_url or "").strip().rstrip("/")
    suffixes = {
        "embedding": ("/embeddings", "/models"),
        "rerank": ("/rerank", "/models"),
        "ocr": ("/chat/completions", "/models"),
    }
    for suffix in suffixes.get(section, ("/models",)):
        if url.lower().endswith(suffix):
            url = url[: -len(suffix)].rstrip("/")
            break
    return url


def _probe_provider(section: str, provider: Optional[str]) -> str:
    if section != "embedding":
        return "openai"
    p = (provider or "openai").strip().lower()
    if p in ("google", "gemini"):
        return "gemini"
    if p in ("openai", "ollama", "vllm"):
        return p
    return "openai"


async def probe_model_endpoint(
    dataset: Optional[Dataset],
    section: str,
    base_url: str,
    *,
    provider: Optional[str] = None,
    api_key: Optional[str] = None,
    allow_private: bool = True,
) -> Dict[str, Any]:
    """Probe ``GET <base>/models`` with the dataset's stored key when masked.

    Used by the admin and project settings dialogs to list the available models
    exactly like the global Settings page. The response is the standard probe
    payload (``models.data[].id``); secrets never appear in it.
    """
    from src.runtime import llm_probe as _probe_mod

    base = normalize_probe_base_url(section, base_url)
    if not base:
        raise DatasetError(
            E.ERR_INVALID_MODEL_SETTINGS, 422, field=f"{section}.base_url"
        )
    validate_endpoint_url(section, base, allow_private=allow_private)
    key = normalize_api_key_input(api_key)
    if key is None or key == MASK:
        key = ""
        if dataset is not None:
            row = await get_row(dataset.id)
            override = override_from_row(row)
            stored_base = normalize_probe_base_url(
                section, getattr(override, f"{section}_base_url", "") or ""
            )
            stored_provider = (
                (override.embedding_provider or "openai").lower()
                if section == "embedding"
                else None
            )
            endpoint_changed = (
                stored_base.rstrip("/").lower() != base.rstrip("/").lower()
            )
            if (
                provider
                and section == "embedding"
                and (provider or "").strip().lower() != (stored_provider or "")
            ):
                endpoint_changed = True
            stored_key = getattr(override, f"{section}_api_key", "") or ""
            if stored_key and endpoint_changed:
                raise DatasetError(
                    E.ERR_INVALID_MODEL_SETTINGS,
                    422,
                    field=f"{section}.api_key",
                    reason="api_key_required",
                )
            key = stored_key
    token = _probe_mod._PROBE_ALLOW_PRIVATE_OVERRIDE.set(bool(allow_private))
    try:
        return await _probe_mod.probe_llm_connection(
            provider=_probe_provider(section, provider),
            api_base_url=base,
            api_key=(key or "").strip() or None,
        )
    except ValueError as exc:
        raise DatasetError(
            E.ERR_MODEL_PROBE_FAILED,
            502,
            section=section,
            message=str(exc),
        ) from exc
    finally:
        _probe_mod._PROBE_ALLOW_PRIVATE_OVERRIDE.reset(token)


async def delete_for_dataset(dataset_id: str) -> None:
    async with get_async_session_maker()() as session:
        await session.execute(
            delete(DatasetModelSettings).where(
                DatasetModelSettings.dataset_id == dataset_id
            )
        )
        await session.commit()


async def model_settings_payload(dataset: Dataset) -> Dict[str, Any]:
    """Full GET payload: stored overrides, effective values and outdated flag."""
    row = await get_row(dataset.id)
    override = override_from_row(row)
    safe = safe_row(row)
    emb_override = embedding_override_profile(override)
    emb_effective = (
        emb_override if emb_override is not None else current_settings_profile()
    )
    rerank_custom = rerank_settings_for_override(override)
    rerank_effective = rerank_custom or current_rerank_settings()
    ocr_cfg = ocr_custom_config(override)
    if ocr_cfg is not None:
        ocr_effective = {
            "source": "custom",
            "base_url": ocr_cfg["base_url"],
            "model": ocr_cfg["model"],
            "configured": True,
            "api_key_set": bool(ocr_cfg["api_key"]),
        }
    else:
        ocr_effective = {
            "source": "default",
            "base_url": (os.getenv("AION_OCR_BASE_URL") or "").strip(),
            "model": (os.getenv("AION_OCR_MODEL") or "").strip(),
            "configured": _global_ocr_configured(),
            "api_key_set": bool((os.getenv("AION_OCR_API_KEY") or "").strip())
            and (os.getenv("AION_OCR_API_KEY") or "").strip() != "EMPTY",
        }

    active_gen = None
    if dataset.active_generation is not None:
        async with get_async_session_maker()() as session:
            active_gen = (
                (
                    await session.execute(
                        select(DatasetIndexGeneration).where(
                            DatasetIndexGeneration.dataset_id == dataset.id,
                            DatasetIndexGeneration.generation
                            == int(dataset.active_generation),
                        )
                    )
                )
                .scalars()
                .first()
            )
    outdated = bool(
        active_gen is not None
        and (
            active_gen.provider != emb_effective.provider
            or active_gen.model != emb_effective.model
        )
    )
    return {
        **safe,
        "effective_embedding": {
            "source": "custom" if emb_override is not None else "default",
            "provider": emb_effective.provider,
            "base_url": emb_effective.base_url,
            "model": emb_effective.model,
            "builtin": not external_configured() if emb_override is None else False,
        },
        "effective_rerank": {
            "source": "custom" if rerank_custom is not None else "default",
            "base_url": rerank_effective.base_url,
            "model": rerank_effective.model,
            "configured": rerank_effective.configured,
        },
        "effective_ocr": ocr_effective,
        "embedding_outdated": outdated,
        "active_generation": (
            {
                "generation": active_gen.generation,
                "provider": active_gen.provider,
                "base_url": active_gen.base_url,
                "model": active_gen.model,
                "dimension": active_gen.dimension,
                "status": active_gen.status,
            }
            if active_gen is not None
            else None
        ),
    }


def _global_ocr_configured() -> bool:
    try:
        from src.tools.ocr_client import ocr_enabled

        return bool(ocr_enabled())
    except Exception:  # noqa: BLE001
        return False


async def save_model_settings(
    dataset: Dataset,
    payload: Dict[str, Any],
    *,
    actor: Optional[str] = None,
    allow_private: bool = True,
) -> Dict[str, Any]:
    """Update overrides and keep embeddings coherent (auto blue/green reindex).

    - Embedding override changed with an active index: start a blue/green
      reindex (new generation built with the custom endpoint); if a reindex is
      already building, leave it and report ``reindex_error=reindex_in_progress``.
    - Embedding override changed before any active index: rebuild generation 0
      with the new profile so the first upload uses it.
    - Rerank/OCR changes apply immediately (rerank at query time; OCR on new
      parses/retries of documents).
    """
    from src.data.models import (
        DatasetDocument,
        DatasetDocumentIndex,
        DatasetIndexGeneration,
    )

    row, emb_changed = await update_model_settings(
        dataset, payload, allow_private=allow_private
    )
    reindex_started = False
    reindex_generation: Optional[int] = None
    reindex_error: Optional[str] = None
    if emb_changed:
        from src.datasets import indexes
        from src.datasets.errors import DatasetError

        async with get_async_session_maker()() as session:
            fresh = await session.get(Dataset, dataset.id)
        if fresh is not None:
            dataset = fresh
        if dataset.active_generation is not None:
            try:
                gen = await indexes.start_reindex(dataset, created_by=actor)
                reindex_started = True
                reindex_generation = gen.generation
            except DatasetError as exc:
                reindex_error = exc.code
        else:
            async with get_async_session_maker()() as session:
                doc_ids = select(DatasetDocument.id).where(
                    DatasetDocument.dataset_id == dataset.id
                )
                await session.execute(
                    delete(DatasetDocumentIndex).where(
                        DatasetDocumentIndex.document_id.in_(doc_ids)
                    )
                )
                await session.execute(
                    delete(DatasetIndexGeneration).where(
                        DatasetIndexGeneration.dataset_id == dataset.id
                    )
                )
                await session.commit()
            try:
                gen = await indexes.start_reindex(dataset, created_by=actor)
                reindex_started = True
                reindex_generation = gen.generation
            except DatasetError as exc:
                reindex_error = exc.code
    data = await model_settings_payload(dataset)
    data["reindex_started"] = reindex_started
    data["reindex_generation"] = reindex_generation
    data["reindex_error"] = reindex_error
    return data
