import os
import asyncio
import logging
from pathlib import Path
from typing import Dict, Optional
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from src.access.admin_areas import (
    LEVEL_WRITE,
    level_allows,
    readable_setting,
    setting_area,
)
from src.api.auth_login import ChatAuthIdentity, admin_caller_areas, require_admin_role

from src.runtime.env_sync import (
    load_base_env,
    load_merged_env,
    reload_env_into_process,
    RUNTIME_STICKY_KEYS,
    write_admin_overrides,
)

logger = logging.getLogger("aion.settings_api")

router = APIRouter(prefix="/settings", tags=["settings"])


def _get_repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _get_data_dir() -> Path:
    repo_root = _get_repo_root()
    default_dir = "/app/data" if os.path.exists("/.dockerenv") else "data"
    data_dir_str = os.environ.get("AION_DATA_DIR", default_dir).strip()
    data_path = Path(data_dir_str)
    if not data_path.is_absolute():
        data_path = repo_root / data_path
    return data_path


def _parse_env() -> Dict[str, str]:
    return load_merged_env(repo_root=_get_repo_root(), data_dir=_get_data_dir())


def _is_sensitive_env_key(key: str) -> bool:
    if key in ("AION_LLM_API_KEY", "AION_EMBEDDINGS_API_KEY"):
        return False
    ku = key.upper()
    needles = (
        "SECRET",
        "PASSWORD",
        "_API_KEY",
        "AUTH_TOKEN",
        "INTERNAL_SECRET",
        "CHAT_AUTH",
        "OCR_API_KEY",
        "BRAVE_SEARCH_API",
        "TAVILY_API",
        # Encrypts MCP credentials and the Telegram configuration/bot tokens:
        # never returned to the client.
        "ENCRYPTION_KEY",
    )
    return any(n in ku for n in needles)


def _is_masked_placeholder(val: str) -> bool:
    v = (val or "").strip()
    if v == "***":
        return True
    if len(v) >= 4 and set(v) <= {"*", "•", "…"}:
        return True
    return False


def _mask_settings_for_get(raw: Dict[str, str]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for k, v in raw.items():
        if _is_sensitive_env_key(k) and v:
            out[k] = "***"
        else:
            out[k] = v
    return out


def _filter_settings_post(
    updates: Dict[str, str], existing: Dict[str, str] | None = None
) -> Dict[str, str]:
    """Non sovrascrivere segreti se il client re-invia il placeholder da GET mascherato."""
    out: Dict[str, str] = {}
    existing_map = existing or {}
    for k, v in updates.items():
        if _is_sensitive_env_key(k) and _is_masked_placeholder(str(v)):
            if k in existing_map and existing_map[k]:
                out[k] = existing_map[k]
            continue
        out[k] = str(v) if v is not None else ""
    return out


def _write_env(updates: Dict[str, str]):
    write_admin_overrides(
        updates,
        data_dir=_get_data_dir(),
        repo_root=_get_repo_root(),
    )


def _resolve_provider_type(env_dict: Dict[str, str]) -> str:
    adapter = (env_dict.get("AION_LLM_ADAPTER") or "").strip().lower()
    model = (env_dict.get("AION_MODEL") or "").strip().lower()

    if "anthropic" in adapter or "anthropic" in model or "claude" in model:
        return "anthropic"
    elif "google" in adapter or "gemini" in adapter or "gemini" in model:
        return "google"
    else:
        return "openai"


# The Telegram configuration lives encrypted in the DB (Admin → Telegram), not in
# the env; only the encryption key affects it, since the gateway must decrypt its
# configuration and the assistants' tokens with it.
_TELEGRAM_RELATED_KEYS = ("AION_CREDENTIAL_ENCRYPTION_KEY",)


def _telegram_changed(before: Dict[str, str], after: Dict[str, str]) -> bool:
    """True when a key the Telegram gateway depends on changed value."""
    return any(
        (before.get(k) or "") != (after.get(k) or "") for k in _TELEGRAM_RELATED_KEYS
    )


class SettingsUpdate(BaseModel):
    settings: Dict[str, str]


class RerankTestRequest(BaseModel):
    """Optional sample and unsaved settings for the reranker connection test.

    The first-setup wizard sends the values typed in the form before they are
    saved; the Settings page sends no overrides so the saved values are used.
    """

    query: str = "Che cosa prevede il documento?"
    documents: list[str] = [
        "Documento di prova sul congedo annuale.",
        "Nota senza attinenza su fatturazione elettronica.",
    ]
    base_url: Optional[str] = None
    model: Optional[str] = None
    api_key: Optional[str] = None


# Custom MCP server settings (Admin -> Settings -> MCPs). src/mcp_custom/settings.py
# reads them from os.environ on every call, so after the in-process reload they apply
# at once: a save that only touches these keys needs no backend restart.
_HOT_RELOAD_PREFIX = "AION_CUSTOM_MCP_"
# Single keys that are read per request, so they need no restart either.
_HOT_RELOAD_KEYS = ("AION_CHAT_WHATS_NEW",)

# Never editable from the web panel: it runs uploaded code without the container
# jail, i.e. inside the backend with its secrets and database. Only whoever controls
# the server's .env may set it (development only).
_ENV_ONLY_KEYS = ("AION_CUSTOM_MCP_ALLOW_UNSANDBOXED",)
_ENV_ONLY_PREFIXES = ("AION_BACKUP_", "AION_CHAT_AUTH_SECRET")


def _changed_keys(before: Dict[str, str], after: Dict[str, str]) -> set:
    """Keys whose value differs between two env maps (missing counts as empty)."""
    return {
        k
        for k in set(before) | set(after)
        if (before.get(k) or "") != (after.get(k) or "")
    }


async def _restart_custom_mcp_workers() -> None:
    """Restart the workers of every custom MCP server so new limits/kill switch apply."""
    from src.mcp_custom.install import invalidate_runtime
    from src.mcp_custom.paths import is_custom_config
    from src.mcp_manager import mcp_manager

    mcp_manager.load_registry()
    for slug, cfg in list(mcp_manager._registry.items()):
        if is_custom_config(cfg):
            await invalidate_runtime(slug)


@router.get("")
async def get_settings(auth: ChatAuthIdentity = Depends(require_admin_role)):
    """Retrieve current .env settings (segreti mascherati).

    Open to every panel user (dashboard, Hub, Metrics read it), but a caller
    who is not a super-admin only gets the keys of their own permissions plus a
    few non-secret keys shown on the dashboard (``readable_setting``).
    """
    env_dict = _parse_env()
    provider_type = _resolve_provider_type(env_dict)
    areas = await admin_caller_areas(auth)
    if areas is not None:
        # Backup configuration (and the restic binary path) is super-admin only.
        env_dict = {
            k: v
            for k, v in env_dict.items()
            if not k.startswith("AION_BACKUP_") and readable_setting(k, areas)
        }
    return {
        "settings": _mask_settings_for_get(env_dict),
        "provider_type": provider_type,
    }


def _ensure_can_write_settings(
    areas: Dict[str, str] | None, updates: Dict[str, str], existing: Dict[str, str]
) -> None:
    """403 unless the caller may write the permission of every *changed* key.

    The Settings page re-sends all values it loaded, so unchanged keys are
    ignored: only keys whose value differs from the current one count.
    Observability keys need ``observability:write``, the scheduler switch
    ``schedules``, the rest ``settings:write`` (``setting_area``).
    """
    if areas is None:
        return
    needed = {
        setting_area(k)
        for k, v in updates.items()
        if (existing.get(k) or "") != (v or "")
    }
    denied = sorted(a for a in needed if not level_allows(areas.get(a), LEVEL_WRITE))
    if denied:
        raise HTTPException(
            403,
            detail={
                "code": "permission_denied",
                "message": "Admin permission required",
                "areas": denied,
                "action": LEVEL_WRITE,
            },
        )


def _is_container_env() -> bool:
    return (
        os.path.exists("/.dockerenv")
        or os.path.exists("/run/.containerenv")
        or os.environ.get("AION_CONTAINER") == "1"
    )


async def _deferred_exit():
    await asyncio.sleep(1.5)
    logger.info("Exiting process to trigger container restart...")
    os._exit(0)


def _reload_env():
    """Reload dotenv files into os.environ and clear dependent caches."""
    try:
        reload_env_into_process()
        logger.info("AION Environment and Config reloaded successfully in-process.")
    except Exception as e:
        logger.error(f"Error reloading AION Environment: {e}")


@router.post("")
async def update_settings(
    update: SettingsUpdate, auth: ChatAuthIdentity = Depends(require_admin_role)
):
    """Update .env settings (each changed key checked against its area)."""
    try:
        existing_env = _parse_env()
        merged = _filter_settings_post(dict(update.settings), existing=existing_env)
        _ensure_can_write_settings(
            await admin_caller_areas(auth), dict(merged), existing_env
        )
        # Partial update: keys the client did not send keep their current
        # value. ``write_admin_overrides`` drops every override missing from
        # its input, so without this a page that sends only its own keys
        # (observability dialog, scheduler switch, or any caller that got a
        # per-area filtered GET) would wipe all other admin settings.
        merged = {**existing_env, **merged}
        base = load_base_env(repo_root=_get_repo_root())
        for key, value in base.items():
            if key not in merged and key not in RUNTIME_STICKY_KEYS:
                merged[key] = value

        # Validation: If provider is anthropic, AION_CHAT_MAX_TOKENS must be > AION_THINKING_TOKEN_BUDGET
        adapter = merged.get("AION_LLM_ADAPTER") or ""
        model = merged.get("AION_MODEL") or ""
        is_anthropic = (
            "anthropic" in adapter.lower()
            or "anthropic" in model.lower()
            or "claude" in model.lower()
        )

        if is_anthropic:
            max_tokens_str = merged.get("AION_CHAT_MAX_TOKENS")
            thinking_str = merged.get("AION_THINKING_TOKEN_BUDGET")
            if max_tokens_str and thinking_str:
                try:
                    max_tokens = int(max_tokens_str)
                    thinking = int(thinking_str)
                    if max_tokens <= thinking:
                        raise HTTPException(
                            status_code=400,
                            detail="For Anthropic provider, Max Chat Tokens (AION_CHAT_MAX_TOKENS) must be greater than Thinking Token Budget (AION_THINKING_TOKEN_BUDGET).",
                        )
                except ValueError:
                    raise HTTPException(
                        status_code=400,
                        detail="Max Chat Tokens and Thinking Token Budget must be valid integers.",
                    )

        # Validation: AION_LLM_TIMEOUT must be a valid integer
        timeout_str = merged.get("AION_LLM_TIMEOUT")
        if timeout_str:
            try:
                int(timeout_str)
            except ValueError:
                raise HTTPException(
                    status_code=400,
                    detail="LLM Timeout (AION_LLM_TIMEOUT) must be a valid integer.",
                )

        # Validation: Session cleanup settings must be valid non-negative integers
        cleanup_days_str = merged.get("AION_SESSION_CLEANUP_MAX_AGE_DAYS")
        if cleanup_days_str:
            try:
                if int(cleanup_days_str) < 0:
                    raise ValueError()
            except ValueError:
                raise HTTPException(
                    status_code=400,
                    detail="Session Cleanup Max Age (AION_SESSION_CLEANUP_MAX_AGE_DAYS) must be a non-negative integer.",
                )

        cleanup_interval_str = merged.get("AION_SESSION_CLEANUP_INTERVAL_SEC")
        if cleanup_interval_str:
            try:
                if int(cleanup_interval_str) < 0:
                    raise ValueError()
            except ValueError:
                raise HTTPException(
                    status_code=400,
                    detail="Session Cleanup Interval (AION_SESSION_CLEANUP_INTERVAL_SEC) must be a non-negative integer.",
                )

        changed = _changed_keys(existing_env, merged)
        blocked = sorted(
            k
            for k in changed
            if k in _ENV_ONLY_KEYS or k.startswith(_ENV_ONLY_PREFIXES)
        )
        if blocked:
            raise HTTPException(
                status_code=400,
                detail=f"{', '.join(blocked)} can only be set in the server's .env file.",
            )

        _write_env(merged)
        _reload_env()

        # Only custom MCP settings changed: already live after the reload above, no
        # restart; running custom servers restart so limits and kill switch apply.
        hot_only = bool(changed) and all(
            k.startswith(_HOT_RELOAD_PREFIX) or k in _HOT_RELOAD_KEYS for k in changed
        )
        if any(k.startswith(_HOT_RELOAD_PREFIX) for k in changed):
            asyncio.create_task(_restart_custom_mcp_workers())

        restarting = False
        if hot_only:
            pass
        elif _is_container_env():
            restarting = True
            logger.info(
                "Container environment detected. Scheduling container restart..."
            )
            asyncio.create_task(_deferred_exit())
        elif _telegram_changed(existing_env, merged):
            # Outside Docker the process stays up: restart the gateway so it reloads
            # its encrypted configuration with the new key.
            from src.channels.telegram import restart_gateway

            asyncio.create_task(restart_gateway())

        return {
            "status": "success",
            "message": "Settings updated. Restarting API container..."
            if restarting
            else "Settings updated. Some changes may require a restart.",
            "restarting": restarting,
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to update settings: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


class FSPolicyResponse(BaseModel):
    path: str
    enabled: bool
    yaml_content: str
    dev_template: str
    example_template: str


class FSPolicyUpdate(BaseModel):
    yaml_content: str
    enabled: bool


@router.get("/fs-policy", response_model=FSPolicyResponse)
async def get_fs_policy():
    """Get the current filesystem policy and templates."""
    env_dict = _parse_env()
    path_str = (env_dict.get("AION_FS_POLICY_PATH") or "").strip()
    enabled = bool(path_str)

    repo_root = _get_repo_root()
    if path_str:
        policy_path = Path(path_str).expanduser().resolve()
    else:
        policy_path = repo_root / "config" / "fs_policy.yaml"

    yaml_content = ""
    if policy_path.is_file():
        try:
            yaml_content = policy_path.read_text(encoding="utf-8")
        except Exception as e:
            logger.error(f"Failed to read policy file {policy_path}: {e}")

    dev_template_path = repo_root / "config_std" / "fs_policy.dev.yaml"
    example_template_path = repo_root / "config_std" / "fs_policy.example.yaml"

    dev_template = ""
    if dev_template_path.is_file():
        dev_template = dev_template_path.read_text(encoding="utf-8")

    example_template = ""
    if example_template_path.is_file():
        example_template = example_template_path.read_text(encoding="utf-8")

    if not yaml_content:
        yaml_content = dev_template

    return FSPolicyResponse(
        path=path_str or "config/fs_policy.yaml",
        enabled=enabled,
        yaml_content=yaml_content,
        dev_template=dev_template,
        example_template=example_template,
    )


@router.post("/fs-policy")
async def update_fs_policy(body: FSPolicyUpdate):
    """Update the filesystem policy YAML and toggle its enablement in .env."""
    try:
        env_dict = _parse_env()
        path_str = (env_dict.get("AION_FS_POLICY_PATH") or "").strip()
        if not path_str:
            path_str = "config/fs_policy.yaml"

        policy_path = Path(path_str).expanduser().resolve()

        policy_path.parent.mkdir(parents=True, exist_ok=True)
        policy_path.write_text(body.yaml_content, encoding="utf-8")

        updates = {}
        if body.enabled:
            updates["AION_FS_POLICY_PATH"] = path_str
        else:
            updates["AION_FS_POLICY_PATH"] = ""

        _write_env(updates)
        _reload_env()

        restarting = False
        if _is_container_env():
            restarting = True
            logger.info(
                "Container environment detected. Scheduling container restart..."
            )
            asyncio.create_task(_deferred_exit())

        return {
            "status": "success",
            "message": "Filesystem policy updated. Restarting API container..."
            if restarting
            else "Filesystem policy updated. Some changes may require a restart.",
            "restarting": restarting,
        }
    except Exception as e:
        logger.error(f"Failed to update filesystem policy: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


class RerankProbeRequest(BaseModel):
    """Body of ``POST /admin/settings/rerank-probe`` (discover models)."""

    base_url: str
    api_key: Optional[str] = None


@router.post("/rerank-probe")
async def probe_reranker(
    body: RerankProbeRequest,
    auth: ChatAuthIdentity = Depends(require_admin_role),
):
    """Probe the reranker service ``GET /models`` like the embedding probe.

    Accepts the service URL with or without ``/rerank`` / ``/models`` and
    reuses the saved ``AION_RERANK_API_KEY`` when the UI re-sends ``***`` or
    omits the key (the API key is optional for self-hosted rerankers).
    """
    from src.datasets import model_settings
    from src.runtime.llm_probe import probe_llm_connection

    base = model_settings.normalize_probe_base_url("rerank", body.base_url)
    if not base:
        raise HTTPException(
            422,
            detail={
                "code": "rerank_not_configured",
                "message": "Reranker URL is required.",
            },
        )
    key = body.api_key
    if key is None or key.strip() == "***":
        key = (os.getenv("AION_RERANK_API_KEY") or "").strip()
    try:
        return await probe_llm_connection(
            provider="openai",
            api_base_url=base,
            api_key=(key or "").strip() or None,
        )
    except ValueError as exc:
        raise HTTPException(
            502,
            detail={"code": "model_probe_failed", "message": str(exc)},
        ) from exc


@router.post("/rerank-test")
async def test_reranker(body: Optional[RerankTestRequest] = None):
    """Test the configured reranker endpoint (plan §6.1 / §15.1).

    Reads ``AION_RERANK_BASE_URL`` / ``AION_RERANK_MODEL`` /
    ``AION_RERANK_API_KEY`` at call time (settings saved via /admin/settings
    reload os.environ in-process), sends the dedicated ``query`` field and
    returns latency plus the scored items. Secrets are never echoed or logged.
    """
    import time as _time

    from src.datasets import rerank as _rerank

    cfg = _rerank.current_settings()
    if body is not None and (body.base_url is not None or body.model is not None):
        cfg = _rerank.RerankSettings(
            base_url=(body.base_url or "").strip(),
            model=(body.model or "").strip(),
            api_key=(body.api_key or "").strip(),
            allow_private=True,
        )
    if not cfg.configured:
        raise HTTPException(
            400,
            detail={
                "code": "rerank_not_configured",
                "message": "Set AION_RERANK_BASE_URL and AION_RERANK_MODEL first",
            },
        )
    payload = body or RerankTestRequest()
    docs = [d for d in payload.documents if d and d.strip()]
    if not docs:
        docs = RerankTestRequest().documents
    started = _time.monotonic()
    try:
        ranked = await _rerank.rerank(
            payload.query, docs, top_n=len(docs), settings=cfg
        )
    except _rerank.RerankError as exc:
        raise HTTPException(
            502, detail={"code": "rerank_unavailable", "message": str(exc)}
        )
    return {
        "ok": True,
        "latency_ms": int((_time.monotonic() - started) * 1000),
        "endpoint": cfg.endpoint(),
        "model": cfg.model,
        "results": [
            {"index": idx, "score": score, "text": docs[idx]} for idx, score in ranked
        ],
    }
