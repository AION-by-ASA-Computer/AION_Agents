# src/api/admin.py
import logging
import re
import os
import yaml
import frontmatter
from typing import List, Dict, Any, Optional
from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
import io
import zipfile
import shutil
import copy
from pydantic import BaseModel, Field
from ..agent_profile import (
    InvalidProfileSlugError,
    normalize_profile_slug,
    profile_manager,
)
from ..skill_registry import skill_registry
from ..mcp_manager import mcp_manager
from ..mcp_custom.paths import is_custom_config
from ..plugins.servers import is_plugin_config
from ..security.checker import AIONAntivirus
from ..marketplaces.market_adapters import hub_aggregator, npx_invoke_args
import json
import asyncio
from datetime import datetime, timezone
from pathlib import Path
import urllib.parse
from sse_starlette.sse import EventSourceResponse
from ..mcp_connector_catalog import MS_TENANT_RE
from ..mcp_remote_install import build_remote_bridge_registry_config
from ..runtime.mcp_health import (
    classify_mcp_error,
    clear_mcp_load_errors,
    get_last_mcp_load_errors,
    merge_probe_env,
)


class FlowList(list):
    pass


def flow_list_representer(dumper, data):
    return dumper.represent_sequence("tag:yaml.org,2002:seq", data, flow_style=True)


yaml.add_representer(FlowList, flow_list_representer, Dumper=yaml.SafeDumper)
try:
    from yaml import CSafeDumper

    yaml.add_representer(FlowList, flow_list_representer, Dumper=CSafeDumper)
except ImportError:
    pass
from ..agent_pipeline import AgentPipeline
from ..main import get_agent, set_event_loop
from .auth_login import ChatAuthIdentity, admin_caller_areas, require_admin_role
from ..access import manage
from ..access.admin_areas import AREA_PROFILES, LEVEL_WRITE
from .settings_api import router as settings_router
from .admin_telegram import router as admin_telegram_router
from .ltm_admin import router as ltm_admin_router
from .admin_profile_memory import router as admin_profile_memory_router
from .cron_admin import router as cron_admin_router
from .admin_query_memory import router as admin_query_memory_router
from .admin_projects import router as admin_projects_router
from .admin_datasets import router as admin_datasets_router
from .llm_providers import router as llm_providers_router
from .metrics_api import router as metrics_router
from .version_check import router as version_check_router
from .admin_diagnostics import router as diagnostics_router
from .admin_sso import router as admin_sso_router
from .admin_whatsapp import router as admin_whatsapp_router
from .admin_stt import router as admin_stt_router
from .admin_extensions import router as admin_extensions_router
from .admin_service_accounts import router as admin_service_accounts_router
from .admin_apps import router as admin_apps_router
from .admin_custom_mcp import router as admin_custom_mcp_router
from .admin_plugins import _errors as admin_plugins_errors
from .admin_plugins import _managed as ensure_plugin_managed
from .admin_plugins import router as admin_plugins_router
from ..plugins import compose
from ..plugins import own as plugin_own
from ..plugins import store as plugin_store
from ..plugins.errors import PluginError
from .admin_audit_chain import router as admin_audit_chain_router
from .admin_network import router as admin_network_router
from ..runtime.redis_client import redis_status
from ..data.engine import get_async_session_maker
from ..mcp_connector_catalog import (
    infer_connector_id_for_registry_name,
    load_mcp_connector_catalog,
)
from ..data.user_password import (
    UserAlreadyExistsError,
    create_invited_user,
)
from ..data import api_keys as api_keys_db
from ..data.service_accounts import (
    ACCOUNT_TYPE_SERVICE,
    is_reserved_identifier,
    is_service,
)
from ..data.models import (
    Conversation,
    Message,
    SecurityScan,
    McpServerConfig,
)
from ..data.ids import new_uuid7_str
from sqlalchemy import select, delete, func

logger = logging.getLogger("aion.api.admin")

_SECRET_KEY_PATTERNS = (
    "KEY",
    "TOKEN",
    "PASSWORD",
    "SECRET",
    "AUTH",
    "PASS",
    "CREDENTIAL",
    "PRIVATE",
    "BEARER",
)


def _is_secret_key(key: str) -> bool:
    if not isinstance(key, str):
        return False
    k = key.upper()
    return any(p in k for p in _SECRET_KEY_PATTERNS)


def _is_literal_secret(val: Any) -> bool:
    if not isinstance(val, str):
        return False
    v = val.strip()
    return bool(v) and not v.startswith("${")


def _synthetic_npx_market_item(item_id: str) -> Optional[Dict[str, Any]]:
    """Build install payload from ``npx:package`` without re-searching marketplaces."""
    s = (item_id or "").strip()
    if not s.lower().startswith("npx:"):
        return None
    pkg = s.split(":", 1)[-1].strip()
    if not pkg:
        return None
    pkg.split("/")[-1].replace("@", "").replace(".", "_") or "mcp_npx"
    return {
        "id": s,
        "name": pkg,
        "source": "NPX",
        "description": f"Install via npx: {pkg}",
        "install_type": "npx",
        "npx_package": pkg,
    }


def _synthetic_github_market_item(item_id: str) -> Optional[Dict[str, Any]]:
    """Build install payload from ``github:owner/repo`` (or ``glama:``) without marketplace search."""
    from ..marketplaces.market_adapters import build_github_market_item

    s = (item_id or "").strip()
    if not s:
        return None
    low = s.lower()
    if low.startswith("github:"):
        return build_github_market_item(s)
    if low.startswith("glama:"):
        tail = s.split(":", 1)[-1].strip()
        if tail and "/" in tail:
            return build_github_market_item(f"github:{tail}")
    return None


def _find_marketplace_item(item_id: str) -> Optional[Dict[str, Any]]:
    """Resolve marketplace row by id; tries targeted queries before global search."""
    from ..marketplaces.market_adapters import build_github_market_item, hub_aggregator

    s = (item_id or "").strip()
    synthetic = _synthetic_npx_market_item(s)
    if synthetic:
        return synthetic
    synthetic = _synthetic_github_market_item(s)
    if synthetic:
        return synthetic

    queries: List[str] = []
    if s:
        queries.append(s)
    if ":" in s:
        tail = s.split(":", 1)[-1].strip()
        if tail and tail not in queries:
            queries.append(tail)
    queries.append("")

    def _canonical_github_id(raw: str) -> Optional[str]:
        item = build_github_market_item(raw)
        return str(item.get("id")) if item else None

    def _matches_item(item: Dict[str, Any], wanted: str) -> bool:
        if item.get("id") == wanted:
            return True
        low = wanted.lower()
        if low.startswith("github:") or low.startswith("glama:"):
            wanted_canon = _canonical_github_id(wanted)
            item_canon = _canonical_github_id(str(item.get("id") or ""))
            if wanted_canon and item_canon and wanted_canon == item_canon:
                return True
        if low.startswith("npx:") and item.get("install_type") == "npx":
            wanted_pkg = wanted.split(":", 1)[-1].strip().lower()
            item_pkg = (
                (item.get("npx_package") or item.get("id", "").split(":", 1)[-1])
                .strip()
                .lower()
            )
            if wanted_pkg and item_pkg == wanted_pkg:
                return True
        return False

    for q in queries:
        try:
            items = hub_aggregator.search_all(q)
        except Exception as ex:
            logger.warning("marketplace search_all(%r) failed: %s", q, ex)
            continue
        for item in items:
            if _matches_item(item, item_id):
                return dict(item)
    return None


# --- MODELS ---


class ProfileUpdate(BaseModel):
    slug: Optional[str] = None
    name: str
    description: str
    instructions: str
    skills: List[str]
    critical_skills: Optional[List[str]] = None
    mcp_servers: List[str]
    native_tool_groups: Optional[List[str]] = None
    max_agent_steps: Optional[int] = None
    agent: Optional[Dict[str, Any]] = None
    # Sub-agent allowlist (profile slugs). None = keep what the YAML already has.
    subagents: Optional[List[str]] = None
    # LLM defaults ("Modelli LLM" section): provider slug and reasoning level
    # (off|min|medium|max). Only applied when present in the request body
    # (``model_fields_set``); null clears it (= system default).
    llm_provider: Optional[str] = None
    reasoning_level: Optional[str] = None
    # "Cita fonti originali" checkbox in the agent's Dataset tab.
    cite_original_sources: Optional[bool] = None


class SkillUpdate(BaseModel):
    name: str
    content: str
    metadata: Optional[Dict[str, Any]] = None
    # New skill only: the plugin it is added to (a plugin of its own without).
    plugin: Optional[str] = None


class RegistryUpdate(BaseModel):
    servers: Dict[str, Any]


class MCPUpdate(BaseModel):
    model_config = {"extra": "ignore"}

    command: Optional[str] = "python"
    args: Optional[List[str]] = []
    env: Optional[Dict[str, str]] = {}
    description: Optional[str] = ""
    security: Optional[Dict[str, Any]] = {}
    aion_connector_id: Optional[str] = None
    type: Optional[str] = None
    url: Optional[str] = None
    remote_url: Optional[str] = None
    # Modalità credenziali che il client salverà subito dopo (none, org_shared, per_user).
    credential_mode: Optional[str] = None


class MCPInstallRequest(BaseModel):
    name: str
    script_path: str
    dependencies: Optional[List[str]] = []
    is_sandboxed: Optional[bool] = False


class ScanRequest(BaseModel):
    path: str
    persist: Optional[bool] = True


class TrustRequest(BaseModel):
    path: str


class StmConsolidateBody(BaseModel):
    session_id: str
    profile_name: str = "default"
    user_id: str = "default"
    prune_after: bool = False


router = APIRouter(
    prefix="/admin",
    tags=["admin"],
    # Tutte le route ereditano la guard: 401 senza token, 403 senza ruolo "admin".
    # Disabilitabile via AION_ADMIN_PASSWORD_AUTH=0 (escape hatch dev).
    dependencies=[Depends(require_admin_role)],
)


router.include_router(settings_router)
router.include_router(admin_telegram_router)
router.include_router(ltm_admin_router)
router.include_router(admin_profile_memory_router)
router.include_router(cron_admin_router)
router.include_router(admin_query_memory_router)
# /admin/projects*, /admin/project-settings: page Progetti (projects phase 6).
router.include_router(admin_projects_router)
# /admin/profiles/{slug}/documents*: knowledge documents of global agents.
router.include_router(admin_datasets_router)
router.include_router(llm_providers_router)
router.include_router(metrics_router)
router.include_router(version_check_router)
router.include_router(diagnostics_router)
router.include_router(admin_sso_router)
router.include_router(admin_whatsapp_router)
router.include_router(admin_stt_router)
# /admin/service-accounts: non-human accounts used by integrations via API keys.
router.include_router(admin_service_accounts_router)
router.include_router(admin_apps_router)
router.include_router(admin_extensions_router)
# /admin/mcp-custom: customer-built MCP servers uploaded from the MCP Hub.
router.include_router(admin_custom_mcp_router)
# Plugins page: installed plugins, marketplaces, installs (src/plugins).
router.include_router(admin_plugins_router)
# /admin/audit-chain*: tamper-evident activity log (page Registro attività).
router.include_router(admin_audit_chain_router)
# /admin/network: company CA and network summary of the jails (Settings -> Network).
router.include_router(admin_network_router)


def _project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _renamed(path: Path, new_name: str) -> Path:
    """Real path of ``path`` called ``new_name``, in the same folder.

    400 when the name would lead to another folder. ``realpath`` + ``startswith``
    is the guard CodeQL recognises (``py/path-injection``).
    """
    parent = os.path.realpath(path.parent)
    full = os.path.realpath(os.path.join(parent, new_name))
    if not full.startswith(parent + os.sep) or os.path.dirname(full) != parent:
        raise HTTPException(status_code=400, detail="Invalid name")
    return Path(full)


def _is_under_dir(path: Path, ancestor: Path) -> bool:
    try:
        path.resolve().relative_to(ancestor.resolve())
        return True
    except ValueError:
        return False


def _remove_market_mcp_artifacts(server_key: str, cfg: Dict[str, Any]) -> None:
    """
    Rimuove clone git / binari scaricati dal marketplace quando l'admin elimina il server.
    Sicurezza: solo sotto ``mcp_servers/`` o ``bin/`` relativi al repo.
    """
    if not cfg:
        return
    root = _project_root().resolve()
    ms_root = (root / "mcp_servers").resolve()
    bin_root = (root / "bin").resolve()

    kind = cfg.get("aion_market_install")
    has_clone_meta = kind == "git" or bool(cfg.get("aion_market_clone_path"))

    if has_clone_meta or (cfg.get("source_id") and (ms_root / server_key).is_dir()):
        rel = cfg.get("aion_market_clone_path")
        if isinstance(rel, str) and rel.strip() and has_clone_meta:
            target = (root / rel.strip()).resolve()
        else:
            target = (ms_root / server_key).resolve()
        if _is_under_dir(target, ms_root) and target.is_dir():
            shutil.rmtree(target, ignore_errors=True)
            logger.info("Rimossa directory clone MCP marketplace: %s", target)
        return

    if kind == "binary":
        rel = cfg.get("aion_market_binary_path")
        if isinstance(rel, str) and rel.strip():
            target = (root / rel.strip()).resolve()
        else:
            target = (bin_root / server_key).resolve()
        if _is_under_dir(target, bin_root) and target.is_file():
            try:
                target.unlink()
                logger.info("Rimosso binario MCP marketplace: %s", target)
            except OSError as ex:
                logger.warning("Impossibile rimuovere binario %s: %s", target, ex)


def security_reports_dir() -> Path:
    """
    Report audit sicurezza: default `admin-ui/public/reports` (pannello Next.js).
    Override assoluto: env `AION_SECURITY_REPORTS_DIR`.
    """
    override = (os.environ.get("AION_SECURITY_REPORTS_DIR") or "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return _project_root() / "admin-ui" / "public" / "reports"


def _legacy_security_reports_dir() -> Path:
    """Vecchia ubicazione (static/admin); usata solo per leggere report già salvati."""
    return _project_root() / "static" / "admin" / "reports"


_PRIVATE_SUFFIXES = (".db", ".sqlite", ".sqlite3", ".db-wal", ".db-shm", ".db-journal")


def _is_private_data_path(path: Path) -> bool:
    """True for files that may hold users' chats (data dir, DB files, env secrets)."""
    from ..session_workspace import data_root

    resolved = path.resolve()
    name = resolved.name.lower()
    if name.startswith(".env") or name.endswith(_PRIVATE_SUFFIXES):
        return True
    return _is_under_dir(resolved, data_root()) or _is_under_dir(
        resolved, _project_root() / "data"
    )


_SECRET_NAME_SUFFIXES = (".pem", ".key", ".p12", ".pfx")


def _investigable_path(raw: str) -> Optional[Path]:
    """Percorso che /security/investigate puo' leggere, oppure None.

    Solo file del progetto (i percorsi relativi delle scansioni partono dalla
    root), mai dati utente, segreti o metadati git: il contenuto finisce nel
    prompt dell'LLM e nel report salvato. ``resolve()`` segue i symlink, quindi
    un link verso l'esterno del progetto viene rifiutato.
    """
    root = _project_root().resolve()
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        candidate = root / candidate
    resolved = candidate.resolve()
    if not _is_under_dir(resolved, root) or _is_private_data_path(resolved):
        return None
    rel_parts = resolved.relative_to(root).parts
    name = resolved.name.lower()
    if ".git" in rel_parts or ".local." in name or name.endswith(_SECRET_NAME_SUFFIXES):
        return None
    return resolved


@router.get("/security/investigate")
async def investigate_code(path: str, profile: str = "Security Officer"):
    """
    Triggers an LLM-based investigation of a specific file using a selectable profile.
    Returns a stream of tokens and reasoning.
    """

    # Prima il controllo, poi l'esistenza: fuori dal progetto non si sonda nulla.
    target = _investigable_path(path)
    if target is None:
        raise HTTPException(status_code=403, detail="Path not allowed")
    if not target.is_file():
        raise HTTPException(status_code=404, detail="File not found")

    try:
        with open(target, "r", encoding="utf-8") as f:
            code_content = f.read()
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Could not read file: {str(e)}")

    set_event_loop(asyncio.get_running_loop())

    # Generate a UNIQUE session ID for each investigation to ensure a fresh context (no history)
    audit_id = f"audit_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{os.getpid()}"

    # Initialize the selected agent profile with the unique session ID
    agent_instance, profile_name = await get_agent(
        profile, session_id=audit_id, user_id="audit"
    )

    pipeline = AgentPipeline(
        agent=agent_instance,
        session_id=audit_id,
        profile_name=profile_name,
        user_id="audit",
    )

    prompt = f"EFFETTUA UN'INDAGINE DI SICUREZZA SUL SEGUENTE FILE:\nPercorso: {path}\n\nCONTENUTO DEL CODICE:\n```python\n{code_content}\n```\n\nIdentifica potenziali minacce e fornisci un verdetto finale."

    REPORTS_DIR = security_reports_dir()
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)

    async def event_generator():
        full_report_content = ""
        # Use the same audit_id generated at the top for the report filename and metadata
        report_id = audit_id
        filename = f"{report_id}.json"

        try:
            async for chunk in pipeline.run_stream(prompt):
                # The pipeline yields 'token' type for text content
                if chunk.get("type") == "token":
                    full_report_content += chunk.get("content", "")

                yield {"event": "message", "data": json.dumps(chunk)}

            # Save the report after generation
            report_data = {
                "id": report_id,
                "timestamp": datetime.now().isoformat(),
                "path": path,
                "profile": profile,
                "content": full_report_content,
            }
            with open(REPORTS_DIR / filename, "w", encoding="utf-8") as f:
                json.dump(report_data, f, indent=2)

            # Also save a markdown version for easier reading
            with open(REPORTS_DIR / f"{report_id}.md", "w", encoding="utf-8") as f:
                f.write(f"# Security Audit Report: {path}\n")
                f.write(f"- Date: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
                f.write(f"- Agent: {profile}\n\n")
                f.write("--- \n\n")
                f.write(full_report_content)

        except Exception as e:
            logger.error(f"Audit generation failed: {e}")
            yield {"event": "error", "data": json.dumps({"error": str(e)})}

    return EventSourceResponse(
        event_generator(),
        ping=15,
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/security/reports")
async def list_security_reports():
    """Lists all saved security audit reports."""
    seen: set[str] = set()
    reports: List[Dict[str, Any]] = []
    for base in (security_reports_dir(), _legacy_security_reports_dir()):
        if not base.exists():
            continue
        for f in base.glob("*.json"):
            try:
                with open(f, "r") as r:
                    data = json.load(r)
                rid = data.get("id")
                if not rid or rid in seen:
                    continue
                seen.add(rid)
                reports.append(
                    {
                        "id": rid,
                        "timestamp": data["timestamp"],
                        "path": data["path"],
                        "profile": data["profile"],
                        "filename": f.name,
                    }
                )
            except Exception:
                continue

    reports.sort(key=lambda x: x["timestamp"], reverse=True)
    return {"reports": reports}


@router.get("/security/report/{report_id}")
async def get_security_report(report_id: str):
    """Retrieves a specific security audit report."""
    primary = security_reports_dir() / f"{report_id}.json"
    legacy = _legacy_security_reports_dir() / f"{report_id}.json"
    report_path = primary if primary.exists() else legacy
    if not report_path.exists():
        raise HTTPException(status_code=404, detail="Report not found")

    with open(report_path, "r") as f:
        return json.load(f)


@router.get("/security/scans")
async def list_security_scans(limit: int = 50):
    """Lists recent static analysis scans from the database."""
    async with get_async_session_maker()() as session:
        q = select(SecurityScan).order_by(SecurityScan.timestamp.desc()).limit(limit)
        rows = (await session.execute(q)).scalars().all()
        return {
            "scans": [
                {
                    "id": r.id,
                    "timestamp": r.timestamp,
                    "target_path": r.target_path,
                    "is_safe": r.is_safe,
                }
                for r in rows
            ]
        }


@router.get("/security/scans/{scan_id}")
async def get_security_scan(scan_id: str):
    """Retrieves a specific static analysis scan result."""
    async with get_async_session_maker()() as session:
        r = await session.get(SecurityScan, scan_id)
        if not r:
            raise HTTPException(status_code=404, detail="Scan not found")

        return {
            "id": r.id,
            "timestamp": r.timestamp,
            "target_path": r.target_path,
            "is_safe": r.is_safe,
            "violations": json.loads(r.results_json),
        }


@router.post("/security/scans/{scan_id}/trust")
async def trust_security_scan(scan_id: str, req: TrustRequest):
    """Marks a specific file as trusted WITHIN a specific scan record."""
    async with get_async_session_maker()() as session:
        r = await session.get(SecurityScan, scan_id)
        if not r:
            raise HTTPException(status_code=404, detail="Scan not found")

        violations = json.loads(r.results_json)
        if req.path in violations:
            violations[req.path]["is_trusted"] = True

            # Recalculate is_safe for the record
            r.is_safe = all(
                v.get("is_trusted", False)
                or not any(
                    violation["severity"] in ["high", "critical"]
                    for violation in v.get("list", [])
                )
                for v in violations.values()
            )
            r.results_json = json.dumps(violations)
            await session.commit()

        return {"ok": True, "is_safe": r.is_safe}


# --- ROUTES ---


# --- PROFILES ---


class WizardPromptRequest(BaseModel):
    prompt: str = Field(
        ...,
        min_length=1,
        description="Prompt in linguaggio naturale per la generazione",
    )
    messages: Optional[List[Dict[str, str]]] = Field(
        None, description="Storico messaggi per affinamento multi-turn"
    )


@router.post("/profiles/wizard-generate")
async def wizard_generate_profile(req: WizardPromptRequest):
    from ..runtime.wizard_generator import generate_profile_wizard

    try:
        return await generate_profile_wizard(req.prompt, history=req.messages)
    except Exception as exc:
        logger.error("Profile wizard generation failed: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=500, detail=f"Generazione agente fallita: {exc}"
        )


@router.post("/profiles/wizard-suggest")
async def wizard_suggest_profile(req: WizardPromptRequest):
    from ..runtime.wizard_generator import suggest_profile_enhancements

    try:
        return await suggest_profile_enhancements(req.prompt, history=req.messages)
    except Exception as exc:
        logger.error("Profile wizard suggestion failed: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=500, detail=f"Generazione suggerimenti fallita: {exc}"
        )


class WizardRefineProfileRequest(BaseModel):
    prompt: str = Field(
        ..., min_length=1, description="Prompt per la modifica/affinamento in-place"
    )
    current_profile: Dict[str, Any] = Field(
        ..., description="Stato attuale dell'agente da modificare"
    )


@router.post("/profiles/wizard-refine")
async def wizard_refine_profile(req: WizardRefineProfileRequest):
    from ..runtime.wizard_generator import refine_profile_wizard

    try:
        return await refine_profile_wizard(req.prompt, req.current_profile)
    except Exception as exc:
        logger.error("Profile wizard refine failed: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail=f"Modifica agente fallita: {exc}")


@router.post("/skills/wizard-generate")
async def wizard_generate_skill(req: WizardPromptRequest):
    from ..runtime.wizard_generator import generate_skill_wizard

    try:
        return await generate_skill_wizard(req.prompt, history=req.messages)
    except Exception as exc:
        logger.error("Skill wizard generation failed: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail=f"Generazione skill fallita: {exc}")


class WizardRefineSkillRequest(BaseModel):
    prompt: str = Field(
        ...,
        min_length=1,
        description="Prompt per la modifica/affinamento in-place della skill",
    )
    current_skill: Dict[str, Any] = Field(
        ..., description="Stato attuale della skill da modificare"
    )


@router.post("/skills/wizard-refine")
async def wizard_refine_skill(req: WizardRefineSkillRequest):
    from ..runtime.wizard_generator import refine_skill_wizard

    try:
        return await refine_skill_wizard(req.prompt, req.current_skill)
    except Exception as exc:
        logger.error("Skill wizard refine failed: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail=f"Modifica skill fallita: {exc}")


def _profile_to_dict(p: Any) -> Dict[str, Any]:
    """Campi del profilo per GET ed export, comprese le chiavi del YAML
    che l'admin-ui non modifica (``max_agent_steps``, ``agent``)."""
    out: Dict[str, Any] = {
        "name": p.name,
        "description": p.description,
        "instructions": p.instructions,
        "skills": list(p.skills or []),
        "mcp_servers": list(p.mcp_servers or []),
        "native_tool_groups": list(getattr(p, "native_tool_groups", None) or []),
        "critical_skills": p.critical_skills,
        "max_agent_steps": getattr(p, "max_agent_steps", None),
        "agent": None,
        "subagents": list(getattr(p, "subagents", None) or []),
        # Flat form of the YAML ``llm`` block (see src/runtime/profile_llm.py).
        "llm_provider": getattr(p, "llm_provider", None),
        "reasoning_level": getattr(p, "reasoning_level", None),
        "cite_original_sources": bool(getattr(p, "cite_original_sources", True)),
    }
    file_path = profile_manager.profile_yaml_path(p.slug)
    if file_path.is_file():
        try:
            with open(file_path, encoding="utf-8") as f:
                raw = yaml.safe_load(f) or {}
            if isinstance(raw.get("agent"), dict):
                out["agent"] = raw["agent"]
        except Exception as exc:
            logger.warning("profile %s: cannot read agent block: %s", p.slug, exc)
    return out


def _profile_export_yaml(p: Any) -> str:
    data = {
        k: v
        for k, v in _profile_to_dict(p).items()
        if (v is not None or k not in ("max_agent_steps", "agent"))
        and not (k == "subagents" and not v)
        and k not in ("llm_provider", "reasoning_level")
    }
    # Export uses the YAML shape (``llm`` block), so the file re-imports as is.
    from ..runtime.profile_llm import yaml_llm_block

    llm_block = yaml_llm_block(
        getattr(p, "llm_provider", None), getattr(p, "reasoning_level", None)
    )
    if llm_block:
        data["llm"] = llm_block
    return yaml.dump(data, allow_unicode=True, sort_keys=False)


async def _merged_llm_block(
    p: "ProfileUpdate", existing_block: Any
) -> Optional[Dict[str, Any]]:
    """New YAML ``llm`` block for ``save_profile`` (``None`` = remove the key).

    Starts from the stored block and overrides only the fields present in the
    request. Raises 400 for an unknown reasoning level or a provider slug that
    does not exist in ``llm_providers`` (a disabled provider is accepted: the
    runtime falls back to the system default while it stays disabled).
    """
    from ..runtime.profile_llm import (
        normalize_provider_slug,
        normalize_reasoning_level,
        parse_yaml_llm_block,
        yaml_llm_block,
    )
    from ..runtime.llm_provider_lookup import provider_slug_exists

    current = parse_yaml_llm_block(existing_block)
    provider, reasoning = current.provider, current.reasoning
    if "llm_provider" in p.model_fields_set:
        provider = normalize_provider_slug(p.llm_provider)
        if provider and not await provider_slug_exists(provider):
            raise HTTPException(
                status_code=400,
                detail={"errors": [f"unknown LLM provider: {provider}"]},
            )
    if "reasoning_level" in p.model_fields_set:
        raw = (p.reasoning_level or "").strip()
        reasoning = normalize_reasoning_level(raw)
        if raw and reasoning is None:
            raise HTTPException(
                status_code=400,
                detail={"errors": [f"invalid reasoning level: {raw}"]},
            )
    return yaml_llm_block(provider, reasoning)


@router.get("/profiles")
async def list_profiles(auth: ChatAuthIdentity = Depends(require_admin_role)):
    """Every global profile, each flagged ``manageable`` for the caller.

    The list is a shared read (rule editors, bindings, filters); the Profiles
    page shows only the ``manageable`` ones (Phase 6, ``src/access/manage.py``).
    """
    scope = await manage.manageable_ids(auth, manage.RT_PROFILE)
    items = profile_manager.list_profiles()
    for item in items:
        if isinstance(item, dict):
            item["manageable"] = scope is None or item.get("slug") in scope
    return items


@router.get("/profiles/{name}")
async def get_profile(name: str, auth: ChatAuthIdentity = Depends(require_admin_role)):
    p = profile_manager.get_profile(name)
    if not p:
        raise HTTPException(status_code=404, detail="Agent not found")
    await manage.ensure_can_manage(auth, manage.RT_PROFILE, p.slug)
    return {"slug": p.slug, **_profile_to_dict(p)}


@router.post("/profiles")
async def save_profile(
    p: ProfileUpdate, auth: ChatAuthIdentity = Depends(require_admin_role)
):
    """Create or update a global profile (YAML).

    Phase 6: updating needs a manageable profile; a new profile is recorded as
    created by the caller; skills / MCP servers / native tool groups added by
    a delegated user must be usable by them (``src/access/manage.py``).
    """
    from ..runtime.profile_schema import (
        ProfileSchema,
        strip_system_skills,
        validate_profile_references,
    )
    from ..skill_registry import skill_registry
    from ..mcp_manager import mcp_manager

    # The slug becomes a file name on disk, so it comes from the request only in
    # normalized form: "Qualità & Rischi" -> "qualita_rischi", "../x" -> "x".
    # Normalization is idempotent, so existing profiles keep their file name.
    slug = normalize_profile_slug(getattr(p, "slug", None) or p.name)
    if not slug:
        raise HTTPException(
            status_code=400,
            detail="Invalid agent name: it must contain at least one letter or digit.",
        )
    try:
        # profile_yaml_path re-checks the slug and that the path stays inside
        # the profiles directory (path traversal guard, CodeQL py/path-injection).
        file_path = profile_manager.profile_yaml_path(slug, for_write=True)
        existing_path = profile_manager.profile_yaml_path(slug)
    except InvalidProfileSlugError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    existing: Dict[str, Any] = {}
    if existing_path.is_file():
        with open(existing_path, encoding="utf-8") as f:
            existing = yaml.safe_load(f) or {}
    # Phase 6 scoping: an existing profile must be manageable by the caller;
    # what they add to it must be usable by them (anti-escalation).
    is_new = not existing_path.is_file() and not profile_manager.get_profile(slug)
    if not is_new:
        await manage.ensure_can_manage(auth, manage.RT_PROFILE, slug)
    await manage.ensure_profile_items_allowed(
        auth,
        new={
            "skill": p.skills or [],
            "mcp_server": p.mcp_servers or [],
            "native_tool_group": p.native_tool_groups or [],
        },
        old={
            "skill": existing.get("skills") or [],
            "mcp_server": existing.get("mcp_servers") or [],
            "native_tool_group": existing.get("native_tool_groups") or [],
        },
    )
    # Si parte dal YAML esistente: le chiavi non gestite dall'admin-ui
    # (max_agent_steps, agent, ...) restano invariate.
    data: Dict[str, Any] = dict(existing)
    data.update(
        {
            "name": p.name,
            "description": p.description,
            "instructions": p.instructions,
            # Runtime-managed skills (``delegation``) are never written to the
            # YAML: they follow from ``subagents`` (see SYSTEM_SKILLS).
            "skills": strip_system_skills(p.skills),
            "mcp_servers": p.mcp_servers,
        }
    )
    for key in ("native_tool_groups", "critical_skills"):
        if getattr(p, key) is not None:
            data[key] = getattr(p, key)
    if isinstance(data.get("critical_skills"), list):
        data["critical_skills"] = strip_system_skills(data["critical_skills"])
    if p.subagents is not None:
        # Sub-agent allowlist: unknown slugs are a hard error here (the admin
        # picked them from a list, so an unknown one means a stale UI or a typo
        # in an API call); an empty list removes the key from the YAML.
        from ..runtime.profile_schema import normalize_subagent_slugs

        subs = normalize_subagent_slugs(p.subagents, self_slug=slug)
        unknown = [s for s in subs if profile_manager.get_profile(s) is None]
        if unknown:
            raise HTTPException(
                status_code=400,
                detail={"errors": [f"unknown sub-agent(s): {', '.join(unknown)}"]},
            )
        if subs:
            data["subagents"] = subs
        else:
            data.pop("subagents", None)
    for key in ("max_agent_steps", "agent"):
        if key in p.model_fields_set:
            if getattr(p, key) is None:
                data.pop(key, None)
            else:
                data[key] = getattr(p, key)
    if "cite_original_sources" in p.model_fields_set:
        data["cite_original_sources"] = bool(p.cite_original_sources)
    # "Modelli LLM": update the YAML ``llm`` block only for the fields sent, so
    # older clients that don't know them never wipe an existing default.
    if {"llm_provider", "reasoning_level"} & p.model_fields_set:
        data["llm"] = await _merged_llm_block(p, data.get("llm"))
        if data["llm"] is None:
            data.pop("llm")
    try:
        schema = ProfileSchema.from_yaml_dict(data, slug)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    ref_report = validate_profile_references(
        schema,
        slug,
        skill_exists=skill_registry.skill_exists,
        server_exists=mcp_manager.server_exists,
    )
    blocking = [f"{i.message}" for i in ref_report.errors]
    if blocking:
        raise HTTPException(status_code=400, detail={"errors": blocking})
    file_path.parent.mkdir(parents=True, exist_ok=True)
    with open(file_path, "w", encoding="utf-8") as f:
        yaml.dump(data, f, allow_unicode=True, sort_keys=False)
    from ..runtime.profile_sync_state import record_profile_after_admin_save

    record_profile_after_admin_save(file_path)
    profile_manager.invalidate()
    profile_manager.load_all_if_stale(force=True)
    if is_new:
        # The creator keeps managing it even if no group allows it yet.
        await manage.record_created(auth, manage.RT_PROFILE, slug)
    return {"status": "success", "file": str(file_path), "slug": slug}


@router.delete("/profiles/{name}")
async def delete_profile(
    name: str, auth: ChatAuthIdentity = Depends(require_admin_role)
):
    p = profile_manager.get_profile(name)
    # Existence first: a missing profile is a 404 for every caller, not a 403
    # "not manageable" (clients such as AION Apps tell the two apart).
    if p is None:
        raise HTTPException(status_code=404, detail="Agent not found")
    slug = p.slug
    await manage.ensure_can_manage(auth, manage.RT_PROFILE, slug)
    # Datasets stay; only the links of the deleted agent go (plan §6.9).
    from src.datasets import service as dataset_service

    await dataset_service.delete_agent_datasets(slug)
    if not profile_manager.delete_profile(name):
        raise HTTPException(status_code=404, detail="Agent not found")
    await manage.forget(manage.RT_PROFILE, slug)
    return {"status": "success"}


@router.get("/profiles/{name}/export")
async def export_profile_yaml(
    name: str, auth: ChatAuthIdentity = Depends(require_admin_role)
):
    p = profile_manager.get_profile(name)
    if not p:
        raise HTTPException(status_code=404, detail="Agent not found")
    await manage.ensure_can_manage(auth, manage.RT_PROFILE, p.slug)
    file_path = profile_manager.profile_yaml_path(p.slug)
    if not file_path.exists():
        # Genera al volo se manca il file fisico ma esiste in memoria
        content = _profile_export_yaml(p)
    else:
        with open(file_path, "r", encoding="utf-8") as f:
            content = f.read()

    return Response(
        content=content,
        media_type="application/x-yaml",
        headers={"Content-Disposition": f"attachment; filename={p.slug}.yaml"},
    )


@router.get("/profiles/export/all")
async def export_all_profiles_zip(
    auth: ChatAuthIdentity = Depends(require_admin_role),
):
    # Only the profiles the caller may manage (all for super-admins).
    scope = await manage.manageable_ids(auth, manage.RT_PROFILE)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for p in profile_manager._profiles.values():
            if scope is not None and p.slug not in scope:
                continue
            file_path = profile_manager.profile_yaml_path(p.slug)
            if file_path.exists():
                z.write(file_path, f"{p.slug}.yaml")
            else:
                z.writestr(f"{p.slug}.yaml", _profile_export_yaml(p))
    buf.seek(0)
    return Response(
        content=buf.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": "attachment; filename=all_profiles.zip"},
    )


@router.post("/profiles/import-preview")
async def import_profile_preview(file: UploadFile = File(...)):
    content = await file.read()
    try:
        data = yaml.safe_load(content)
        # Assicuriamoci che i campi minimi esistano
        if not isinstance(data, dict) or "name" not in data:
            raise ValueError(
                "Il file YAML non sembra contenere un agente valido (manca il campo 'name')"
            )
        return data
    except Exception as e:
        raise HTTPException(
            status_code=400, detail=f"Errore nel parsing YAML: {str(e)}"
        )


# --- SKILLS ---


def _reject_system_skill(name: Any, *, write: bool) -> None:
    """Refuse admin access to runtime-managed skills (``SYSTEM_SKILLS``).

    System skills such as ``delegation`` are attached automatically to the
    profiles that need them (see ``AgentProfile.resolved_skills``) and must not
    be broken by an admin edit, so the admin skill API treats them as absent:
    reads answer 404, writes answer 403 ``system_skill_read_only``.
    """
    from ..runtime.profile_schema import is_system_skill

    if not is_system_skill(name):
        return
    if write:
        raise HTTPException(status_code=403, detail="system_skill_read_only")
    raise HTTPException(status_code=404, detail="Skill not found")


def _reject_plugin_skill(name: str, *, shipped: bool = False) -> None:
    """409 on a write to a skill of an installed plugin: its files change only
    by updating the plugin (``/admin/plugins``). ``shipped`` refuses AION's own
    skills too: a changed text would be lost at the next update. A skill the
    organisation imported itself can be edited (``shipped``: a write of the text),
    not renamed or deleted alone."""
    if shipped and plugin_store.editable_skill(name):
        return
    if skill_registry.is_plugin_skill(name) or (
        shipped and skill_registry.is_shipped(name)
    ):
        raise HTTPException(status_code=409, detail="plugin_managed")


def _reject_plugin_server(server_slug: str) -> None:
    """409 when an older MCP endpoint would change a server of an installed
    plugin: command, credentials and removal belong to ``/admin/plugins``."""
    mcp_manager.load_registry()
    if is_plugin_config(mcp_manager._registry.get(server_slug)):
        raise HTTPException(
            status_code=409,
            detail={
                "error": "plugin_managed",
                "message": f"'{server_slug}' belongs to a plugin: manage it there.",
            },
        )


@router.get("/skills")
async def list_skills(
    status: Optional[str] = Query(None),
    auth: ChatAuthIdentity = Depends(require_admin_role),
):
    """Elenco skill con descrizioni, tags, status e metriche view.

    Phase 6: delegated users (``skills`` permission, not super-admin) get only
    the skills they may manage (``src/access/manage.py``).
    """
    from ..runtime.skill_view_metrics import view_counts

    skill_registry.reload_if_stale()
    scope = await manage.manageable_ids(auth, manage.RT_SKILL)
    counts = view_counts()
    result: Dict[str, Dict[str, Any]] = {}
    from ..runtime.profile_schema import is_system_skill

    for name in skill_registry.get_all_names():
        # Runtime-managed skills are invisible to admins (see _reject_system_skill).
        if is_system_skill(name):
            continue
        meta = skill_registry.get_meta(name) or {}
        st = meta.get("status") or "verified"
        if status and st != status:
            continue
        if scope is not None and name not in scope:
            continue
        result[name] = {
            "description": meta.get("description") or "",
            "tags": meta.get("tags") or [],
            "status": st,
            "source": meta.get("source") or "curated",
            "view_count": int(counts.get(name, 0)),
        }
    return result


@router.post("/skills/{name}/promote")
async def promote_skill(
    name: str, auth: ChatAuthIdentity = Depends(require_admin_role)
):
    """Approve a learned skill: it becomes a plugin of the organisation.

    The promoter is recorded as its creator, so a delegated user keeps
    managing the skill once it is no longer a draft.
    """
    _reject_system_skill(name, write=False)
    await manage.ensure_can_manage(auth, manage.RT_SKILL, name)
    skill_registry.reload_if_stale()
    path = skill_registry.get_skill_path(name)
    if not path or not path.is_file():
        raise HTTPException(status_code=404, detail="Skill not found")
    try:
        post = frontmatter.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    meta = dict(post.metadata) if post.metadata else {}
    meta["status"] = "verified"
    meta.setdefault("source", meta.get("source") or "generated")
    post.metadata = meta
    meta["name"] = name
    if not skill_registry.is_shipped(name):  # already approved otherwise
        skill_registry.write_skill(name, frontmatter.dumps(post))
    await manage.record_created(auth, manage.RT_SKILL, name)
    return {"status": "verified", "name": name}


class SkillRename(BaseModel):
    new_name: str


_SKILL_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


@router.post("/skills/{name}/rename")
async def rename_skill(
    name: str,
    body: SkillRename,
    auth: ChatAuthIdentity = Depends(require_admin_role),
):
    """Rename a skill on disk and rewrite every profile that references it."""
    from ..runtime.profile_sync_state import record_profile_after_admin_save

    await manage.ensure_can_manage(auth, manage.RT_SKILL, name)
    _reject_plugin_skill(name)

    new = body.new_name.strip().lower().replace(" ", "_")
    if not _SKILL_SLUG_RE.fullmatch(new):
        raise HTTPException(
            status_code=400,
            detail="Invalid name: use lowercase letters, digits, '_' or '-'.",
        )
    # Belt-and-suspenders: strip any path component so `new` can never be
    # anything but a bare filename, regardless of what the regex above allows.
    new = os.path.basename(new)
    _reject_system_skill(name, write=False)
    _reject_system_skill(new, write=True)
    skill_registry.reload()
    path = skill_registry.get_skill_path(name)
    if not path:
        raise HTTPException(status_code=404, detail="Skill not found")
    if new == name:
        return {"status": "unchanged", "name": name, "profiles": []}
    if skill_registry.skill_exists(new):
        raise HTTPException(
            status_code=409, detail=f"A skill named '{new}' already exists"
        )
    fallback = skill_registry.curated_fallback_dir.resolve()
    from_fallback = (
        fallback == path.resolve().parent or fallback in path.resolve().parents
    )

    roots = {
        skill_registry.curated_dir.resolve(),
        skill_registry.generated_dir.resolve(),
    }
    is_package = (
        path.name.lower() in ("skill.md", "index.md")
        and path.parent.resolve() not in roots
    )
    if from_fallback:
        # Shipped skills are read-only: copy into a plugin of the organisation;
        # the old name gets hidden below.
        new_file = skill_registry.write_skill(new, path.read_text(encoding="utf-8"))
    elif is_package:
        dest_dir = _renamed(path.parent, new)
        if dest_dir.exists():
            raise HTTPException(
                status_code=409, detail=f"'{dest_dir.name}' already exists on disk"
            )
        path.parent.rename(dest_dir)
        new_file = dest_dir / path.name
    else:
        new_file = _renamed(path, f"{new}.md")
        if new_file.exists():
            raise HTTPException(
                status_code=409, detail=f"'{new_file.name}' already exists on disk"
            )
        path.rename(new_file)

    skill_registry.unhide(new)
    # The frontmatter `name` wins over the file stem when the registry loads skills.
    post = frontmatter.loads(new_file.read_text(encoding="utf-8"))
    post.metadata["name"] = new
    new_file.write_text(frontmatter.dumps(post), encoding="utf-8")

    skill_registry.reload()
    if skill_registry.skill_exists(name):
        # A shipped copy (config_std) still defines the old name: hide it so it's a rename, not a copy.
        skill_registry.hide(name)

    plugin_own.rename_linked_skill(skill_registry.own_dir, name, new)

    updated: List[str] = []
    profile_manager.load_all()
    for p in list(profile_manager._profiles.values()):
        in_skills = name in (p.skills or [])
        in_critical = name in (p.critical_skills or [])
        if not (in_skills or in_critical):
            continue
        src_path = profile_manager.profile_yaml_path(p.slug)
        data = yaml.safe_load(src_path.read_text(encoding="utf-8")) or {}
        for key in ("skills", "critical_skills"):
            items = data.get(key)
            if isinstance(items, list):
                data[key] = [new if x == name else x for x in items]
        out = profile_manager.profile_yaml_path(p.slug, for_write=True)
        out.parent.mkdir(parents=True, exist_ok=True)
        with open(out, "w", encoding="utf-8") as fh:
            yaml.dump(data, fh, allow_unicode=True, sort_keys=False)
        record_profile_after_admin_save(out)
        updated.append(p.name)

    profile_manager.invalidate()
    profile_manager.load_all_if_stale(force=True)
    skill_registry.reload()
    # The creator row follows the new name (group rules keep the old id, as
    # before Phase 6: the admin re-grants the renamed skill).
    await manage.rename(manage.RT_SKILL, name, new)
    return {"status": "success", "name": new, "profiles": updated}


@router.get("/skills/{name}")
async def get_skill(name: str, auth: ChatAuthIdentity = Depends(require_admin_role)):
    _reject_system_skill(name, write=False)
    await manage.ensure_can_manage(auth, manage.RT_SKILL, name)
    skill_registry.reload()
    content = skill_registry.get_skill(name)
    if content is None:
        raise HTTPException(status_code=404, detail="Skill not found")
    meta = skill_registry.get_meta(name) or {}
    return {
        "name": name,
        "content": content,
        "metadata": {
            "description": meta.get("description", ""),
            "tags": meta.get("tags") or [],
        },
    }


@router.post("/skills")
async def save_skill(
    s: SkillUpdate, auth: ChatAuthIdentity = Depends(require_admin_role)
):
    """Create or update a skill (Markdown with frontmatter).

    Phase 6: updating needs a manageable skill; a new skill is recorded as
    created by the caller (``src/access/manage.py``).
    """
    _reject_system_skill(s.name, write=True)
    _reject_plugin_skill(s.name, shipped=True)
    is_new = not skill_registry.skill_exists(s.name)
    if s.plugin:
        # Whoever manages the whole plugin may add to it; never over another skill.
        with admin_plugins_errors():
            await ensure_plugin_managed(auth, s.plugin)
            if not is_new:
                raise PluginError("skill_exists", f"'{s.name}' already exists")
    if not is_new:
        await manage.ensure_can_manage(auth, manage.RT_SKILL, s.name)
    skill_registry.unhide(s.name)

    # Parse potential existing frontmatter in the input content
    try:
        post = frontmatter.loads(s.content)
        content_body = post.content or ""
        meta = dict(post.metadata) if post.metadata else {}
    except Exception:
        content_body = s.content
        meta = {}

    # Get existing metadata from registry
    existing_meta = skill_registry.get_meta(s.name)
    merged_meta = {}
    if existing_meta:
        merged_meta.update(existing_meta)

    # Merge metadata passed explicitly in the request
    if s.metadata:
        merged_meta.update(s.metadata)

    # Update with parsed meta (which takes precedence)
    merged_meta.update(meta)

    # The frontmatter `name` wins over the file name when the registry loads
    # skills, so it must not be used to overwrite a system skill either.
    _reject_system_skill(merged_meta.get("name"), write=True)

    # Ensure minimal keys
    imported = None if is_new else plugin_store.find_skill(s.name)
    if imported:
        # The plugin knows it by its short name, the agents by ``<plugin>__<name>``.
        merged_meta["name"] = imported[1].name
    if "name" not in merged_meta:
        merged_meta["name"] = s.name
    if "description" not in merged_meta:
        merged_meta["description"] = s.name.replace("_", " ").title()
    if "tags" not in merged_meta:
        merged_meta["tags"] = []
    if "status" not in merged_meta:
        merged_meta["status"] = "verified"
    if "source" not in merged_meta:
        merged_meta["source"] = "curated"
    if "version" not in merged_meta:
        merged_meta["version"] = 1

    if "tags" in merged_meta and isinstance(merged_meta["tags"], list):
        merged_meta["tags"] = FlowList(merged_meta["tags"])

    new_post = frontmatter.Post(content=content_body, **merged_meta)
    serialized = frontmatter.dumps(new_post)

    if imported:
        await asyncio.to_thread(plugin_store.write_skill, s.name, serialized)
        skill_registry.reload()
    elif s.plugin:
        # The registry loads a skill under the name in its text.
        new_post.metadata["name"] = s.name
        serialized = frontmatter.dumps(new_post)
        # Agents that have the whole plugin get the new skill only when the
        # caller may also edit agents.
        areas = await admin_caller_areas(auth)
        with admin_plugins_errors():
            await compose.add_skill(
                s.plugin,
                s.name,
                serialized,
                actor=getattr(auth, "identifier", None) or "admin",
                agents=areas is None or areas.get(AREA_PROFILES) == LEVEL_WRITE,
            )
    else:
        skill_registry.write_skill(s.name, serialized)
    if is_new:
        await manage.record_created(auth, manage.RT_SKILL, s.name)
    return {"status": "success"}


@router.delete("/skills/{name}")
async def delete_skill(name: str, auth: ChatAuthIdentity = Depends(require_admin_role)):
    from ..agent_profile import profile_manager

    await manage.ensure_can_manage(auth, manage.RT_SKILL, name)
    _reject_system_skill(name, write=True)
    _reject_plugin_skill(name)

    # Ricarica e verifica utilizzo nei profili
    profile_manager.load_all()
    referencing_profiles = []
    for p in profile_manager._profiles.values():
        if name in p.skills or (p.critical_skills and name in p.critical_skills):
            referencing_profiles.append(p.name)

    if referencing_profiles:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "skill_in_use",
                "message": f"Impossibile eliminare la skill. È in uso nei seguenti agenti: {', '.join(referencing_profiles)}",
                "profiles": referencing_profiles,
            },
        )

    with admin_plugins_errors():
        compose.ensure_not_linked(skills=[name])

    if not skill_registry.delete_skill(name):
        raise HTTPException(status_code=404, detail="Skill not found")
    await manage.forget(manage.RT_SKILL, name)
    return {"status": "success"}


@router.get("/skills/{name}/export")
async def export_skill_md(
    name: str, auth: ChatAuthIdentity = Depends(require_admin_role)
):
    _reject_system_skill(name, write=False)
    await manage.ensure_can_manage(auth, manage.RT_SKILL, name)
    skill_registry.reload()
    path = skill_registry.get_skill_path(name)

    if path and path.is_file():
        try:
            with open(path, "r", encoding="utf-8") as f:
                content = f.read()
        except Exception as e:
            raise HTTPException(
                status_code=500, detail=f"Could not read skill file: {e}"
            )
    else:
        # Fallback if file not found physically, serialize in memory
        body = skill_registry.get_skill_full(name)
        if body is None:
            raise HTTPException(status_code=404, detail="Skill not found")
        meta = skill_registry.get_meta(name) or {}
        new_post = frontmatter.Post(content=body, **meta)
        content = frontmatter.dumps(new_post)

    return Response(
        content=content,
        media_type="text/markdown",
        headers={"Content-Disposition": f"attachment; filename={name}.md"},
    )


@router.get("/skills/export/all")
async def export_all_skills_zip(
    auth: ChatAuthIdentity = Depends(require_admin_role),
):
    buf = io.BytesIO()
    skill_registry.reload()
    # Only the skills the caller may manage (all for super-admins).
    scope = await manage.manageable_ids(auth, manage.RT_SKILL)
    base_path = Path("config/skills").resolve()
    with zipfile.ZipFile(buf, "w") as z:
        from ..runtime.profile_schema import is_system_skill

        seen: set[str] = set()
        for name in skill_registry.get_all_names():
            if scope is not None and name not in scope:
                continue
            if is_system_skill(name):
                continue  # runtime-managed, not exported to admins
            entry = skill_registry._skills.get(name) or {}
            path = Path(entry.get("path") or "")
            if not path.is_file() or str(path) in seen:
                continue
            seen.add(str(path))
            try:
                arcname = path.relative_to(base_path)
            except ValueError:
                arcname = Path(name) / path.name
            z.write(path, str(arcname))
    buf.seek(0)
    return Response(
        content=buf.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": "attachment; filename=all_skills.zip"},
    )


@router.post("/skills/import-preview")
async def import_skill_preview(file: UploadFile = File(...)):
    filename = file.filename or "imported_skill.md"
    if not filename.endswith(".md"):
        raise HTTPException(
            status_code=400, detail="Only .md files are supported for preview."
        )

    content = await file.read()
    try:
        text_content = content.decode("utf-8")
        name = filename.replace(".md", "")

        try:
            post = frontmatter.loads(text_content)
            content_body = post.content or ""
            metadata = dict(post.metadata) if post.metadata else {}
        except Exception:
            content_body = text_content
            metadata = {}

        return {"name": name, "content": content_body, "metadata": metadata}
    except Exception as e:
        raise HTTPException(
            status_code=400, detail=f"Errore nella lettura del file: {str(e)}"
        )


# --- MODULAR MCP HUB ---


# Keys of a registry entry that may hold credentials: values are masked for
# service-account keys, which only need to know which servers exist.
_REGISTRY_SECRET_KEYS = ("env", "headers")
_REGISTRY_REDACTED = "***"


def _redact_registry_entry(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """Copy of a registry entry with env/header values (and any key that looks
    like a secret) masked. Names are kept so the caller can see what is set."""
    out: Dict[str, Any] = {}
    for k, v in cfg.items():
        low = str(k).lower()
        if k in _REGISTRY_SECRET_KEYS and isinstance(v, dict):
            out[k] = {name: _REGISTRY_REDACTED for name in v}
        elif any(t in low for t in ("secret", "token", "password", "api_key")):
            out[k] = _REGISTRY_REDACTED
        else:
            out[k] = v
    return out


@router.get("/registry")
async def get_registry(auth: ChatAuthIdentity = Depends(require_admin_role)):
    """Merged MCP registry. Each server is flagged ``manageable`` (Phase 6):
    the MCP Hub of a delegated user shows only those; the profile editor
    reads the whole list as a catalogue."""
    mcp_manager.load_registry()
    scope = await manage.manageable_ids(auth, manage.RT_MCP)
    res = {}
    for name, cfg in mcp_manager._registry.items():
        # Service-account keys never see credential values (env, headers).
        c = _redact_registry_entry(cfg) if auth.via == "api_key" else dict(cfg)
        c["is_base"] = name in mcp_manager._registry_base
        c["manageable"] = scope is None or name in scope
        res[name] = c
    return res


@router.get("/native-tools")
async def get_native_tools():
    from ..runtime.native_tools.registry_io import load_merged_native_tool_registry

    return load_merged_native_tool_registry()


@router.get("/mcp/connector-catalog")
async def mcp_connector_catalog():
    """Curated enterprise connectors (YAML): docs + registry hints; servers are third-party."""
    return load_mcp_connector_catalog()


class McpIntegrationCreate(BaseModel):
    server_slug: str
    display_name: str
    description: Optional[str] = None
    icon_url: Optional[str] = None
    category: Optional[str] = None
    is_enabled_for_users: bool = False
    requires_user_credentials: bool = False
    credential_mode: str = "none"
    credential_schema: Optional[List[Dict[str, Any]]] = None
    oauth_config: Optional[Dict[str, Any]] = None
    schema_override: bool = False
    user_may_disable: bool = True


class McpIntegrationUpdate(BaseModel):
    display_name: Optional[str] = None
    description: Optional[str] = None
    icon_url: Optional[str] = None
    category: Optional[str] = None
    is_enabled_for_users: Optional[bool] = None
    requires_user_credentials: Optional[bool] = None
    credential_mode: Optional[str] = None
    credential_schema: Optional[List[Dict[str, Any]]] = None
    oauth_config: Optional[Dict[str, Any]] = None
    schema_override: bool = False
    apply_suggested_env: bool = False
    user_may_disable: Optional[bool] = None


class McpIntegrationAdviseBody(BaseModel):
    server_slug: Optional[str] = None
    connector_id: Optional[str] = None
    admin_message: Optional[str] = None


_OAUTH_DISCOVERED_ENDPOINT_KEYS = (
    "authorization_endpoint",
    "registration_endpoint",
    "resource",
)


def _oauth_config_for_admin(raw_json: Optional[str]) -> Dict[str, Any]:
    """oauth_config per la risposta admin: il client_secret non esce mai in chiaro."""
    try:
        cfg = json.loads(raw_json or "{}")
    except Exception:
        cfg = {}
    if not isinstance(cfg, dict):
        cfg = {}
    secret_set = bool(str(cfg.pop("client_secret", "") or "").strip())
    cfg.pop("client_secret_encrypted", None)
    cfg["client_secret"] = ""
    cfg["client_secret_set"] = secret_set
    return cfg


def _merge_admin_oauth_config(
    stored_json: Optional[str], incoming: Dict[str, Any]
) -> Dict[str, Any]:
    """
    Unisce l'oauth_config inviato dall'admin con quello salvato.

    - ``{}`` azzera la configurazione.
    - Valori vuoti non sovrascrivono (il form non conosce gli endpoint scoperti a
      runtime e riceve il client_secret mascherato), tranne ``client_id`` che si può
      svuotare esplicitamente per tornare alla registrazione dinamica.
    - Un client_id cambiato o svuotato invalida secret e provenienza precedenti.
    - Un authorization_server cambiato invalida gli endpoint scoperti e un client
      ottenuto via registrazione dinamica.
    """
    if not incoming:
        return {}
    try:
        stored = json.loads(stored_json or "{}")
    except Exception:
        stored = {}
    if not isinstance(stored, dict):
        stored = {}
    merged = dict(stored)

    old_as = str(stored.get("authorization_server") or "").strip()
    new_as = str(incoming.get("authorization_server") or "").strip()
    stale_dynamic_id = ""
    if new_as and old_as and new_as != old_as:
        for key in _OAUTH_DISCOVERED_ENDPOINT_KEYS:
            merged.pop(key, None)
        if stored.get("client_id_source") == "dynamic_registration":
            stale_dynamic_id = str(stored.get("client_id") or "").strip()
            for key in ("client_id", "client_secret", "client_id_source"):
                merged.pop(key, None)

    if "client_id" in incoming:
        new_id = str(incoming.get("client_id") or "").strip()
        if new_id and new_id == stale_dynamic_id:
            # Il form rimanda il client dinamico del vecchio server: non vale più.
            new_id = ""
        if new_id != str(merged.get("client_id") or "").strip():
            merged.pop("client_secret", None)
            merged.pop("client_id_source", None)
        if new_id:
            merged["client_id"] = new_id
        else:
            merged.pop("client_id", None)

    for key, value in incoming.items():
        if key in ("client_id", "client_secret_set", "client_id_source"):
            continue
        if key == "extra_scopes":
            # The admin may remove every extra scope: an empty list is a value here.
            merged[key] = _clean_extra_scopes(value)
            continue
        if key == "tenant":
            # Microsoft authority picked in the preinstalled dialog (see
            # with_microsoft_tenant): an unknown value is dropped, not stored.
            tenant = str(value or "").strip()
            if tenant and MS_TENANT_RE.match(tenant):
                merged[key] = tenant
            else:
                merged.pop(key, None)
            continue
        if value in (None, "", [], {}):
            continue
        merged[key] = value
    return merged


def _clean_extra_scopes(value: Any) -> List[str]:
    """Admin-added OAuth scopes: trimmed, deduplicated, no spaces inside a scope."""
    out: List[str] = []
    for item in value if isinstance(value, list) else []:
        for part in str(item or "").split():
            if part and part not in out:
                out.append(part[:512])
    return out[:50]


def _mcp_integration_to_dict(
    r: McpServerConfig, *, in_registry: bool
) -> Dict[str, Any]:
    from ..runtime.mcp_integration_integrity import (
        build_suggested_env_yaml_block,
        enrich_credential_schema_with_env_placeholders,
    )

    from ..runtime.mcp_integration_helpers import strip_oauth_user_fields_for_server

    mode = getattr(r, "credential_mode", None) or "none"
    schema = json.loads(r.credential_schema_json or "[]")
    schema = strip_oauth_user_fields_for_server(
        schema,
        r.server_slug,
        mcp_manager.get_server_config(r.server_slug),
        connector_id=getattr(r, "aion_connector_id", None),
    )
    schema = enrich_credential_schema_with_env_placeholders(
        schema, r.server_slug, credential_mode=mode
    )
    return {
        "id": r.id,
        "server_slug": r.server_slug,
        "display_name": r.display_name,
        "description": r.description,
        "icon_url": r.icon_url,
        "category": r.category,
        "is_enabled_for_users": r.is_enabled_for_users,
        "requires_user_credentials": r.requires_user_credentials,
        "credential_mode": mode,
        "aion_connector_id": getattr(r, "aion_connector_id", None),
        "user_may_disable": bool(getattr(r, "user_may_disable", True)),
        "credential_schema": schema,
        "oauth_config": _oauth_config_for_admin(r.oauth_config_json),
        "is_in_registry": in_registry,
        "suggested_env_yaml": build_suggested_env_yaml_block(
            r.server_slug, schema, credential_mode=mode
        ),
        "created_at": r.created_at,
        "updated_at": r.updated_at,
    }


@router.get("/mcp-integrations")
async def admin_list_mcp_integrations(
    auth: ChatAuthIdentity = Depends(require_admin_role),
):
    """Lista configurazioni integrazione MCP + server nel registry senza riga DB.

    Each integration is flagged ``manageable`` for the caller (Phase 6).
    """
    mcp_manager.load_registry()
    registry_servers = mcp_manager.get_all_servers()
    scope = await manage.manageable_ids(auth, manage.RT_MCP)
    async with get_async_session_maker()() as session:
        rows = (await session.execute(select(McpServerConfig))).scalars().all()
    configured_slugs = {r.server_slug for r in rows}
    return {
        "integrations": [
            {
                **_mcp_integration_to_dict(
                    r, in_registry=r.server_slug in registry_servers
                ),
                "manageable": scope is None or r.server_slug in scope,
            }
            for r in rows
        ],
        "registry_servers_not_configured": [
            s for s in registry_servers if s not in configured_slugs
        ],
    }


@router.post("/mcp-integrations")
async def admin_create_mcp_integration(
    body: McpIntegrationCreate,
    auth: ChatAuthIdentity = Depends(require_admin_role),
):
    """Create the integration settings of an installed server (Hub →
    Configura); Phase 6: only for a server the caller may manage."""
    await manage.ensure_can_manage(auth, manage.RT_MCP, body.server_slug)
    new_id: str
    async with get_async_session_maker()() as session:
        exists = (
            (
                await session.execute(
                    select(McpServerConfig).where(
                        McpServerConfig.server_slug == body.server_slug
                    )
                )
            )
            .scalars()
            .first()
        )
        if exists:
            raise HTTPException(
                status_code=409,
                detail="Integration with this server_slug already exists",
            )
        mode = (
            body.credential_mode
            if body.credential_mode in ("none", "org_shared", "per_user")
            else "none"
        )
        req_creds = (
            body.requires_user_credentials
            if body.requires_user_credentials
            else mode == "per_user"
        )
        new_cfg = McpServerConfig(
            id=new_uuid7_str(),
            server_slug=body.server_slug,
            display_name=body.display_name,
            description=body.description,
            icon_url=body.icon_url,
            category=body.category,
            is_enabled_for_users=body.is_enabled_for_users,
            requires_user_credentials=req_creds,
            credential_mode=mode,
            user_may_disable=body.user_may_disable,
            credential_schema_json=json.dumps(body.credential_schema or []),
            oauth_config_json=json.dumps(
                _merge_admin_oauth_config(None, body.oauth_config or {})
            ),
        )
        session.add(new_cfg)
        await session.commit()
        new_id = new_cfg.id
    return {"ok": True, "id": new_id}


@router.patch("/mcp-integrations/{server_slug}")
async def admin_update_mcp_integration(
    server_slug: str,
    body: McpIntegrationUpdate,
    auth: ChatAuthIdentity = Depends(require_admin_role),
):
    await manage.ensure_can_manage(auth, manage.RT_MCP, server_slug)
    from ..mcp_integration_sync import (
        credential_schema_from_connector,
        load_mcp_connector_catalog,
        merge_suggested_env_into_registry,
        resolve_connector_row_for_mcp_server,
    )

    mcp_manager.load_registry()
    # Customer-built servers: credential mode/schema belong to aion-mcp.yaml, the UI
    # can only toggle availability and user options (src/mcp_custom/integration.py).
    # The same holds for the servers of plugins, whose settings are in the plugin.
    reg_cfg = mcp_manager._registry.get(server_slug)
    if is_custom_config(reg_cfg) or is_plugin_config(reg_cfg):
        body = body.model_copy(
            update={
                "credential_mode": None,
                "requires_user_credentials": None,
                "credential_schema": None,
                "schema_override": False,
                "apply_suggested_env": False,
                # A plugin may need the organisation's own OAuth client.
                "oauth_config": body.oauth_config
                if is_plugin_config(reg_cfg)
                else None,
            }
        )
    async with get_async_session_maker()() as session:
        row = (
            (
                await session.execute(
                    select(McpServerConfig).where(
                        McpServerConfig.server_slug == server_slug
                    )
                )
            )
            .scalars()
            .first()
        )
        if not row:
            raise HTTPException(status_code=404, detail="Integration not found")
        if body.display_name is not None:
            row.display_name = body.display_name
        if body.description is not None:
            row.description = body.description
        if body.icon_url is not None:
            row.icon_url = body.icon_url
        if body.category is not None:
            row.category = body.category
        if body.is_enabled_for_users is not None:
            row.is_enabled_for_users = body.is_enabled_for_users
        if body.credential_mode is not None and body.credential_mode in (
            "none",
            "org_shared",
            "per_user",
        ):
            row.credential_mode = body.credential_mode
            if body.requires_user_credentials is None:
                row.requires_user_credentials = body.credential_mode == "per_user"
        if body.requires_user_credentials is not None:
            row.requires_user_credentials = body.requires_user_credentials
        if body.credential_schema is not None:
            connector_id = row.aion_connector_id
            if not body.schema_override and connector_id:
                catalog = load_mcp_connector_catalog()
                cfg = mcp_manager._registry.get(server_slug) or {}
                conn = resolve_connector_row_for_mcp_server(server_slug, cfg, catalog)
                row.credential_schema_json = json.dumps(
                    credential_schema_from_connector(conn)
                )
            else:
                from ..runtime.mcp_integration_helpers import (
                    strip_oauth_user_fields_for_server,
                )

                row.credential_schema_json = json.dumps(
                    strip_oauth_user_fields_for_server(
                        body.credential_schema,
                        server_slug,
                        mcp_manager.get_server_config(server_slug),
                        connector_id=row.aion_connector_id,
                    )
                )
        if body.oauth_config is not None:
            row.oauth_config_json = json.dumps(
                _merge_admin_oauth_config(row.oauth_config_json, body.oauth_config)
            )
        if body.user_may_disable is not None:
            row.user_may_disable = body.user_may_disable
        row.updated_at = datetime.now(timezone.utc)
        mode_after = row.credential_mode or "none"
        await session.commit()

    if body.apply_suggested_env and mode_after in ("per_user", "org_shared"):
        schema_for_env = None
        if body.schema_override and body.credential_schema is not None:
            from ..runtime.mcp_integration_helpers import (
                strip_oauth_user_fields_for_server,
            )

            schema_for_env = strip_oauth_user_fields_for_server(
                body.credential_schema,
                server_slug,
                mcp_manager.get_server_config(server_slug),
                connector_id=getattr(row, "aion_connector_id", None) if row else None,
            )
        elif row and row.credential_schema_json:
            try:
                schema_for_env = json.loads(row.credential_schema_json)
            except Exception:
                schema_for_env = None
        merge_suggested_env_into_registry(
            server_slug,
            mode_after,
            credential_schema=schema_for_env,
            force_replace_schema_env=True,
        )

    # The credential mode decides where placeholders are resolved from at spawn.
    await _invalidate_mcp_runtime(server_slug)
    return {"ok": True}


@router.post("/mcp-integrations/sync-from-registry")
async def admin_sync_mcp_integrations_from_registry(server_slug: Optional[str] = None):
    from ..mcp_integration_sync import (
        sync_all_mcp_server_configs_from_registry,
        sync_mcp_server_config_from_registry,
    )

    if server_slug:
        row = await sync_mcp_server_config_from_registry(server_slug)
        if not row:
            raise HTTPException(status_code=404, detail="Server not in registry")
        return {"ok": True, "server_slug": server_slug}
    return {"ok": True, **(await sync_all_mcp_server_configs_from_registry())}


@router.get("/mcp-integrations/{server_slug}/preview")
async def admin_preview_mcp_integration(
    server_slug: str,
    credential_mode: Optional[str] = None,
    auth: ChatAuthIdentity = Depends(require_admin_role),
):
    from ..mcp_integration_sync import build_integration_preview

    await manage.ensure_can_manage(auth, manage.RT_MCP, server_slug)

    preview = build_integration_preview(server_slug, credential_mode=credential_mode)
    if not preview.get("ok"):
        raise HTTPException(status_code=404, detail=preview.get("error", "Not found"))
    conn = preview.pop("connector", None)
    if conn:
        preview["connector_id"] = conn.get("id")
        preview["connector_title"] = conn.get("title")
        preview["integration_hints"] = conn.get("integration_hints")
        preview["official_doc_url"] = conn.get("official_doc_url")
        preview["agent_guidance"] = conn.get("agent_guidance")
    return preview


@router.post("/mcp-integrations/advise")
async def admin_advise_mcp_integration(body: McpIntegrationAdviseBody):
    from ..mcp_integration_sync import (
        build_integration_preview,
        load_mcp_connector_catalog,
    )

    _log = logging.getLogger("aion.admin.advise")

    slug = (body.server_slug or "").strip()
    if not slug and body.connector_id:
        try:
            catalog = load_mcp_connector_catalog()
            for c in catalog.get("connectors") or []:
                if isinstance(c, dict) and c.get("id") == body.connector_id:
                    hints = c.get("mcp_name_hints") or [body.connector_id]
                    slug = str(hints[0]) if hints else body.connector_id
                    break
        except Exception as e:
            _log.warning("Errore risoluzione connector_id: %s", e)
    if not slug:
        raise HTTPException(
            status_code=400, detail="server_slug or connector_id required"
        )

    # --- build_integration_preview con error handling ---
    preview: dict = {}
    try:
        preview = build_integration_preview(slug)
    except Exception as e:
        _log.exception("build_integration_preview fallita per %s", slug)
        preview = {"ok": False, "error": str(e)}
    if not preview.get("ok"):
        raise HTTPException(
            status_code=404,
            detail=preview.get("error", f"Server '{slug}' not in registry"),
        )

    mode: str = preview.get("credential_mode") or "none"
    schema: list = preview.get("credential_schema") or []
    connector: dict = preview.get("connector") or {}
    current_env: dict = preview.get("current_env") or {}
    warnings_list: list = preview.get("warnings") or []
    discovery_info: dict = preview.get("discovery") or {}

    yaml_env = (
        preview.get(
            "suggested_env_per_user"
            if mode == "per_user"
            else "suggested_env_org_shared"
        )
        or {}
    )
    env_yaml = (
        "\n".join(f'    {k}: "{v}"' for k, v in yaml_env.items())
        if yaml_env
        else "    # nessuna"
    )

    # --- AI analysis via LLM (async) ---
    steps_md = ""
    llm_used = False
    llm_error: str | None = None
    llm_available = False
    try:
        from src.runtime.llm_adapter import resolve_llm_endpoint

        llm_url, _ = resolve_llm_endpoint()
        llm_available = bool(llm_url)
    except Exception:
        pass

    if llm_available:
        try:
            _log.info(
                "Chiamata LLM advise per %s (mode=%s, schema=%d campi)",
                slug,
                mode,
                len(schema),
            )
            steps_md, llm_error = await _call_llm_advise_async(
                slug,
                mode,
                schema,
                connector,
                current_env,
                warnings_list,
                body.admin_message if hasattr(body, "admin_message") else None,
                discovery_info=discovery_info,
            )
            if steps_md and len(steps_md.strip()) > 50:
                llm_used = True
                _log.info("LLM advise OK per %s (%d caratteri)", slug, len(steps_md))
            else:
                llm_used = False
                if not llm_error:
                    llm_error = "Risposta LLM troppo breve o vuota"
                _log.warning("LLM advise vuota/breve per %s: %s", slug, llm_error)
        except Exception as e:
            llm_error = str(e)
            steps_md = ""
            _log.exception("LLM advise fallita per %s", slug)

    # Fallback: report ricco da discovery (wizard completo anche senza LLM)
    if not steps_md:
        steps_md = _build_discovery_advise_markdown(slug, preview, llm_error)

    # --- Estrai il JSON dalla risposta AI o dal fallback discovery ---
    ai_config = _parse_ai_json_from_markdown(steps_md)

    # Costruisci config_suggestion: prioritizza AI, fallback discovery/preview
    if ai_config:
        ai_mode = ai_config.get("credential_mode", mode)
        ai_env = ai_config.get("env_variables") or {}
        ai_schema = ai_config.get("credential_schema") or schema

        # Normalizza i placeholder generici SLUG → slug reale
        slug_upper = slug.upper().replace("-", "_")
        normalized_env = {}
        for k, v in ai_env.items():
            if isinstance(v, str) and "AION_USER_SLUG__" in v:
                v = v.replace("AION_USER_SLUG__", f"AION_USER_{slug_upper}__")
            normalized_env[k] = v
        ai_env = normalized_env

        config_suggestion = {
            "credential_mode": ai_mode,
            "requires_user_credentials": ai_mode == "per_user",
            "is_enabled_for_users": ai_config.get(
                "is_enabled_for_users", ai_mode != "none"
            ),
            "user_may_disable": ai_config.get(
                "user_may_disable", ai_mode == "per_user"
            ),
            "apply_suggested_env": ai_config.get(
                "apply_suggested_env", ai_mode in ("per_user", "org_shared")
            ),
            "suggested_env": ai_env,
            "credential_schema": ai_schema,
            "warnings": ai_config.get("warnings") or warnings_list,
            "rationale": ai_config.get("rationale", ""),
            "_source": "ai",
        }
        # Se l'AI ha cambiato la modalità, aggiorna anche i valori di ritorno
        if ai_mode != mode:
            mode = ai_mode
            yaml_env = ai_env
            schema = ai_schema
    else:
        config_suggestion = _config_suggestion_from_preview(slug, preview)
        if llm_error:
            config_suggestion["warnings"] = list(
                config_suggestion.get("warnings") or []
            ) + [f"Analisi LLM: {llm_error}"]

    config_suggestion = _reconcile_config_with_discovery(
        config_suggestion, slug, preview
    )
    mode = config_suggestion.get("credential_mode", mode)
    schema = config_suggestion.get("credential_schema") or schema
    yaml_env = config_suggestion.get("suggested_env") or yaml_env
    env_yaml = (
        "\n".join(f'    {k}: "{v}"' for k, v in yaml_env.items())
        if yaml_env
        else "    # nessuna"
    )

    return {
        "server_slug": slug,
        "credential_mode": mode,
        "credential_schema": schema,
        "suggested_env": yaml_env,
        "suggested_registry_env_yaml": f"env:\n{env_yaml}",
        "warnings": config_suggestion.get("warnings") or warnings_list,
        "steps_markdown": steps_md,
        "llm_used": llm_used,
        "llm_error": llm_error,
        "config_suggestion": config_suggestion,
        "discovery": discovery_info,
    }


def _parse_ai_json_from_markdown(markdown_text: str) -> dict | None:
    """Estrae il primo blocco JSON valido da una risposta markdown dell'AI.
    Cerca pattern ```json ... ``` o { ... } direttamente nel testo.
    """
    import json as _json
    import re as _re
    import logging as _logging

    _log = _logging.getLogger("aion.admin.advise")
    if not markdown_text or not isinstance(markdown_text, str):
        return None

    # Strategia 1: cerca blocco ```json ... ```
    json_block = _re.search(r"```json\s*\n(.*?)\n```", markdown_text, _re.DOTALL)
    if json_block:
        try:
            return _json.loads(json_block.group(1))
        except _json.JSONDecodeError:
            pass

    # Strategia 2: cerca credential_mode e prova a estrarre JSON con parentesi bilanciate
    # (gestisce JSON annidati come credential_schema array di oggetti, env_variables nested)
    for cred_match in _re.finditer(
        r'"credential_mode"\s*:\s*"(?:none|org_shared|per_user)"',
        markdown_text,
    ):
        # Cerca la parentesi graffa di apertura più vicina prima del match
        start = markdown_text.rfind("{", 0, cred_match.start())
        if start < 0:
            continue
        # Cerca la parentesi di chiusura bilanciata
        depth = 0
        end = -1
        for i in range(start, min(len(markdown_text), start + 8000)):
            if markdown_text[i] == "{":
                depth += 1
            elif markdown_text[i] == "}":
                depth -= 1
                if depth == 0:
                    end = i
                    break
        if end > start:
            try:
                return _json.loads(markdown_text[start : end + 1])
            except _json.JSONDecodeError:
                continue

    # Strategia 3: cerca qualsiasi JSON object semplice che sembri valido
    for match in _re.finditer(r"\{[^{}]*\}", markdown_text, _re.DOTALL):
        try:
            obj = _json.loads(match.group())
            if "credential_mode" in obj:
                return obj
        except _json.JSONDecodeError:
            continue

    _log.info("_parse_ai_json_from_markdown: nessun JSON valido trovato")
    return None


def _config_suggestion_from_preview(slug: str, preview: dict) -> dict:
    """Config strutturata da discovery/preview (wizard funziona anche senza LLM)."""
    from ..mcp_integration_sync import (
        suggest_registry_env_for_org_shared,
        suggest_registry_env_for_per_user,
    )

    mode = preview.get("credential_mode") or "none"
    schema = preview.get("credential_schema") or []
    if mode == "per_user":
        suggested_env = preview.get(
            "suggested_env_per_user"
        ) or suggest_registry_env_for_per_user(slug, schema)
    elif mode == "org_shared":
        suggested_env = preview.get(
            "suggested_env_org_shared"
        ) or suggest_registry_env_for_org_shared(schema)
    else:
        suggested_env = {}
    return {
        "credential_mode": mode,
        "requires_user_credentials": mode == "per_user",
        "is_enabled_for_users": mode != "none",
        "user_may_disable": mode == "per_user",
        "apply_suggested_env": mode in ("per_user", "org_shared"),
        "suggested_env": suggested_env,
        "credential_schema": schema,
        "warnings": list(preview.get("warnings") or []),
        "rationale": "Generato da rilevamento automatico (README/sorgenti/registry).",
        "_source": "discovery",
    }


def _build_discovery_advise_markdown(
    slug: str, preview: dict, llm_error: str | None = None
) -> str:
    """Report wizard quando l'LLM non risponde in tempo."""
    mode = preview.get("credential_mode") or "none"
    schema = preview.get("credential_schema") or []
    discovery = preview.get("discovery") or {}
    lines = [
        f"# Configurazione MCP: `{slug}`",
        "",
        "## Riepilogo (automatico)",
        f"Server installato in `mcp_servers/`. Modalità credenziali rilevata: **{mode}**.",
        "",
    ]
    if discovery.get("env_keys"):
        lines.append("### Variabili rilevate")
        for k in discovery.get("env_keys") or []:
            lines.append(f"- `{k}`")
        lines.append("")
    if schema:
        lines.append("### Schema credenziali")
        for f in schema:
            req = "obbligatorio" if f.get("required") else "opzionale"
            lines.append(f"- `{f.get('key')}` ({f.get('type', 'text')}, {req})")
        lines.append("")
    if mode == "per_user":
        lines.extend(
            [
                "## Passi admin",
                "1. Abilita «Disponibile in chat».",
                "2. Applica env suggerito (placeholder `${AION_USER_*}`).",
                "3. Aggiungi lo slug all'agente (`mcp_servers`).",
                "4. Gli utenti compilano **Le mie integrazioni** in chat-ui.",
            ]
        )
    elif mode == "org_shared":
        lines.extend(
            [
                "## Passi admin",
                "1. Imposta i secret in `.env` host o nel form Hub.",
                "2. Applica env suggerito nel registry.",
                "3. Abilita chat e agente.",
            ]
        )
    else:
        lines.append(
            "Nessuna credenziale env rilevata; verifica README (config file vs env)."
        )
    if llm_error:
        lines.extend(["", f"---\n⚠️ Analisi LLM non disponibile: {llm_error}"])
    cfg = _config_suggestion_from_preview(slug, preview)
    import json as _json

    lines.extend(
        [
            "",
            "## Configurazione JSON",
            "```json",
            _json.dumps(cfg, indent=2, ensure_ascii=False),
            "```",
        ]
    )
    return "\n".join(lines)


def _reconcile_config_with_discovery(config: dict, slug: str, preview: dict) -> dict:
    """Se la discovery trova env di autenticazione, non lasciare credential_mode=none dall'LLM."""
    from ..mcp_integration_sync import suggest_registry_env_for_per_user

    discovery = preview.get("discovery") or {}
    if not discovery.get("has_env_auth"):
        return config
    preview_schema = preview.get("credential_schema") or []
    preview_mode = preview.get("credential_mode") or "none"
    out = dict(config)
    if (
        out.get("credential_mode") in ("none", "org_shared")
        and preview_mode == "per_user"
    ):
        out["credential_mode"] = "per_user"
        out["requires_user_credentials"] = True
        out["apply_suggested_env"] = True
        out["is_enabled_for_users"] = out.get("is_enabled_for_users", True)
        if not out.get("credential_schema"):
            out["credential_schema"] = preview_schema
        if not out.get("suggested_env") and preview_schema:
            out["suggested_env"] = suggest_registry_env_for_per_user(
                slug, preview_schema
            )
        warns = list(out.get("warnings") or [])
        warns.append(
            "Correzione automatica: rilevate variabili d'ambiente per credenziali nel server; "
            "modalità «none» non applicabile (il README può anche citare config.toml)."
        )
        out["warnings"] = warns
        src = str(out.get("_source") or "ai")
        out["_source"] = src if "discovery" in src else f"{src}+discovery"
    return out


async def _call_llm_advise_async(
    slug: str,
    mode: str,
    schema: list,
    connector: dict,
    current_env: dict,
    warnings: list,
    admin_message: str | None = None,
    *,
    discovery_info: dict | None = None,
) -> tuple[str, str | None]:
    """Chiama l'LLM in modo asincrono per un'analisi approfondita del server MCP.

    Returns: (markdown_response, error_string_or_None)
    """
    import json as _json
    import logging as _logging

    _log = _logging.getLogger("aion.admin.advise")

    try:
        from src.runtime.llm_adapter import resolve_llm_credentials

        base, model, token = resolve_llm_credentials()
        if not base.endswith("/v1"):
            base = base + "/v1" if "/v1" not in base else base.split("/v1")[0] + "/v1"
        base.rstrip("/") + "/chat/completions"
    except Exception as e:
        return "", f"Errore costruzione URL LLM: {e}"

    from ..mcp_server_files import read_mcp_server_files

    server_files_context = read_mcp_server_files(slug)
    connector_info = ""
    if connector:
        try:
            connector_info = _json.dumps(
                {
                    "title": connector.get("title", ""),
                    "category": connector.get("category", ""),
                    "credential_fields": connector.get("credential_fields", []),
                },
                indent=2,
            )
        except Exception:
            pass

    system_prompt = (
        "Sei un esperto di configurazione MCP (Model Context Protocol) per AION Agent. "
        "Analizza i FILE REALI del server MCP (README.md, package.json, codice sorgente) "
        "che ti vengono forniti e produci una guida passo-passo in italiano per l'amministratore.\n\n"
        "REGOLE FONDAMENTALI:\n"
        "- Leggi ATTENTAMENTE il README.md: contiene le istruzioni di setup e le variabili d'ambiente richieste\n"
        "- Cerca nel README sezioni come 'Setup', 'Configuration', 'Environment Variables', '.env'\n"
        "- Se il README mostra variabili come EMAIL_USER, EMAIL_PASSWORD, API_KEY, TOKEN → "
        "il server richiede credenziali PER UTENTE (credential_mode=per_user)\n"
        "- Se il README non menziona credenziali ma richiede config generiche → credential_mode=org_shared\n"
        "- Se il README documenta SOLO config.toml/XDG senza alcuna variabile env per account → credential_mode=none\n"
        "- IMPORTANTE: molti server documentano config.toml E anche env (es. MCP_EMAIL_ADDRESS, EMAIL_USER, "
        "process.env.API_KEY). In quel caso preferisci per_user con le variabili env, non none.\n"
        "- Elenca TUTTE le variabili trovate, con tipo (password per token/secret, text per config)\n\n"
        "Dopo l'analisi, includi SEMPRE un blocco JSON con la configurazione:\n"
        "```json\n{\n"
        '  "credential_mode": "none|org_shared|per_user",\n'
        '  "requires_user_credentials": true/false,\n'
        '  "is_enabled_for_users": true/false,\n'
        '  "user_may_disable": true/false,\n'
        '  "apply_suggested_env": true/false,\n'
        '  "env_variables": {\n'
        '    "NOME_VAR": "${AION_USER_SLUG__NOME_VAR}" (se per_user) oppure "${NOME_VAR}" (se org_shared),\n'
        '    "...": "..."\n'
        "  },\n"
        '  "credential_schema": [\n'
        '    {"key": "EMAIL_USER", "label": "Email", "type": "text", "required": true},\n'
        '    {"key": "EMAIL_PASSWORD", "label": "Password", "type": "password", "required": true}\n'
        "  ],\n"
        '  "rationale": "spiegazione del perché questa modalità"\n'
        "}\n```"
    )

    user_prompt = (
        f"## Server MCP da analizzare\n\n"
        f"- **Slug:** `{slug}`\n"
        f"- **Modalità credenziali rilevata automaticamente:** `{mode}`\n"
        f"- **Schema credenziali dal catalogo:** {len(schema)} campi\n"
    )
    if server_files_context:
        user_prompt += (
            f"\n### File del server MCP (fonte primaria)\n{server_files_context}\n"
        )
    if connector_info:
        user_prompt += f"\n### Connettore catalogato\n```json\n{connector_info}\n```\n"
    if schema:
        for f in schema:
            try:
                req = " (obbligatorio)" if f.get("required") else " (opzionale)"
                user_prompt += f"- `{f.get('key', '?')}`: {f.get('label', '?')} — tipo: {f.get('type', 'text')}{req}\n"
            except Exception:
                pass
    if current_env:
        try:
            safe_env = {}
            for k, v in current_env.items():
                s = str(v) if v is not None else ""
                safe_env[k] = s[:80] + "..." if len(s) > 80 else s
            user_prompt += f"\n### Variabili d'ambiente attuali\n```json\n{_json.dumps(safe_env, indent=2, ensure_ascii=False)}\n```\n"
        except Exception:
            pass
    if warnings:
        user_prompt += (
            "\n### Avvertenze automatiche\n"
            + "\n".join(f"- ⚠ {w}" for w in warnings)
            + "\n"
        )
    if discovery_info:
        try:
            user_prompt += (
                f"\n### Rilevamento automatico AION (pre-LLM)\n"
                f"- Modalità suggerita: `{discovery_info.get('credential_mode_hint', 'none')}`\n"
                f"- Env rilevate: {', '.join(discovery_info.get('env_keys') or []) or '(nessuna)'}\n"
                f"- Fonti: {', '.join(discovery_info.get('sources') or [])}\n"
                f"- Solo file config (TOML/XDG): {discovery_info.get('config_file_auth')}\n"
                f"- Auth via env: {discovery_info.get('has_env_auth')}\n"
                f"Usa questo blocco se coerente con i file; correggi l'LLM se propone «none» ma ci sono env di login.\n"
            )
        except Exception:
            pass
    if admin_message:
        user_prompt += f"\n### Nota dell'amministratore\n{admin_message}\n"

    user_prompt += (
        "\n## Istruzioni\n"
        "Analizza i file del server MCP (README.md, package.json, codice sorgente) e produci:\n"
        "1. **Riepilogo:** cosa fa questo server, basandoti sui file reali letti\n"
        "2. **Modalità credenziali:** `none`/`org_shared`/`per_user` spiegando perché. "
        "Se il README mostra variabili come EMAIL_USER, EMAIL_PASSWORD, IMAP_HOST, "
        "il server richiede credenziali → modalità `per_user` (ogni utente ha le proprie)\n"
        "3. **Variabili necessarie:** elenca TUTTE le variabili d'ambiente trovate nei file "
        "(README.md, .env.example, codice). Per ciascuna indica: nome, tipo (sensibile/configurazione), "
        "obbligatorietà, descrizione. Cerca pattern come `process.env.XXX`, `dotenv`, sezioni `.env` nel README\n"
        "4. **Configurazione admin:** passi concreti da eseguire in MCP Hub per questo server specifico\n"
        "5. **Impatto utenti:** cosa vedranno in chat-ui\n"
        "6. **Blocco JSON** con la configurazione esatta\n"
    )

    try:
        # Advise: cap token basso (risposta strutturata breve). Chat usa AION_CHAT_MAX_TOKENS.
        advise_cap = int(os.getenv("AION_MCP_ADVISE_MAX_TOKENS", "2048"))
        chat_cap = int(os.getenv("AION_CHAT_MAX_TOKENS", "4096"))
        max_tokens = min(advise_cap, chat_cap) if chat_cap > 0 else advise_cap
        advise_timeout = float(
            os.getenv("AION_MCP_ADVISE_TIMEOUT", os.getenv("AION_LLM_TIMEOUT", "120"))
        )
        # Disabilita reasoning su advise: riduce latenza e evita content=null su modelli
        # thinking. Usa enable_thinking=False (vLLM-native) invece di reasoning_effort=none
        # (OpenAI compat, non sempre supportato da backend come vLLM/Qwen).
        # Env var AION_MCP_ADVISE_DISABLE_REASONING (default: 1) — imposta a 0 per abilitare reasoning.
        _disable_reasoning = (
            os.getenv("AION_MCP_ADVISE_DISABLE_REASONING", "1").strip().lower()
        )
        generation_kwargs = {
            "temperature": 0.2,
            "max_tokens": max_tokens,
        }
        if _disable_reasoning not in ("0", "false", "no", "off"):
            generation_kwargs["extra_body"] = {
                "chat_template_kwargs": {"enable_thinking": False}
            }

        from src.runtime.llm_lite_llm_adapter import LiteLLMChatGeneratorWrapper
        from haystack.dataclasses import ChatMessage
        from haystack.utils import Secret

        generator = LiteLLMChatGeneratorWrapper(
            model=model,
            api_base_url=base,
            api_key=Secret.from_token(token),
            timeout=advise_timeout,
            generation_kwargs=generation_kwargs,
        )

        chat_messages = [
            ChatMessage.from_system(system_prompt),
            ChatMessage.from_user(user_prompt),
        ]

        res = await generator.run_async(messages=chat_messages)
        if not res or "replies" not in res or not res["replies"]:
            return "", "Nessuna risposta ricevuta dall'LLM"

        reply = res["replies"][0]
        content = reply.text
        meta = reply.meta or {}
        reasoning = meta.get("reasoning") or meta.get("reasoning_content") or ""

        if content is None or len(content.strip()) < 50:
            # Fallback reasoning
            if isinstance(reasoning, str) and len(reasoning.strip()) > 100:
                import re as _re

                json_block = _re.search(
                    r"```json\s*\n(.*?)\n```", reasoning, _re.DOTALL
                )
                if json_block:
                    return json_block.group(0).strip(), None

                cred_match = _re.search(
                    r'"credential_mode"\s*:\s*"(?:none|org_shared|per_user)"', reasoning
                )
                if cred_match:
                    start = reasoning.rfind("{", 0, cred_match.start())
                    if start >= 0:
                        depth = 0
                        for i in range(start, min(len(reasoning), start + 8000)):
                            if reasoning[i] == "{":
                                depth += 1
                            elif reasoning[i] == "}":
                                depth -= 1
                                if depth == 0:
                                    candidate = reasoning[start : i + 1]
                                    try:
                                        _json.loads(candidate)
                                        return candidate.strip(), None
                                    except _json.JSONDecodeError:
                                        pass
                                    break

                # fallback ultimo terzo del reasoning
                third = max(len(reasoning) // 3, 500)
                return reasoning[-third:].strip(), None

            # Riprova con max_tokens incrementato se cut-off
            finish = meta.get("finish_reason", "?")
            if finish == "length" and max_tokens < 8192:
                _log.warning(
                    "LLM content corto (finish=length), riprovo con max_tokens=8192 e reasoning disabilitato"
                )
                generation_kwargs["max_tokens"] = 8192
                generation_kwargs["extra_body"] = {
                    "chat_template_kwargs": {"enable_thinking": False}
                }

                generator2 = LiteLLMChatGeneratorWrapper(
                    model=model,
                    api_base_url=base,
                    api_key=Secret.from_token(token),
                    timeout=90.0,
                    generation_kwargs=generation_kwargs,
                )
                res2 = await generator2.run_async(messages=chat_messages)
                if res2 and "replies" in res2 and res2["replies"]:
                    content2 = res2["replies"][0].text
                    if isinstance(content2, str) and len(content2.strip()) > 50:
                        return content2.strip(), None

            return "", f"LLM non ha prodotto contenuto valido (finish_reason={finish})."

        return content.strip(), None

    except Exception as e:
        _log.exception("LLM advise fallita per %s", slug)
        return "", str(e)


@router.post("/mcp-integrations/{server_slug}/apply-suggested-env")
async def admin_apply_suggested_env(
    server_slug: str,
    credential_mode: str = "per_user",
    auth: ChatAuthIdentity = Depends(require_admin_role),
):
    from ..mcp_integration_sync import apply_integration_config

    await manage.ensure_can_manage(auth, manage.RT_MCP, server_slug)

    if credential_mode not in ("per_user", "org_shared"):
        raise HTTPException(
            status_code=400, detail="credential_mode must be per_user or org_shared"
        )
    _reject_plugin_server(server_slug)
    if is_custom_config(mcp_manager._registry.get(server_slug)):
        # The env of a custom server is built at activation from its manifest; a
        # "suggested env" would overwrite it with heuristics.
        raise HTTPException(
            status_code=409,
            detail={
                "error": "custom_mcp_manifest_owned",
                "message": "Credentials of a custom MCP server are defined by its aion-mcp.yaml.",
            },
        )
    db_schema = None
    async with get_async_session_maker()() as session:
        row = (
            (
                await session.execute(
                    select(McpServerConfig).where(
                        McpServerConfig.server_slug == server_slug
                    )
                )
            )
            .scalars()
            .first()
        )
        if row and row.credential_schema_json:
            try:
                db_schema = json.loads(row.credential_schema_json)
            except Exception:
                db_schema = None

    result = await apply_integration_config(
        server_slug,
        credential_mode=credential_mode,
        credential_schema=db_schema,
        schema_override=bool(db_schema),
        apply_suggested_env=True,
        force_replace_schema_env=True,
        sync_db=False,
    )
    if not result.get("ok"):
        raise HTTPException(status_code=404, detail=result.get("error", "Failed"))
    await _invalidate_mcp_runtime(server_slug)
    return result


@router.delete("/mcp-integrations/{server_slug}")
async def admin_delete_mcp_integration(server_slug: str):
    from ..runtime.mcp_integration_integrity import delete_mcp_user_data

    cleanup = await delete_mcp_user_data(server_slug)
    async with get_async_session_maker()() as session:
        await session.execute(
            delete(McpServerConfig).where(McpServerConfig.server_slug == server_slug)
        )
        await session.commit()
    return {"ok": True, "cleanup": cleanup}


@router.get("/mcp/integrity")
async def admin_mcp_integrity():
    from ..runtime.mcp_integration_integrity import scan_mcp_integrity

    return await scan_mcp_integrity()


@router.post("/mcp/integrity/repair")
async def admin_mcp_integrity_repair(body: Dict[str, Any]):
    from ..runtime.mcp_integration_integrity import repair_mcp_integrity_issue

    issue = body.get("issue")
    if not isinstance(issue, dict):
        raise HTTPException(status_code=400, detail="issue object required")
    result = await repair_mcp_integrity_issue(issue)
    if not result.get("ok"):
        raise HTTPException(
            status_code=400, detail=result.get("error", "repair failed")
        )
    return result


@router.post("/mcp/integrity/repair-all")
async def admin_mcp_integrity_repair_all():
    from ..runtime.mcp_integration_integrity import (
        repair_mcp_integrity_issue,
        scan_mcp_integrity,
    )

    report = await scan_mcp_integrity()
    repaired = []
    failed = []
    env_repair_slugs: set[str] = set()
    for issue in report.get("issues", []):
        repair = issue.get("repair")
        slug = str(issue.get("server_slug") or "")
        if repair not in (
            "purge_credentials",
            "purge_preferences",
            "delete_policy",
            "migrate_credentials",
            "apply_suggested_env",
            "sync_from_registry",
        ):
            continue
        if repair == "apply_suggested_env":
            if not slug or slug in env_repair_slugs:
                continue
            env_repair_slugs.add(slug)
        try:
            result = await repair_mcp_integrity_issue(issue)
            if result.get("ok"):
                repaired.append(
                    {
                        "issue": issue.get("code"),
                        "server_slug": issue.get("server_slug"),
                        **result,
                    }
                )
            else:
                failed.append(
                    {
                        "issue": issue.get("code"),
                        "server_slug": issue.get("server_slug"),
                        "error": result.get("error", "repair failed"),
                    }
                )
        except Exception as exc:
            failed.append(
                {
                    "issue": issue.get("code"),
                    "server_slug": issue.get("server_slug"),
                    "error": str(exc),
                }
            )
    return {"repaired": repaired, "failed": failed, "count": len(repaired)}


@router.get("/market/search")
async def search_market(q: str = ""):
    """Searches across integrated MCP marketplaces (Smithery, Glama, GitHub, etc.)."""
    return hub_aggregator.search_all(q)


@router.get("/market/config")
async def get_market_config(
    qualified_name: Optional[str] = None,
    item_id: Optional[str] = None,
):
    """Recupera lo schema di configurazione normalizzato per un server MCP (Smithery o registry)."""
    target_name = qualified_name or item_id or ""
    if not target_name:
        raise HTTPException(
            status_code=400, detail="qualified_name o item_id obbligatorio"
        )

    from ..marketplaces.smithery_client import (
        get_smithery_server_details,
        extract_normalized_envs_from_schema,
        has_smithery_proprietary_auth,
    )

    details = get_smithery_server_details(target_name)
    if not details:
        raise HTTPException(
            status_code=404, detail=f"Dettagli non trovati per {target_name}"
        )

    if has_smithery_proprietary_auth(details, target_name):
        raise HTTPException(
            status_code=400,
            detail=f"Il server {target_name} richiede autenticazione proprietaria Smithery OAuth e non può essere installato. Smithery è utilizzabile solo come catalogo.",
        )

    normalized_envs = extract_normalized_envs_from_schema(details)
    connections = details.get("connections") or []
    runtime = "node"
    deployment_url = (details.get("deploymentUrl") or "").strip()

    # Ignora proxy proprietari Smithery (*.run.tools / smithery.ai)
    if "run.tools" in deployment_url.lower() or "smithery.ai" in deployment_url.lower():
        deployment_url = ""

    is_remote = False

    if (
        connections
        and isinstance(connections, list)
        and isinstance(connections[0], dict)
    ):
        runtime = connections[0].get("runtime") or "node"
        conn_dep = (connections[0].get("deploymentUrl") or "").strip()
        if (
            conn_dep
            and "run.tools" not in conn_dep.lower()
            and "smithery.ai" not in conn_dep.lower()
        ):
            deployment_url = conn_dep
        if connections[0].get("type") in ("http", "sse") and deployment_url:
            is_remote = True

    q_name = (details.get("qualifiedName") or target_name).strip()
    auth_type = "oauth2"
    credential_mode = "per_user"

    if is_remote and deployment_url:
        install_type = "remote"
        runner = "node"
        command_args = ["node_modules/mcp-remote/dist/proxy.js", deployment_url]
        package_url = deployment_url

        try:
            from ..mcp_credential_discovery import probe_remote_url_sync
            import asyncio

            probe_info = await asyncio.to_thread(
                probe_remote_url_sync, deployment_url, {}
            )
            if probe_info:
                auth_type = probe_info.get("type") or "oauth2"
                credential_mode = probe_info.get("credential_mode") or (
                    "per_user" if auth_type == "oauth2" else "org_shared"
                )
                if not normalized_envs and probe_info.get("credential_schema"):
                    for item in probe_info["credential_schema"]:
                        normalized_envs.append(
                            {
                                "key": item.get("key") or "OAUTH_TOKEN",
                                "description": item.get("label")
                                or f"Token per {q_name}",
                                "required": bool(item.get("required", True)),
                                "is_secret": True,
                                "default": "",
                                "type": "password",
                            }
                        )
        except Exception as exc:
            logger.debug(
                "Probe remote url for market/config failed (%s): %s",
                deployment_url,
                exc,
            )
    else:
        install_type = "zero-install"
        runner = "uvx" if runtime == "python" else "npx"
        clean_pkg = (
            q_name.split("/")[-1]
            if ("/" in q_name and not q_name.startswith("@"))
            else q_name
        )
        if runtime == "python":
            runner = "uvx"
            command_args = [clean_pkg]
            package_url = clean_pkg
        else:
            runner = "npx"
            command_args = ["-y", clean_pkg]
            package_url = clean_pkg

    return {
        "qualified_name": q_name,
        "display_name": details.get("displayName") or target_name,
        "description": details.get("description") or "",
        "icon_url": details.get("iconUrl") or "",
        "runtime": runtime,
        "runner": runner,
        "is_remote": is_remote,
        "install_type": install_type,
        "deployment_url": deployment_url,
        "remote_url": deployment_url if is_remote else "",
        "auth_type": auth_type,
        "credential_mode": credential_mode,
        "package_url": package_url,
        "command_args": command_args,
        "required_envs": normalized_envs,
    }


class GitHubAnalyzeBody(BaseModel):
    url: str = Field(..., description="URL repository GitHub")


@router.post("/market/analyze-github")
async def analyze_github_endpoint(body: GitHubAnalyzeBody):
    """Analizza un repository GitHub MCP senza clonare su disco tramite LLM Structured Output."""
    from ..marketplaces.github_raw_analyzer import analyze_github_mcp_repo

    try:
        res = await analyze_github_mcp_repo(body.url)
        return {
            "status": "success",
            "package_url": res.package_url,
            "runner": res.runner,
            "description": res.description,
            "command_args": res.command_args,
            "required_envs": [
                {
                    "key": e.key,
                    "description": e.description,
                    "is_secret": e.is_secret,
                    "required": e.required,
                    "default": e.default,
                }
                for e in res.required_envs
            ],
            "cli_args": [
                {
                    "name": a.name,
                    "description": a.description,
                    "required": a.required,
                    "default": a.default,
                    "placeholder": a.placeholder,
                }
                for a in res.cli_args
            ],
        }
    except Exception as exc:
        logger.exception("analyze-github failed for %s", body.url)
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class ZeroInstallRequest(BaseModel):
    server_slug: str
    display_name: Optional[str] = None
    description: Optional[str] = None
    runner: str = "npx"  # "npx" | "uvx" | "node"
    package_url: str
    envs: Dict[str, str] = Field(default_factory=dict)
    secret_keys: List[str] = Field(default_factory=list)
    schema_fields: Optional[List[Dict[str, Any]]] = None
    command_args: Optional[List[str]] = None
    icon_url: Optional[str] = None
    # github_source: se True, i command_args vanno rispettati così come sono
    github_source: bool = False
    # credential_mode: "none" | "org_shared" (condivise organizzazione) | "per_user" (personali)
    credential_mode: Optional[str] = "org_shared"
    is_remote: bool = False
    remote_url: Optional[str] = None
    auth_type: Optional[str] = None
    enabled_tools: Optional[List[str]] = None


# Substrings that mark an env var name as a secret (same heuristic used by the
# install wizard since the first version; kept identical so behaviour is stable).
_SECRET_ENV_HINTS = ("key", "token", "secret", "password", "auth", "pwd")


def _is_secret_env_key(key: str, secret_keys: Optional[List[str]] = None) -> bool:
    """True when ``key`` must be stored encrypted instead of in the registry YAML."""
    if secret_keys and key in secret_keys:
        return True
    return any(hint in key.lower() for hint in _SECRET_ENV_HINTS)


def _is_env_placeholder(value: Any) -> bool:
    """True for a value that is exactly one ``${VAR}`` reference.

    Mixed values such as ``Bearer ${TOKEN}`` are templates, not placeholders, and
    are left untouched by the secret handling below.
    """
    s = str(value or "").strip()
    return s.startswith("${") and s.endswith("}") and "${" not in s[2:]


async def _store_org_shared_secrets(
    server_slug: str,
    env: Dict[str, Any],
    secret_keys: Optional[List[str]] = None,
    *,
    only_listed: bool = False,
) -> Dict[str, Any]:
    """Move literal secret values of an org_shared server into the encrypted store.

    Each literal secret is saved for both the ``default`` and ``org_shared`` owners
    (the lookup order of ``get_credential``) and replaced in the returned env by a
    ``${KEY}`` placeholder, so the registry YAML never holds the plaintext and the
    value read at spawn time is always the one saved last from the admin UI.
    Non-secret values and existing placeholders are returned unchanged.

    ``only_listed``: store exactly ``secret_keys`` and nothing else (custom servers,
    whose manifest says which keys are credentials; name heuristics such as
    "TOKEN" in ``CRM_TOKEN_URL`` must not move plain configuration to the store).
    """
    from ..runtime.credential_store import set_credential

    out: Dict[str, Any] = {}
    for key, value in (env or {}).items():
        key_clean = str(key).strip()
        if not key_clean:
            continue
        val_str = "" if value is None else str(value).strip()
        is_secret = (
            key_clean in (secret_keys or [])
            if only_listed
            else _is_secret_env_key(key_clean, secret_keys)
        )
        if val_str and "${" not in val_str and is_secret:
            for owner in ("default", "org_shared"):
                await set_credential(
                    owner, server_slug, key_clean, val_str, tenant_id="default"
                )
            out[key_clean] = f"${{{key_clean}}}"
        else:
            out[key_clean] = value
    return out


async def _clear_custom_org_credentials(
    server_slug: str,
    env: Dict[str, Any],
    credential_keys: List[str],
) -> Dict[str, Any]:
    """Remove from the encrypted store the shared credentials the admin emptied.

    A custom server reads credentials only from the store (src/mcp_custom/runtime.py),
    so clearing a value in the Configure dialog must delete the stored copy too,
    otherwise the server keeps receiving the old secret. A credential key that is
    empty or missing in the submitted env is cleared; its ``${KEY}`` placeholder is
    put back so the key stays visible in the dialog for a new value.
    """
    from ..runtime.credential_store import delete_credential

    out = dict(env)
    for key in credential_keys:
        value = str(out.get(key) or "").strip()
        if value:
            continue
        for owner in ("default", "org_shared"):
            await delete_credential(owner, server_slug, key, tenant_id="default")
        out[key] = f"${{{key}}}"
    return out


def _reject_custom_slug_overwrite(server_slug: str) -> None:
    """409 when an install endpoint would replace a customer-built (custom) server.

        Zero-install, remote and script installs write the registry entry from scratch:
        on a custom slug they would drop the ``aion_custom`` block and re-launch the
        server as an npx/uvx package (the bug seen when the zero-install wizard was
    opened right after a custom upload). Custom servers are updated only by
        uploading a new version (``/admin/mcp-custom``). Servers of plugins are
        refused for the same reason.
    """
    _reject_plugin_server(server_slug)
    if is_custom_config(mcp_manager._registry.get(server_slug)):
        raise HTTPException(
            status_code=409,
            detail={
                "error": "custom_mcp_slug",
                "message": (
                    f"'{server_slug}' is a custom MCP server: upload a new version "
                    "from the MCP Hub instead of reinstalling it."
                ),
            },
        )


async def _invalidate_mcp_runtime(server_slug: str) -> None:
    """Make the next chat turn use the server's current registry env and secrets.

    Drops the cached agents and stops the pooled stdio workers of the server: both
    keep the configuration they were built with, which is why a change saved from
    MCP Hub used to apply only after a backend restart.
    """
    from ..main import clear_agent_cache

    clear_agent_cache()
    try:
        await mcp_manager.restart_workers_for_server(server_slug)
    except Exception:
        # The saved config is already persisted: a failed shutdown must not fail
        # the request, the idle cleanup will reap the worker later.
        logger.exception("Failed to stop pooled workers of MCP '%s'", server_slug)


@router.post("/market/install-zero")
async def install_zero_endpoint(body: ZeroInstallRequest):
    """Installa un MCP server in modalità Zero-Install o Remote-Bridge salvando i secret cifrati in aion.db."""
    import re
    from ..runtime.credential_store import set_credential
    from ..data.engine import get_async_session_maker
    from ..data.models import McpServerConfig
    from ..data.ids import new_uuid7_str
    from sqlalchemy import select

    raw_slug = (body.server_slug or "").strip().lower()
    slug = re.sub(r"[^a-z0-9_-]+", "_", raw_slug).strip("_")
    if not slug:
        slug = "mcp_custom"
    _reject_custom_slug_overwrite(slug)

    runner = body.runner.strip().lower()
    if runner not in ("npx", "uvx", "node", "remote"):
        runner = "npx"

    pkg = body.package_url.strip()
    if not pkg:
        pkg = slug

    is_remote_server = (
        body.is_remote
        or bool(body.remote_url)
        or runner in ("remote", "remote-bridge")
        or pkg.startswith(("http://", "https://"))
    )

    if is_remote_server:
        remote_url = (body.remote_url or pkg).strip()
        auth_type = (body.auth_type or "oauth2").strip().lower()
        if auth_type not in ("none", "oauth2", "api-key", "basic"):
            auth_type = "oauth2"

        cred_mode = (body.credential_mode or "").strip().lower()
        if cred_mode not in ("org_shared", "per_user", "none"):
            cred_mode = (
                "per_user"
                if auth_type == "oauth2"
                else ("org_shared" if auth_type != "none" else "none")
            )

        from ..mcp_integration_sync import (
            sync_mcp_server_config_from_registry,
            suggest_registry_env_for_per_user,
            suggest_registry_env_for_org_shared,
        )

        schema_fields: List[Dict[str, Any]] = []
        if body.schema_fields:
            for sf in body.schema_fields:
                k = str(sf.get("key") or "").strip()
                if not k:
                    continue
                is_sec = sf.get("is_secret", True)
                req_val = sf.get("required")
                schema_fields.append(
                    {
                        "key": k,
                        "label": sf.get("label")
                        or sf.get("description")
                        or k.replace("_", " ").title(),
                        "required": bool(req_val) if req_val is not None else True,
                        "is_secret": is_sec,
                        "type": "password" if is_sec else "text",
                    }
                )
        elif auth_type != "none":
            auth_key = (
                "OAUTH_TOKEN"
                if auth_type == "oauth2"
                else ("API_KEY" if auth_type == "api-key" else "BASIC_AUTH")
            )
            schema_fields.append(
                {
                    "key": auth_key,
                    "label": "Token OAuth"
                    if auth_type == "oauth2"
                    else ("Chiave API" if auth_type == "api-key" else "Basic Auth"),
                    "required": True,
                    "is_secret": True,
                    "type": "password",
                }
            )

        # Build remote bridge config with the selected credential mode
        remote_config = build_remote_bridge_registry_config(
            remote_url,
            slug,
            body.description or f"MCP remoto connesso a {remote_url}",
            auth_type=auth_type,
            credential_mode=cred_mode,
        )

        # Build clean environment map according to credential mode
        if cred_mode == "per_user":
            env_map = suggest_registry_env_for_per_user(slug, schema_fields)
            remote_config["env"] = {**remote_config.get("env", {}), **env_map}
        elif cred_mode == "org_shared":
            env_map = suggest_registry_env_for_org_shared(schema_fields)
            remote_config["env"] = {**remote_config.get("env", {}), **env_map}
            for k, val in (body.envs or {}).items():
                key_clean = str(k).strip()
                val_str = str(val).strip()
                if key_clean and val_str:
                    await set_credential(
                        "default", slug, key_clean, val_str, tenant_id="default"
                    )
                    await set_credential(
                        "org_shared", slug, key_clean, val_str, tenant_id="default"
                    )
                    remote_config["env"][key_clean] = f"${{{key_clean}}}"
        else:  # none
            remote_config["env"] = {}

        # Registra in mcp_registry.local.yaml
        mcp_manager.load_registry()
        config: Dict[str, Any] = {
            "description": (body.description or f"MCP remoto {slug}")[:2000],
            "source_id": f"remote:{slug}",
            "remotes": [{"type": "sse", "url": remote_url}],
            "aion_market_install": "remote",
            **remote_config,
        }
        mcp_manager._registry_local[slug] = config
        mcp_manager._rebuild_merged()
        mcp_manager.save_registry()

        async with get_async_session_maker()() as session:
            existing = (
                await session.execute(
                    select(McpServerConfig).where(McpServerConfig.server_slug == slug)
                )
            ).scalar_one_or_none()

            schema_json = json.dumps(schema_fields)

            if existing:
                existing.display_name = body.display_name or slug
                existing.description = body.description or ""
                existing.is_enabled_for_users = True
                existing.credential_mode = cred_mode
                existing.requires_user_credentials = cred_mode == "per_user"
                existing.credential_schema_json = schema_json
                if body.icon_url:
                    existing.icon_url = body.icon_url
            else:
                cfg_row = McpServerConfig(
                    id=new_uuid7_str(),
                    server_slug=slug,
                    display_name=body.display_name or slug,
                    description=body.description or "",
                    icon_url=body.icon_url,
                    is_enabled_for_users=True,
                    requires_user_credentials=(cred_mode == "per_user"),
                    credential_mode=cred_mode,
                    credential_schema_json=schema_json,
                )
                session.add(cfg_row)
            await session.commit()

        await sync_mcp_server_config_from_registry(slug)

        return {
            "status": "success",
            "server_slug": slug,
            "display_name": body.display_name or slug,
            "runner": "node",
            "package_url": remote_url,
            "credential_mode": cred_mode,
            "is_remote": True,
            "remote_url": remote_url,
        }

    # Standard Zero-Install (npx / uvx)
    # Se è un pacchetto npm con formato owner/pkg senza @, aggiungi la @ per renderlo uno scoped package valido
    if (
        runner == "npx"
        and "/" in pkg
        and not pkg.startswith("@")
        and not pkg.startswith("http")
    ):
        pkg = f"@{pkg}"

    # Costruisci il comando di esecuzione diretto nativo
    if body.command_args:
        # Se i command_args contengono @smithery/cli run (che richiede login/OAuth interattivo), converti in npx diretto se pacchetto npm valido
        if (
            len(body.command_args) >= 4
            and "@smithery/cli" in str(body.command_args[1])
            and body.command_args[2] == "run"
        ):
            target_pkg = body.command_args[3]
            clean_pkg = (
                f"@{target_pkg}"
                if ("/" in target_pkg and not target_pkg.startswith("@"))
                else target_pkg
            )
            args = ["-y", clean_pkg]
        else:
            args = list(body.command_args)
    elif runner == "uvx":
        clean_pkg = (
            pkg.split("/")[-1] if ("/" in pkg and not pkg.startswith("@")) else pkg
        )
        args = [clean_pkg]
    else:
        clean_pkg = f"@{pkg}" if ("/" in pkg and not pkg.startswith("@")) else pkg
        args = ["-y", clean_pkg]

    cred_mode = (body.credential_mode or "").strip().lower()
    from ..mcp_integration_sync import suggest_registry_env_for_per_user

    # Costruisci schema_fields
    schema_fields: List[Dict[str, Any]] = []
    if body.schema_fields:
        for sf in body.schema_fields:
            k = str(sf.get("key") or "").strip()
            if not k:
                continue
            is_sec = sf.get("is_secret", True)
            req_val = sf.get("required")
            schema_fields.append(
                {
                    "key": k,
                    "label": sf.get("label")
                    or sf.get("description")
                    or k.replace("_", " ").title(),
                    "required": bool(req_val) if req_val is not None else True,
                    "is_secret": is_sec,
                    "type": "password" if is_sec else "text",
                }
            )

    # Elabora eventuali valori passati in body.envs (aggiungendoli allo schema se non presenti)
    for k, val in body.envs.items():
        key_clean = str(k).strip()
        if not key_clean:
            continue
        is_secret = key_clean in body.secret_keys or any(
            x in key_clean.lower()
            for x in ("key", "token", "secret", "password", "auth", "pwd")
        )

        if not any(f["key"] == key_clean for f in schema_fields):
            schema_fields.append(
                {
                    "key": key_clean,
                    "label": key_clean.replace("_", " ").title(),
                    "required": True,
                    "is_secret": is_secret,
                    "type": "password" if is_secret else "text",
                }
            )

    # Costruisci il dizionario env per il registry in base alla modalità credenziali
    env_dict: Dict[str, str] = {}
    if cred_mode == "per_user":
        # In modalità per_user utilizziamo rigorosamente lo standard ${AION_USER_<SLUG_PREFIX>__<KEY>}
        env_dict = suggest_registry_env_for_per_user(slug, schema_fields)
    elif cred_mode == "org_shared":
        # Only the variables the admin filled in reach the registry: secrets go to
        # the encrypted store behind a ${KEY} placeholder, the rest stay literal.
        # Fields left empty are omitted so the MCP server applies its own default:
        # writing a ${KEY} placeholder for them left "${KEY}" visible in Configura
        # and resolved it to an empty string at spawn, overriding that default.
        filled = {
            str(k).strip(): str(v).strip()
            for k, v in body.envs.items()
            if str(k).strip() and str(v).strip()
        }
        env_dict = await _store_org_shared_secrets(slug, filled, body.secret_keys)
    else:
        # None
        env_dict = {}

    # Registra in mcp_registry.local.yaml
    mcp_manager.load_registry()
    config: Dict[str, Any] = {
        "command": runner,
        "args": args,
        "env": env_dict,
        "description": (body.description or f"Zero-Install MCP {slug} via {runner}")[
            :2000
        ],
        "aion_market_install": "zero-install",
        "zero_package": pkg,
    }
    if body.enabled_tools is not None:
        config["enabled_tools"] = [
            str(t).strip() for t in body.enabled_tools if str(t).strip()
        ]
    mcp_manager._registry_local[slug] = config
    mcp_manager._rebuild_merged()
    mcp_manager.save_registry()
    # A reinstall over an existing slug must not keep workers spawned with the old env.
    await _invalidate_mcp_runtime(slug)

    # Determina la modalità delle credenziali (org_shared vs per_user)
    cred_mode = (body.credential_mode or "").strip().lower()
    if cred_mode not in ("org_shared", "per_user", "none"):
        cred_mode = (
            "org_shared"
            if body.secret_keys or any(f["is_secret"] for f in schema_fields)
            else "none"
        )

    # Aggiorna record McpServerConfig in DB aion.db
    async with get_async_session_maker()() as session:
        existing = (
            await session.execute(
                select(McpServerConfig).where(McpServerConfig.server_slug == slug)
            )
        ).scalar_one_or_none()

        schema_json = json.dumps(schema_fields)

        if existing:
            existing.display_name = body.display_name or slug
            existing.description = body.description or ""
            existing.is_enabled_for_users = True
            existing.credential_mode = cred_mode
            existing.requires_user_credentials = cred_mode == "per_user"
            existing.credential_schema_json = schema_json
            if body.icon_url:
                existing.icon_url = body.icon_url
        else:
            cfg_row = McpServerConfig(
                id=new_uuid7_str(),
                server_slug=slug,
                display_name=body.display_name or slug,
                description=body.description or "",
                icon_url=body.icon_url,
                is_enabled_for_users=True,
                requires_user_credentials=(cred_mode == "per_user"),
                credential_mode=cred_mode,
                credential_schema_json=schema_json,
            )
            session.add(cfg_row)
        await session.commit()

    return {
        "status": "success",
        "server_slug": slug,
        "display_name": body.display_name or slug,
        "runner": runner,
        "package_url": pkg,
        "credential_mode": cred_mode,
    }


@router.delete("/market/uninstall-zero/{server_slug}")
async def uninstall_zero_endpoint(server_slug: str):
    """Disinstalla un MCP zero-install, rimuove dal registry e cancella i secret da aion.db."""
    from ..data.engine import get_async_session_maker
    from ..data.models import McpServerConfig, UserMcpCredential
    from sqlalchemy import delete

    slug = server_slug.strip()
    mcp_manager.load_registry()
    if slug in mcp_manager._registry_base:
        raise HTTPException(
            status_code=400, detail="Impossibile eliminare i moduli MCP di sistema."
        )

    from ..agent_profile import profile_manager

    profile_manager.load_all()
    referencing_profiles = [
        p.name for p in profile_manager._profiles.values() if slug in p.mcp_servers
    ]
    if referencing_profiles:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "mcp_in_use",
                "message": f"Impossibile eliminare il server MCP. È in uso nei seguenti agenti: {', '.join(referencing_profiles)}",
                "profiles": referencing_profiles,
            },
        )

    if slug in mcp_manager._registry_local:
        mcp_manager._registry_local.pop(slug, None)
        mcp_manager._rebuild_merged()
        mcp_manager.save_registry()

    async with get_async_session_maker()() as session:
        await session.execute(
            delete(UserMcpCredential).where(UserMcpCredential.server_slug == slug)
        )
        await session.execute(
            delete(McpServerConfig).where(McpServerConfig.server_slug == slug)
        )
        await session.commit()

    # Best effort, after the DB cleanup: a custom server overwritten by a
    # zero-install entry still has its files under mcp_servers/custom/<slug>.
    from ..mcp_custom.install import has_custom_artifacts, remove_custom_artifacts

    if has_custom_artifacts(slug):
        try:
            await _invalidate_mcp_runtime(slug)
            await asyncio.to_thread(remove_custom_artifacts, slug)
        except Exception:
            logger.exception("Removing files of custom MCP '%s' failed", slug)

    return {"status": "success", "server_slug": slug}


# --- SECURITY & TRUST ---


@router.post("/security/trust")
async def add_trust(req: TrustRequest):
    """Mark a path as trusted."""
    from ..security.trust_manager import trust_manager

    await trust_manager.add_trust(req.path)
    return {"status": "success"}


@router.delete("/security/trust")
async def remove_trust(path: str):
    """Remove trust from a path."""
    from ..security.trust_manager import trust_manager

    await trust_manager.remove_trust(path)
    return {"status": "success"}


# --- MEMORY MANAGEMENT ---


@router.get("/memory/queries")
async def get_verified_queries(limit: int = 100):
    """List most recent queries from QueryMemory."""
    from ..query_memory import memory

    return await memory.get_recent(limit=limit)


@router.post("/stm/consolidate")
async def stm_consolidate_alias(body: StmConsolidateBody):
    """STM → LTM batch consolidation (alias path per piano)."""
    from ..memory import stm_consolidator
    from ..memory.ltm_audit import append_ltm_audit

    append_ltm_audit(
        "stm_consolidate",
        {
            "session_id": body.session_id,
            "profile_name": body.profile_name,
            "user_id": body.user_id,
        },
    )
    return await stm_consolidator.consolidate(
        body.session_id,
        body.profile_name,
        body.user_id,
        prune_after=body.prune_after,
    )


@router.post("/memory/queries/{id}/verify")
async def verify_query(id: int):
    """Mark a query as verified manually."""
    from ..query_memory import memory

    success = await memory.update_entry(id, is_verified=True)
    return {"status": "success" if success else "failed"}


@router.delete("/memory/queries/{entry_id}")
async def delete_query(entry_id: int):
    """Delete a query from memory."""
    from ..query_memory import memory

    if await memory.delete_entry(entry_id):
        return {"status": "success"}
    raise HTTPException(status_code=404, detail="Entry not found")


@router.get("/memory/facts")
async def get_ltm_facts(
    query: str = "",
    scope_type: str = "user",
    scope_key: str = "default",
    tenant_id: str = "default",
    auth: ChatAuthIdentity = Depends(require_admin_role),
):
    """Retrieve semantic facts from Mnemos LTM.

    La memoria ``user`` e' leggibile solo dal proprietario (admin inclusi).
    """
    from src.api.ownership import effective_user_id
    from src.identity import sanitize_user_id
    from src.memory.mnemos.scope import global_scope, project_scope, user_scope
    from src.memory.mnemos import store

    if scope_type not in ("project", "global") and sanitize_user_id(
        scope_key
    ) != effective_user_id(auth):
        raise HTTPException(status_code=404, detail="Scope not found")

    try:
        if scope_type == "project":
            scope = project_scope(tenant_id, scope_key)
        elif scope_type == "global":
            scope = global_scope(tenant_id)
        else:
            scope = user_scope(tenant_id, scope_key)
        if query.strip():
            notes = await store.fts_search(scope, query, limit=20, mode="current")
        else:
            notes = await store.list_notes(scope, limit=20)
        facts = (
            [n.content for n, _ in notes]
            if query.strip()
            else [n.content for n in notes]
        )
        return {"facts": facts, "status": "online", "type": "mnemos"}
    except Exception as e:
        logger.error("Error calling Mnemos: %s", e)
        return {"facts": [], "status": "error", "message": str(e)}


@router.post("/mcp/scan")
async def scan_mcp(req: ScanRequest):
    """Performs a security check (Antivirus) on an MCP directory or file and saves result."""
    path = req.path
    if os.path.isdir(path):
        raw_violations = await AIONAntivirus.scan_directory(path)
    else:
        _, list_v = await AIONAntivirus.scan_file(path)
        raw_violations = {path: list_v} if list_v else {}

    # Format violations with is_trusted=False for initial scan
    violations = {
        p: {"list": v_list, "is_trusted": False} for p, v_list in raw_violations.items()
    }

    is_safe = (
        all(
            not any(
                violation["severity"] in ["high", "critical"]
                for violation in v.get("list", [])
            )
            for v in violations.values()
        )
        if violations
        else True
    )

    # Persist scan result to DB if requested
    scan_id = f"scan_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    if req.persist:
        async with get_async_session_maker()() as session:
            new_scan = SecurityScan(
                id=scan_id,
                target_path=path,
                is_safe=is_safe,
                results_json=json.dumps(violations),
            )
            session.add(new_scan)
            await session.commit()

    return {"id": scan_id, "is_safe": is_safe, "violations": violations}


@router.post("/mcp/install")
async def install_mcp(req: MCPInstallRequest):
    """Installs a modular MCP with venv isolation."""
    _reject_custom_slug_overwrite(req.name)
    try:
        success = mcp_manager.install_stdio_server(
            req.name, req.script_path, dependencies=req.dependencies
        )
        if success and req.is_sandboxed:
            mcp_manager.update_server_config(req.name, {"security": {"sandbox": True}})

        return {"status": "success"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


class RemoteInstallBody(BaseModel):
    url: str = Field(..., min_length=8, description="URL del server MCP remoto")
    display_name: Optional[str] = None
    auth_type: Optional[str] = Field(
        None,
        description="none | oauth2 | api-key | basic — se assente, rilevato via probe o default oauth2",
    )
    connector_id: Optional[str] = Field(
        None, description="id catalogo connettore (aion_connector_id)"
    )


class RemoteProbeBody(BaseModel):
    url: str = Field(
        ..., min_length=8, description="URL del server MCP remoto da validare"
    )


@router.post("/mcp/probe-remote")
async def probe_remote_mcp(body: RemoteProbeBody):
    """Valida un endpoint MCP remoto (auth, OAuth discovery) senza installare."""
    import asyncio
    from ..mcp_credential_discovery import probe_remote_url_sync

    url = body.url.strip()
    if not (url.startswith("http://") or url.startswith("https://")):
        raise HTTPException(
            status_code=400, detail="L'URL deve iniziare con http:// o https://"
        )
    try:
        probe = await asyncio.to_thread(probe_remote_url_sync, url, {})
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Probe fallito: {exc}") from exc
    return {"ok": True, "url": url, "probe": probe}


@router.post("/market/install-remote")
async def install_from_remote_url(body: RemoteInstallBody):
    """Installa e registra un server MCP remoto da un URL diretto (usando mcp-remote bridge)."""
    import re
    from ..mcp_integration_sync import sync_mcp_server_config_from_registry

    url = body.url.strip()
    if not (url.startswith("http://") or url.startswith("https://")):
        raise HTTPException(
            status_code=400, detail="L'URL deve iniziare con http:// o https://"
        )

    if not body.display_name:
        try:
            parsed = urllib.parse.urlparse(url)
            name_parts = parsed.netloc.split(".")
            if len(name_parts) >= 2:
                default_name = name_parts[-2]
            else:
                default_name = parsed.netloc or "remote_mcp"
            default_name = default_name.split(":")[0]
        except Exception:
            default_name = "remote_mcp"
    else:
        default_name = body.display_name.strip()

    slug = re.sub(r"[^a-z0-9_-]+", "_", default_name.lower()).strip("_") or "remote_mcp"
    _reject_custom_slug_overwrite(slug)
    auth_type = str(body.auth_type or "").strip().lower() or "oauth2"
    if auth_type not in ("none", "oauth2", "api-key", "basic"):
        auth_type = "oauth2"

    remote_config = build_remote_bridge_registry_config(
        url, slug, f"MCP remoto connesso a {url}", auth_type=auth_type
    )
    mcp_manager.load_registry()
    config = {
        "description": f"MCP remoto connesso a {url}",
        "source_id": f"remote:{slug}",
        "remotes": [{"type": "sse", "url": url}],
        **remote_config,
    }
    if body.connector_id:
        config["aion_connector_id"] = body.connector_id.strip()

    mcp_manager._registry_local[slug] = config
    mcp_manager._rebuild_merged()
    mcp_manager.save_registry()
    await sync_mcp_server_config_from_registry(slug)

    return {"status": "success", "name": slug, "server_slug": slug, "url": url}


@router.post("/mcp/install-from-catalog")
async def install_mcp_from_catalog_endpoint(connector_id: str):
    """Installa server MCP dal catalogo curato (senza marketplace)."""
    from ..mcp_catalog_install import install_mcp_from_catalog

    result = await install_mcp_from_catalog(connector_id.strip())
    if not result.get("ok"):
        raise HTTPException(
            status_code=404, detail=result.get("error", "Install failed")
        )
    preview = result.pop("preview", None)
    if isinstance(preview, dict) and preview.get("connector"):
        preview = {**preview, "connector_id": preview.get("aion_connector_id")}
        preview.pop("connector", None)
    return {"status": "success", **result, "integration_preview": preview}


@router.post("/mcp/{name}/probe")
async def probe_mcp_server(
    name: str,
    auth: ChatAuthIdentity = Depends(require_admin_role),
):
    """Esegue list_tools sul server MCP (handshake) per validazione post-install."""
    await manage.ensure_can_manage(auth, manage.RT_MCP, name)
    from ..main import build_mcp_tools

    mcp_manager.load_registry()
    if name not in mcp_manager._registry:
        raise HTTPException(status_code=404, detail="MCP not in registry")
    cfg = mcp_manager.get_server_config(name) or {}
    t = (cfg.get("type") or "stdio").lower()
    if t == "remote-bridge":
        import shutil
        import os

        local_path = os.path.join(
            os.getcwd(), "node_modules", "mcp-remote", "dist", "proxy.js"
        )
        has_local = os.path.exists(local_path)
        if has_local:
            if not shutil.which("node"):
                return {
                    "ok": False,
                    "server_slug": name,
                    "error_type": "executable_missing",
                    "error": "Node.js executable ('node') not found on system PATH.",
                    "hint": "Install Node.js on the host to run remote-bridge MCP servers.",
                    "tools": [],
                    "tool_count": 0,
                }
        else:
            if not shutil.which("npx"):
                return {
                    "ok": False,
                    "server_slug": name,
                    "error_type": "executable_missing",
                    "error": "npx command not found and local mcp-remote not installed.",
                    "hint": "Install Node.js/npm on the host or build node_modules.",
                    "tools": [],
                    "tool_count": 0,
                }

    # Clear previous recorded probe errors for this server and reset probe pool session
    clear_mcp_load_errors("mcp-probe", name)
    await mcp_manager.release_session("mcp-probe")

    try:
        from src.identity import sanitize_user_id
        from src.runtime.credential_store import resolve_mcp_env_for_user

        probe_user_id = sanitize_user_id(auth.identifier or auth.user_row_id or None)
        probe_cfg = dict(cfg)
        template_env = (
            probe_cfg.get("env") if isinstance(probe_cfg.get("env"), dict) else {}
        )
        resolved_env = await resolve_mcp_env_for_user(
            template_env,
            user_id=probe_user_id,
            tenant_id="default",
            server_slug=name,
        )
        probe_env, missing_secrets = merge_probe_env(template_env, resolved_env)
        if missing_secrets:
            return {
                "ok": False,
                "server_slug": name,
                "error_type": "auth_failed",
                "error": "Per-user OAuth or API secret is not available for this admin user.",
                "hint": (
                    "Connect the integration in chat-ui with the same user that is "
                    "running this probe. The probe no longer sends a placeholder token."
                ),
                "tools": [],
                "tool_count": 0,
            }
        if template_env:
            probe_cfg["env"] = probe_env

        tools = await build_mcp_tools(
            name, probe_cfg, session_id="mcp-probe", user_id=probe_user_id
        )

        enabled_tools_list = cfg.get("enabled_tools")
        enabled_set = (
            set(enabled_tools_list)
            if isinstance(enabled_tools_list, (list, set, tuple))
            else None
        )

        # Controlliamo se sono stati scoperti tool validi
        if tools and len(tools) > 0:
            return {
                "ok": True,
                "server_slug": name,
                "tool_count": len(tools),
                "enabled_tools": enabled_tools_list,
                "tools": [
                    {
                        "name": getattr(tool_item, "name", ""),
                        "description": getattr(tool_item, "description", "") or "",
                        "enabled": (
                            enabled_set is None
                            or getattr(tool_item, "name", "") in enabled_set
                        ),
                    }
                    for tool_item in tools
                ],
            }

        # Se sono stati scoperti 0 tool, verifichiamo se build_mcp_tools ha registrato un errore
        recorded_errors = get_last_mcp_load_errors("mcp-probe")
        raw_error = recorded_errors.get(name)

        if raw_error:
            classified = classify_mcp_error(raw_error, cfg)
            return {
                "ok": False,
                "server_slug": name,
                "error_type": classified["error_type"],
                "error": classified["error"],
                "hint": classified["hint"],
                "raw_error": raw_error,
                "tools": [],
                "tool_count": 0,
            }

        if t == "in_process":
            return {
                "ok": True,
                "server_slug": name,
                "tool_count": 0,
                "note": "Native in-process server: tools are registered directly in the API runtime.",
                "tools": [],
            }

        # 0 tools trovati e nessun crash esplicito: connessione riuscita ma schema vuoto
        return {
            "ok": False,
            "server_slug": name,
            "error_type": "empty_tools",
            "error": "The MCP server connected successfully, but registered 0 tools.",
            "hint": "Check if this MCP requires specific configuration arguments or environment flags to expose tools.",
            "tools": [],
            "tool_count": 0,
        }

    except Exception:
        logger.exception("MCP probe failed for %s", name)
        return {
            "ok": False,
            "server_slug": name,
            "error_type": "probe_failed",
            "error": "MCP probe failed. Check server logs for details.",
            "hint": "Verify MCP server configuration and try again.",
            "tools": [],
            "tool_count": 0,
        }


class ToolsConfigBody(BaseModel):
    enabled_tools: Optional[List[str]] = None


@router.post("/mcp/{name}/tools-config")
async def set_mcp_tools_config(
    name: str,
    body: ToolsConfigBody,
    auth: ChatAuthIdentity = Depends(require_admin_role),
):
    """Imposta la lista dei tool abilitati (enabled_tools) per un server MCP."""
    from ..main import clear_agent_cache

    await manage.ensure_can_manage(auth, manage.RT_MCP, name)

    mcp_manager.load_registry()
    if name not in mcp_manager._registry:
        raise HTTPException(
            status_code=404, detail=f"Server MCP '{name}' non trovato nel registry"
        )

    cfg = mcp_manager._registry_local.get(name) or dict(
        mcp_manager._registry.get(name) or {}
    )
    if body.enabled_tools is not None:
        clean_list = [str(t).strip() for t in body.enabled_tools if str(t).strip()]
        cfg["enabled_tools"] = clean_list
    else:
        cfg.pop("enabled_tools", None)

    mcp_manager._registry_local[name] = cfg
    mcp_manager._rebuild_merged()
    mcp_manager.save_registry()
    clear_agent_cache()

    return {
        "status": "success",
        "server_slug": name,
        "enabled_tools": cfg.get("enabled_tools"),
    }


class CandidateProbeBody(BaseModel):
    runner: str = "npx"
    package_url: str
    command_args: Optional[List[str]] = None
    envs: Dict[str, str] = Field(default_factory=dict)
    secret_keys: List[str] = Field(default_factory=list)
    is_remote: bool = False
    remote_url: Optional[str] = None
    auth_type: Optional[str] = None


@router.post("/market/probe-candidate")
async def probe_candidate_endpoint(body: CandidateProbeBody):
    """Esegue un probe temporaneo su una configurazione candidata MCP prima di salvarla."""
    from ..main import build_mcp_tools

    runner = body.runner.strip().lower()
    if runner not in ("npx", "uvx", "node", "remote"):
        runner = "npx"

    pkg = body.package_url.strip()
    is_remote_server = (
        body.is_remote
        or bool(body.remote_url)
        or runner in ("remote", "remote-bridge")
        or pkg.startswith(("http://", "https://"))
    )

    if is_remote_server:
        remote_url = (body.remote_url or pkg).strip()
        temp_cfg: Dict[str, Any] = {
            "command": "node",
            "args": ["node_modules/mcp-remote/dist/proxy.js", remote_url],
            "type": "remote-bridge",
            "remote_url": remote_url,
            "env": dict(body.envs),
        }
    else:
        if (
            runner == "npx"
            and "/" in pkg
            and not pkg.startswith("@")
            and not pkg.startswith("http")
        ):
            pkg = f"@{pkg}"
        extra_args = list(body.command_args) if body.command_args else []
        if runner == "uvx":
            clean_pkg = (
                pkg.split("/")[-1] if ("/" in pkg and not pkg.startswith("@")) else pkg
            )
            if extra_args and extra_args[0] == clean_pkg:
                args = extra_args
            else:
                args = [clean_pkg] + extra_args
        else:
            clean_pkg = f"@{pkg}" if ("/" in pkg and not pkg.startswith("@")) else pkg
            if extra_args and (
                extra_args[0] == clean_pkg
                or (len(extra_args) > 1 and extra_args[1] == clean_pkg)
            ):
                args = extra_args
            else:
                args = ["-y", clean_pkg] + extra_args
        temp_cfg = {
            "command": runner,
            "args": args,
            "env": dict(body.envs),
        }

    mcp_manager._registry["__candidate_probe__"] = temp_cfg
    try:
        tools = await build_mcp_tools(
            "__candidate_probe__",
            temp_cfg,
            session_id="mcp-probe-candidate",
            user_id="admin-probe",
        )
        if tools and len(tools) > 0:
            return {
                "ok": True,
                "tool_count": len(tools),
                "tools": [
                    {
                        "name": getattr(tool_item, "name", ""),
                        "description": getattr(tool_item, "description", "") or "",
                    }
                    for tool_item in tools
                ],
            }
        recorded_errors = get_last_mcp_load_errors("mcp-probe-candidate")
        raw_error = recorded_errors.get("__candidate_probe__")
        return {
            "ok": False,
            "error": raw_error or "Nessun tool rilevato durante il test.",
            "tool_count": 0,
            "tools": [],
        }
    except Exception:
        logger.exception("Candidate probe failed")
        return {
            "ok": False,
            "error": "Candidate probe failed. Check server logs for details.",
            "tool_count": 0,
            "tools": [],
        }
    finally:
        mcp_manager._registry.pop("__candidate_probe__", None)
        await mcp_manager.release_session("mcp-probe-candidate")


@router.get("/mcp/{name}/secret/{key}")
async def get_mcp_shared_secret(
    name: str, key: str, auth: ChatAuthIdentity = Depends(require_admin_role)
):
    """Return the stored value of a shared (org_shared) secret of an MCP server.

    Used by MCP Hub → Configura when the admin clicks "Edit" on a secret: the
    registry only holds a ``${KEY}`` placeholder, the value lives encrypted in
    ``user_mcp_credentials``. Admin-only like every ``/admin/*`` route, and limited
    to variables the server's registry env actually references, so it cannot be
    used to read arbitrary credentials of other servers or users.
    """
    from ..runtime.credential_store import get_credential

    await manage.ensure_can_manage(auth, manage.RT_MCP, name)
    cfg = mcp_manager._registry.get(name)
    if cfg is None:
        raise HTTPException(status_code=404, detail="MCP not found")
    env = cfg.get("env") or {}
    placeholder = f"${{{key}}}"
    if not any(str(v).strip() == placeholder for v in env.values()):
        raise HTTPException(status_code=404, detail="Secret not referenced by this MCP")
    # "default" first, then "org_shared": the same lookup the MCP spawn uses.
    value = await get_credential("default", name, key, tenant_id="default")
    if value is None:
        # Not in the store: the placeholder is filled from the backend .env.
        value = os.environ.get(key)
    if value is None:
        raise HTTPException(status_code=404, detail="Secret not set")
    logger.info("Admin read shared secret %s of MCP '%s'", key, name)
    return {"key": key, "value": value}


@router.put("/mcp/{name}")
async def update_mcp_config(
    name: str,
    config: MCPUpdate,
    auth: ChatAuthIdentity = Depends(require_admin_role),
):
    """Updates configuration for an existing MCP server (Phase 6: only a
    server the caller may manage)."""
    await manage.ensure_can_manage(auth, manage.RT_MCP, name)
    if name not in mcp_manager._registry:
        raise HTTPException(status_code=404, detail="MCP not found")
    _reject_plugin_server(name)

    update_data = config.model_dump(exclude_unset=True)
    # Modalità che admin-ui salva subito dopo: non va scritta nel registry.
    target_mode = (update_data.pop("credential_mode", None) or "").strip().lower()

    # Customer-built servers: the process command comes from the activated package
    # and the credential mode from aion-mcp.yaml; only env values and description
    # are editable here. Every declared credential (secret or not) goes to the
    # encrypted store, the only place the custom spawn policy reads them from.
    custom_cfg = mcp_manager._registry.get(name)
    custom_credential_keys: Optional[List[str]] = None
    if is_custom_config(custom_cfg):
        from ..mcp_custom.integration import (
            custom_credential_mode,
            custom_credential_schema,
        )

        for locked in (
            "command",
            "args",
            "type",
            "url",
            "remote_url",
            "aion_connector_id",
        ):
            update_data.pop(locked, None)
        target_mode = custom_credential_mode(custom_cfg) or "none"
        custom_credential_keys = [
            str(f["key"])
            for f in custom_credential_schema(custom_cfg) or []
            if f.get("key")
        ]
        # Same name rules as aion-mcp.yaml: an admin cannot set reserved variables
        # (PATH, LD_*, PYTHON*, AION_*...) that would change how the jail starts.
        from ..mcp_custom.manifest import env_key_error

        bad = [
            f"{key}: {err}"
            for key in (update_data.get("env") or {})
            if (err := env_key_error(str(key)))
        ]
        if bad:
            raise HTTPException(
                status_code=422,
                detail={"error": "custom_mcp_env_reserved", "message": "; ".join(bad)},
            )

    # Cleanup per credential_mode="none": rimuovi env e --header args per remote-bridge
    if update_data:
        async with get_async_session_maker()() as session:
            row = (
                (
                    await session.execute(
                        select(McpServerConfig).where(
                            McpServerConfig.server_slug == name
                        )
                    )
                )
                .scalars()
                .first()
            )

        # Passando da "none" a credenziali condivise vale la modalità nuova,
        # altrimenti il Bearer nell'header sparisce prima che la policy cambi.
        effective_mode = target_mode or (row.credential_mode if row else "")
        if row and effective_mode == "none":
            cfg = mcp_manager.get_server_config(name) or {}
            is_remote = (
                cfg.get("type") == "remote-bridge"
                or cfg.get("aion_market_install") == "remote"
            )

            if is_remote:
                # 1) Rimuovi env (non serve quando credential_mode è "none")
                if "env" in update_data:
                    del update_data["env"]

                # 2) Rimuovi --header 'Authorization: Bearer...' dagli args
                args = update_data.get("args")
                if args:
                    cleaned: List[str] = []
                    skip_next = False
                    for arg in args:
                        if skip_next:
                            skip_next = False
                            continue
                        if arg == "--header":
                            skip_next = True
                            continue
                        cleaned.append(arg)
                    if cleaned != args:
                        update_data["args"] = cleaned

        # Shared credentials edited from Configura: a secret typed in the dialog
        # goes to the encrypted store (where install-zero put it) behind a ${KEY}
        # placeholder. Writing it as a literal into the registry left the stale
        # encrypted copy in the DB and the plaintext in mcp_registry.local.yaml.
        if effective_mode == "org_shared" and isinstance(update_data.get("env"), dict):
            update_data["env"] = await _store_org_shared_secrets(
                name,
                update_data["env"],
                custom_credential_keys,
                only_listed=custom_credential_keys is not None,
            )
        if (
            custom_credential_keys
            and effective_mode == "org_shared"
            and isinstance(update_data.get("env"), dict)
        ):
            update_data["env"] = await _clear_custom_org_credentials(
                name, update_data["env"], custom_credential_keys
            )

    try:
        updated = mcp_manager.update_server_config(name, update_data)
    except KeyError:
        raise HTTPException(status_code=404, detail="MCP not found")
    from ..mcp_integration_sync import sync_mcp_server_config_from_registry

    await sync_mcp_server_config_from_registry(name)
    await _invalidate_mcp_runtime(name)
    return {"status": "success", "config": updated}


def _model_name_resolver(providers) -> Any:
    """Map a conversation's ``metadata_json`` to the LLM provider display name."""
    names = {p.slug: p.display_name for p in providers}
    default = next((p for p in providers if p.is_default), None)
    default_name = default.display_name if default else "Default Model"

    def resolve(meta_str: Optional[str]) -> str:
        try:
            slug = json.loads(meta_str or "{}").get("llm_provider_name")
        except Exception:
            slug = None
        return names.get(slug, default_name) if slug else default_name

    return resolve


@router.get("/stats")
async def get_stats():
    """Aggregates system-wide statistics for the dashboard."""
    profiles = profile_manager.list_profiles()

    from ..runtime.profile_schema import is_system_skill

    skill_registry.reload()
    # Same set the Skills page shows: runtime-managed skills are not counted.
    skills_count = len(
        [
            name
            for name in skill_registry.get_all_names()
            if not is_system_skill(name)
            and (skill_registry.get_meta(name) or {}).get("status") == "verified"
        ]
    )

    mcp_count = len(mcp_manager._registry)

    # Calculate scheduled jobs
    jobs_total = 0
    jobs_enabled = 0
    model_usage = {}
    projects_total = 0

    from ..data.models import (
        Conversation,
        LlmProvider,
        ScheduledJob,
        Project,
    )
    from sqlalchemy import select

    try:
        async with get_async_session_maker()() as session:
            # 1) Get all providers to resolve slugs to display names
            providers_query = select(LlmProvider)
            providers = (await session.execute(providers_query)).scalars().all()
            model_of = _model_name_resolver(providers)

            # 2) Get all conversations metadata
            conv_query = select(Conversation.metadata_json)
            convs = (await session.execute(conv_query)).scalars().all()

            for meta_str in convs:
                name = model_of(meta_str)
                model_usage[name] = model_usage.get(name, 0) + 1

            # 3) Get scheduled jobs
            jobs_rows = (await session.execute(select(ScheduledJob))).scalars().all()
            jobs_total = len(jobs_rows)
            jobs_enabled = sum(1 for j in jobs_rows if j.enabled)

            # 4) Count the projects (shared workspaces)
            projects_rows = (await session.execute(select(Project.id))).scalars().all()
            projects_total = len(projects_rows)
    except Exception as e:
        logger.exception("Failed to query database stats: %s", e)

    return {
        "active_profiles": len(profiles),
        "total_skills": skills_count,
        "installed_mcp": mcp_count,
        "security_score": "100%",  # Placeholder for future dynamic score
        "recent_scans": 5,  # Placeholder
        "model_usage": model_usage,
        "total_projects": projects_total,
        "cron_jobs": {
            "total": jobs_total,
            "enabled": jobs_enabled,
        },
    }


@router.delete("/mcp/{name}")
async def delete_mcp(
    name: str,
    auth: ChatAuthIdentity = Depends(require_admin_role),
):
    """Rimuove il server dal registry locale e, se installato dal marketplace, elimina clone/binario.

    Per i server MCP custom (``aion_custom``) elimina anche codice e versioni
    archiviate sotto ``mcp_servers/custom/`` e registra l'azione in audit.
    """
    if name in mcp_manager._registry_base:
        raise HTTPException(
            status_code=400, detail="Impossibile eliminare i moduli MCP di sistema."
        )
    _reject_plugin_server(name)
    # Preinstalled catalog connectors (Gmail, ...) are always present: the
    # startup bootstrap would reinstall them anyway (src/mcp_preinstalled.py).
    from ..mcp_preinstalled import preinstalled_connector_for_server

    if preinstalled_connector_for_server(name):
        raise HTTPException(status_code=409, detail="preinstalled_connector")

    from ..agent_profile import profile_manager

    # Ricarica e verifica utilizzo nei profili
    profile_manager.load_all()
    referencing_profiles = []
    for p in profile_manager._profiles.values():
        if name in p.mcp_servers:
            referencing_profiles.append(p.name)

    if referencing_profiles:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "mcp_in_use",
                "message": f"Impossibile eliminare il server MCP. È in uso nei seguenti agenti: {', '.join(referencing_profiles)}",
                "profiles": referencing_profiles,
            },
        )

    with admin_plugins_errors():
        compose.ensure_not_linked(slugs=[name])

    cfg = copy.deepcopy(mcp_manager._registry.get(name) or {})
    in_registry = mcp_manager.delete_server(name)
    plugin_own.forget_server(skill_registry.own_dir, name)
    if in_registry:
        _remove_market_mcp_artifacts(name, cfg)

    # 1. Database first (policy, credentials, preferences): these rows are what the
    #    integrity check reports. It runs right after the registry removal so a
    #    failure in the later best-effort steps can no longer leave them orphaned.
    #    It also runs when the server is already gone from the registry, so a
    #    second DELETE cleans what an interrupted one left behind.
    from ..runtime.mcp_integration_integrity import delete_mcp_user_data

    cleanup: Dict[str, Any] = dict(await delete_mcp_user_data(name))
    async with get_async_session_maker()() as session:
        res = await session.execute(
            delete(McpServerConfig).where(McpServerConfig.server_slug == name)
        )
        await session.commit()
    cleanup["policy_deleted"] = int(res.rowcount or 0)

    # 2. Files of custom servers go with the slug even when the registry entry lost
    #    its aion_custom marker (e.g. overwritten by an install): otherwise code,
    #    versions and pending uploads would pile up in mcp_servers/custom.
    from ..mcp_custom.install import has_custom_artifacts

    custom_files = is_custom_config(cfg) or has_custom_artifacts(name)
    if not in_registry and not custom_files and not any(cleanup.values()):
        raise HTTPException(status_code=404, detail="MCP not found")

    # 3. Best effort: stop running workers/containers, then delete the files. A
    #    failure here is logged and reported, never turned into a failed deletion.
    try:
        await _invalidate_mcp_runtime(name)
    except Exception:
        logger.exception("Stopping workers of deleted MCP '%s' failed", name)
    if custom_files:
        from ..mcp_custom.install import record_removal, remove_custom_artifacts

        try:
            cleanup["files"] = await asyncio.to_thread(remove_custom_artifacts, name)
        except Exception:
            # The reason (server paths) stays in the log, not in the response.
            logger.exception("Removing files of custom MCP '%s' failed", name)
            cleanup["files"] = {
                "removed": [],
                "failed": [name],
                "error": "could not delete the files: see the server log",
            }
        await record_removal(
            auth.identifier or auth.user_row_id or "admin",
            name,
            (cfg.get("aion_custom") or {}).get("version"),
        )
    return {"status": "success", "cleanup": cleanup}


# --- V2 ADDITIONS ---


@router.get("/system/health")
async def get_system_health():
    """Detailed health info for V2 components."""
    from ..storage.factory import get_storage_backend

    r_status = redis_status()

    # DB Status
    db_url = os.getenv("AION_DB_URL", "sqlite+aiosqlite:///data/aion.db")
    db_size = -1
    if "sqlite" in db_url:
        db_path = db_url.split("///")[-1]
        if os.path.exists(db_path):
            db_size = os.path.getsize(db_path)

    storage = get_storage_backend()
    storage_type = "s3" if hasattr(storage, "bucket") else "local"

    return {
        "redis": r_status,
        "database": {
            "url": db_url.split("@")[-1] if "@" in db_url else db_url,
            "size_bytes": db_size,
            "unified": os.getenv("AION_UNIFIED_DB", "1") == "1",
        },
        "storage": {
            "backend": storage_type,
            "local_root": os.getenv("AION_STORAGE_LOCAL_ROOT", "data"),
        },
    }


@router.get("/diagnostics/json-recovery")
async def json_recovery_stats():
    """Statistiche recovery JSON tool call arguments (patch Haystack streaming)."""
    from ..runtime.json_recovery import get_recovery_stats

    return get_recovery_stats()


class UserCreate(BaseModel):
    # Nessuna password scelta dall'admin: link d'invito via email, oppure (senza
    # SMTP) password temporanea da cambiare al primo login. Email obbligatoria
    # solo con SMTP configurato.
    identifier: str
    email: Optional[str] = None
    display_name: Optional[str] = None
    tenant_id: str = "default"
    roles: List[str] = []
    # Limiti delle API key personali (create dall'utente in chat-ui). Il
    # permesso di crearle è la chat_feature ``api_keys`` (gruppi o regole
    # personali), non più un flag sull'utente.
    max_api_keys: int = Field(5, ge=1, le=100)
    api_key_max_ttl_days: int = Field(90, ge=1, le=3650)
    # Local (username + password) account for third parties who cannot use the
    # company SSO. Needed to create a user while an SSO mode is active; the
    # account is exempt from the SSO migration and can never be an admin.
    local_account: bool = False
    # Groups of the new user. ``None`` (omitted) = the tenant's default group,
    # if the admin set one; ``[]`` = no group at all. Ignored for super-admins.
    group_ids: Optional[List[str]] = Field(None, max_length=500)
    # Personal rules of the new user (same shape as ``PUT
    # /admin/users/{id}/rules``); they win over the groups. Needs the
    # ``groups`` permission. Ignored for super-admins.
    rules: Optional[Dict[str, Optional[Dict[str, List[str]]]]] = None


class UserUpdate(BaseModel):
    # La password non si imposta da qui: POST /admin/users/{id}/password-link.
    display_name: Optional[str] = None
    email: Optional[str] = None
    roles: Optional[List[str]] = None
    must_change_password: Optional[bool] = None
    max_api_keys: Optional[int] = Field(None, ge=1, le=100)
    api_key_max_ttl_days: Optional[int] = Field(None, ge=1, le=3650)


def _valid_email_or_422(value: Optional[str]) -> str:
    from ..auth.password_setup import normalize_email

    email = normalize_email(value)
    if not email:
        raise HTTPException(status_code=422, detail={"code": "invalid_email"})
    return email


def _confirmed_on(idents, provider: Optional[str], since) -> bool:
    """True se una delle identita' SSO e' confermata sul provider attivo."""
    from ..auth.sso.login_mode import is_identity_confirmed

    return bool(
        provider
        and any(
            i.provider == provider and is_identity_confirmed(i, since) for i in idents
        )
    )


@router.get("/users")
async def list_users(include_service: bool = False):
    """List users in the unified database.

    Service accounts are hidden by default (they have their own page and
    endpoints under ``/admin/service-accounts``); pickers that must also
    offer them (e.g. SQL project members) pass ``?include_service=1``.
    """
    from ..data.models import User, UserSsoIdentity
    from ..data.user_password import get_roles
    from ..auth.sso.login_mode import get_login_settings

    tenant = (os.getenv("AION_DEFAULT_TENANT_ID") or "default").strip()
    settings = await get_login_settings(tenant)
    login_mode = settings.get("login_mode") or "password"
    provider = settings.get("sso_provider")
    since = settings.get("migration_started_at")

    from ..auth.password_setup import active_links_by_user

    links = await active_links_by_user(tenant)
    async with get_async_session_maker()() as session:
        q = select(User).order_by(User.created_at.desc())
        if not include_service:
            q = q.where(User.account_type != ACCOUNT_TYPE_SERVICE)
        rows = (await session.execute(q)).scalars().all()
        active_keys = await api_keys_db.count_active_by_user(session)
        identities: Dict[str, list] = {}
        for ident in (await session.execute(select(UserSsoIdentity))).scalars().all():
            identities.setdefault(ident.user_id, []).append(ident)
        # Group memberships for the "Groups" column (one query, membership order).
        from ..data.models import UserGroup, UserGroupMember

        user_groups: Dict[str, List[Dict[str, str]]] = {}
        for uid, gid, gname in (
            await session.execute(
                select(UserGroupMember.user_id, UserGroup.id, UserGroup.name)
                .join(UserGroup, UserGroup.id == UserGroupMember.group_id)
                .where(UserGroup.tenant_id == tenant)
                .order_by(UserGroupMember.id)
            )
        ).all():
            user_groups.setdefault(uid, []).append({"id": gid, "name": gname})
        # Number of personal rules per user (badge of the Accounts tab).
        from ..access import store as access_store

        personal_counts = await access_store.personal_rule_counts(tenant)

        def auth_info(r) -> Dict[str, Any]:
            idents = identities.get(r.id, [])
            has_password = r.password_hash is not None
            exempt = bool(getattr(r, "sso_migration_exempt", False))
            confirmed = _confirmed_on(idents, provider, since)
            # Metodo di accesso corrente: in modalita' SSO conta solo il provider
            # attivo se confermato; altrimenti (migrazione non fatta) la password.
            # Le identita' di provider precedenti non sono piu' valide.
            if login_mode != "password" and provider and confirmed:
                login_method = provider
            elif has_password:
                login_method = "password"
            else:
                login_method = None
            link = links.get(r.id)
            temp_expires = r.temp_password_expires_at
            if temp_expires is not None and temp_expires.tzinfo is None:
                temp_expires = temp_expires.replace(tzinfo=timezone.utc)
            return {
                "has_password": has_password,
                "login_method": login_method,
                # Password temporanea (senza SMTP) non ancora cambiata dall'utente.
                "temp_password_pending": temp_expires is not None,
                "temp_password_expires_at": (
                    temp_expires.isoformat() if temp_expires else None
                ),
                # Link email per impostare la password ancora valido (mai il link stesso).
                "setup_link_pending": link is not None,
                "setup_link_purpose": link["purpose"] if link else None,
                "setup_link_expires_at": link["expires_at"] if link else None,
                "setup_link_send_error": link["send_error"] if link else None,
                "sso_providers": sorted({i.provider for i in idents}),
                "sso_migration_exempt": exempt,
                "local_account": bool(getattr(r, "local_account", False)),
                # Da migrare: SSO attivo, ha ancora la password (o un link per
                # impostarla), non esonerato e non ha confermato l'identita'
                # sul provider attivo.
                "migration_pending": bool(
                    login_mode != "password"
                    and provider
                    and (has_password or link is not None)
                    and not exempt
                    and not confirmed
                ),
            }

        return {
            "login_mode": login_mode,
            "users": [
                {
                    "id": r.id,
                    "tenant_id": r.tenant_id,
                    "identifier": r.identifier,
                    "display_name": r.display_name,
                    "email": r.email,
                    "roles": get_roles(r),
                    "groups": user_groups.get(r.id, []),
                    "personal_rule_count": personal_counts.get(r.id, 0),
                    "must_change_password": bool(
                        getattr(r, "must_change_password", False)
                    ),
                    "totp_enabled": r.totp_enabled_at is not None,
                    "max_api_keys": r.max_api_keys,
                    "api_key_max_ttl_days": r.api_key_max_ttl_days,
                    "api_keys_active": active_keys.get(r.id, 0),
                    "created_at": r.created_at,
                    "last_active_at": r.last_active_at,
                    "account_type": r.account_type or "human",
                    **auth_info(r),
                }
                for r in rows
            ],
        }


@router.post("/users")
async def create_user(
    body: UserCreate,
    request: Request,
    auth: ChatAuthIdentity = Depends(require_admin_role),
):
    """Crea un utente senza password e gli invia via email il link d'invito.

    L'admin non sceglie e non vede mai la password (ne' il link). Senza SMTP
    l'utente riceve una password temporanea, restituita solo in questa
    risposta, che deve cambiare al primo login.
    """
    from ..auth.password_setup import deliver_password_setup
    from ..auth.sso.login_mode import get_login_settings
    from ..data.audit import record_admin_action
    from ..notifications.smtp_settings import smtp_configured
    from .public_urls import chat_base_url

    # Only super-admins create super-admins (Phase 5 anti-escalation).
    from ..access import escalation

    escalation.ensure_can_set_roles(auth, body.roles or [])
    # The "svc-" prefix is reserved for service accounts, so an identifier
    # always tells which kind of account it is (and LTM gating can rely on it).
    if is_reserved_identifier(body.identifier):
        raise HTTPException(status_code=422, detail={"code": "identifier_reserved"})
    # A local account is a password-only account for people who cannot use the
    # company IdP: it must never carry the admin role (a permanent bypass of the
    # IdP and its MFA).
    if body.local_account and "admin" in (body.roles or []):
        raise HTTPException(
            status_code=422, detail={"code": "local_account_admin_forbidden"}
        )
    # Con SSO attivo gli account nascono solo al primo login SSO
    # (vedi signup policy): niente nuovi utenti con password, salvo che l'admin
    # chieda esplicitamente un account locale (terzi senza SSO).
    settings = await get_login_settings(body.tenant_id or "default")
    if settings.get("login_mode", "password") != "password" and not body.local_account:
        raise HTTPException(
            status_code=409,
            detail={"code": "sso_active_user_creation_disabled"},
        )
    # Groups and personal rules of the new user. Groups are optional: omitted
    # -> the tenant's default group (if any), [] -> none. Super-admins get
    # neither (rules do not apply to them). Everything is checked before
    # creating the row so a bad request leaves nothing behind.
    from ..access import store as access_store
    from .admin_groups import RuleIn, _validate_rules, apply_user_rules

    is_superadmin = "admin" in (body.roles or [])
    group_ids: Optional[List[str]] = (
        None if body.group_ids is None else list(dict.fromkeys(body.group_ids))
    )
    raw_rules = {
        rt: (RuleIn(**r) if r is not None else None)
        for rt, r in (body.rules or {}).items()
    }
    if is_superadmin:
        group_ids, raw_rules = [], {}
    if group_ids:
        known = {g.id for g in await access_store.list_groups(body.tenant_id)}
        unknown = [g for g in group_ids if g not in known]
        if unknown:
            raise HTTPException(
                status_code=422,
                detail={"code": "group_not_found", "group_ids": unknown},
            )
        # Choosing groups needs the "groups" permission (Phase 6).
        await escalation.ensure_can_assign_groups(auth, group_ids)
    if raw_rules:
        await _validate_rules(raw_rules)
        # Personal rules need the "groups" permission too (target checks run
        # again on the new row in ``apply_user_rules``).
        await escalation.ensure_can_set_user_rules(auth, "")
    if await smtp_configured(body.tenant_id) or (body.email or "").strip():
        email: Optional[str] = _valid_email_or_422(body.email)
    else:
        email = None
    try:
        uid = await create_invited_user(
            tenant_id=body.tenant_id,
            identifier=body.identifier,
            email=email,
            display_name=body.display_name,
            roles=body.roles or [],
        )
    except UserAlreadyExistsError:
        raise HTTPException(status_code=400, detail="User already exists")
    except ValueError:
        raise HTTPException(status_code=422, detail={"code": "identifier_required"})
    from ..data.models import User

    async with get_async_session_maker()() as session:
        u = await session.get(User, uid)
        if u is not None:
            u.max_api_keys = body.max_api_keys
            u.api_key_max_ttl_days = body.api_key_max_ttl_days
            if body.local_account:
                # Local accounts are always exempt from the SSO migration, so
                # pending counts, lists and mode switches skip them (see
                # ``User.local_account``).
                u.local_account = True
                u.sso_migration_exempt = True
            await session.commit()
    if group_ids is None and not is_superadmin:
        joined = await access_store.add_to_default_group(uid, body.tenant_id)
        group_ids = [joined] if joined else []
    elif group_ids:
        await access_store.set_user_groups(
            uid, group_ids, tenant_id=body.tenant_id, actor=auth.identifier
        )
    if raw_rules:
        # Audited separately as ``user.rules.update``.
        await apply_user_rules(auth, uid, raw_rules)

    delivered = await deliver_password_setup(
        body.tenant_id,
        [uid],
        "invite",
        actor_user_id=auth.user_row_id,
        base_url=chat_base_url(request),
    )
    out, audit = _delivery_outcome(delivered, key="invite")
    await record_admin_action(
        tenant_id=body.tenant_id,
        actor=auth.identifier,
        operation="user.create",
        resource_type="user",
        resource_id=uid,
        payload={
            "identifier": body.identifier,
            "roles": body.roles,
            "local_account": body.local_account,
            "group_ids": group_ids,
            **audit,
        },
    )
    return {"status": "success", "id": uid, **out}


def _link_outcome(links: Dict[str, List[Dict[str, Any]]]) -> Dict[str, Any]:
    """Esito di un singolo invio (create user / password-link)."""
    if links["sent"]:
        return {"sent": True, "expires_at": links["sent"][0]["expires_at"]}
    if links["missing_email"]:
        return {"sent": False, "error": "user_email_missing"}
    reason = links["failed"][0].get("reason") if links["failed"] else "smtp_send_failed"
    return {"sent": False, "error": reason}


def _delivery_outcome(
    delivered: Dict[str, Any], *, key: Optional[str]
) -> tuple[Dict[str, Any], Dict[str, Any]]:
    """Esito di ``deliver_password_setup`` per un solo utente.

    Ritorna ``(risposta, payload_audit)``: la password temporanea compare solo
    nella risposta, mai nell'audit. Con ``key`` l'esito email e' annidato
    (``{"invite": {...}}``), altrimenti e' al primo livello.
    """
    if delivered["delivery"] == "email":
        outcome = _link_outcome(delivered["setup_links"])
        body = {key: outcome} if key else outcome
        return {"delivery": "email", **body}, {"delivery": "email", **body}
    temp = (delivered["temp_passwords"] or [{}])[0]
    expires_at = temp.get("expires_at")
    return (
        {
            "delivery": "temp_password",
            "temp_password": {
                "password": temp.get("password"),
                "expires_at": expires_at,
            },
        },
        {"delivery": "temp_password", "expires_at": expires_at},
    )


@router.post("/users/{user_id}/password-link")
async def send_password_link(
    user_id: str,
    request: Request,
    auth: ChatAuthIdentity = Depends(require_admin_role),
):
    """Invia all'utente un link per (re)impostare la password.

    Phase 5: not on the caller's own account nor on a super-admin unless the
    caller is a super-admin (``src.access.escalation``).

    ``reset`` se ha gia' una password, altrimenti ``invite`` (o ``migration``
    con SSO attivo). La password attuale resta valida finche' l'utente non
    ne sceglie una nuova. Senza SMTP la password viene sostituita subito da
    una temporanea, restituita solo in questa risposta.
    """
    from ..access import escalation

    await escalation.ensure_can_manage_user(auth, user_id)
    from ..auth.password_setup import deliver_password_setup, user_link_block_reason
    from ..auth.sso.login_mode import get_login_settings, reopen_migration
    from ..data.audit import record_admin_action
    from ..data.models import User
    from ..notifications.smtp_settings import smtp_configured
    from .public_urls import chat_base_url

    async with get_async_session_maker()() as session:
        u = await session.get(User, user_id)
    if not u:
        raise HTTPException(status_code=404, detail="User not found")
    tenant_id = u.tenant_id or "default"
    blocked = await user_link_block_reason(
        u, needs_email=await smtp_configured(tenant_id)
    )
    if blocked:
        raise HTTPException(status_code=409, detail={"code": blocked})

    sso_mode = (await get_login_settings(tenant_id)).get("login_mode") != "password"
    # A local account never links SSO: it gets plain invite/reset links and must
    # not reopen the migration (that would block new SSO sign-ups).
    is_local = bool(getattr(u, "local_account", False))
    if u.password_hash:
        purpose = "reset"
    else:
        purpose = "migration" if sso_mode and not is_local else "invite"
    delivered = await deliver_password_setup(
        tenant_id,
        [user_id],
        purpose,
        actor_user_id=auth.user_row_id,
        base_url=chat_base_url(request),
    )
    out, audit = _delivery_outcome(delivered, key=None)
    # Con SSO attivo l'utente dovra' collegarsi: serve il form password.
    if (
        sso_mode
        and not is_local
        and (out.get("sent") or delivered["delivery"] == "temp_password")
    ):
        await reopen_migration(tenant_id)
    await record_admin_action(
        tenant_id=tenant_id,
        actor=auth.identifier,
        operation=f"user.password_link.{purpose}",
        resource_type="user",
        resource_id=user_id,
        payload=audit,
    )
    return {"status": "success", "purpose": purpose, **out}


@router.put("/users/{user_id}")
async def update_user(
    user_id: str,
    body: UserUpdate,
    auth: ChatAuthIdentity = Depends(require_admin_role),
):
    """Update an existing user.

    Phase 5: a non-super-admin cannot edit their own account or a super-admin
    and cannot give the ``admin`` role (``src.access.escalation``).
    """
    from ..access import escalation
    from ..data.models import User
    from ..data.user_password import get_roles, set_roles

    await escalation.ensure_can_manage_user(auth, user_id)
    escalation.ensure_can_set_roles(auth, body.roles)

    async with get_async_session_maker()() as session:
        u = await session.get(User, user_id)
        if not u:
            raise HTTPException(status_code=404, detail="User not found")
        # Service accounts must never get roles, email or API-key toggles from
        # the people form: they are edited only via /admin/service-accounts.
        if is_service(u):
            raise HTTPException(
                status_code=409,
                detail={"code": "service_account_use_dedicated_endpoint"},
            )

        # Local accounts (third parties without SSO) can never become admins.
        if (
            body.roles is not None
            and bool(getattr(u, "local_account", False))
            and "admin" in body.roles
        ):
            raise HTTPException(
                status_code=422, detail={"code": "local_account_admin_forbidden"}
            )

        if (
            body.roles is not None
            and "admin" in get_roles(u)
            and "admin" not in body.roles
        ):
            if auth.user_row_id == user_id:
                raise HTTPException(
                    status_code=400, detail="You cannot remove your own admin role"
                )
            others = (
                (await session.execute(select(User).where(User.id != user_id)))
                .scalars()
                .all()
            )
            if not any("admin" in get_roles(o) for o in others):
                raise HTTPException(
                    status_code=409, detail="Cannot remove the last administrator"
                )

        if body.display_name is not None:
            u.display_name = body.display_name
        if body.email is not None:
            u.email = _valid_email_or_422(body.email) if body.email.strip() else None
        was_superadmin = "admin" in get_roles(u)
        if body.roles is not None:
            set_roles(u, body.roles)
        is_superadmin = "admin" in get_roles(u)
        if body.must_change_password is not None:
            u.must_change_password = bool(body.must_change_password)
        # Quota e durata massima ridotte valgono solo per le nuove chiavi. Il
        # permesso di usare le chiavi è la chat_feature ``api_keys``: tolto
        # quello, le chiavi esistenti vengono rifiutate (src/api/auth/api_key.py).
        if body.max_api_keys is not None:
            u.max_api_keys = body.max_api_keys
        if body.api_key_max_ttl_days is not None:
            u.api_key_max_ttl_days = body.api_key_max_ttl_days

        tenant_id = u.tenant_id or "default"
        await session.commit()

    # Roles are read from the DB per request (src.access): drop the cached
    # principal so a promotion/demotion applies at the next call, not after
    # the cache TTL.
    from ..access.principal import invalidate_principal
    from ..data.audit import record_admin_action

    invalidate_principal(user_id)
    # Super-admins have no groups and no personal rules: a promotion drops
    # both. A demotion gives nothing back: the user starts with no groups and
    # no permissions, like any other user, until an admin assigns them.
    from ..access import store as access_store

    if is_superadmin and not was_superadmin:
        await access_store.clear_user_access(user_id)
    if body.roles is not None:
        await record_admin_action(
            tenant_id=tenant_id,
            actor=auth.identifier,
            operation="user.roles.update",
            resource_type="user",
            resource_id=user_id,
            payload={"roles": list(body.roles)},
        )
    return {"status": "success"}


@router.delete("/users/{user_id}")
async def delete_user(
    user_id: str,
    auth: ChatAuthIdentity = Depends(require_admin_role),
):
    """Delete a user (Phase 5: not oneself, not a super-admin, unless the
    caller is a super-admin)."""
    from ..access import escalation

    await escalation.ensure_can_manage_user(auth, user_id)
    from ..auth.sso.login_mode import (
        _check_migration_completion,
        _invalidate_cache,
        get_login_settings,
    )
    from ..data.models import (
        PasswordSetupToken,
        User,
        UserProfileAccess,
        UserSsoIdentity,
    )

    try:
        # Prima della cancellazione: i token dei suoi assistenti Telegram vanno revocati.
        from ..channels.telegram import on_user_deleted

        await on_user_deleted(user_id)
    except Exception as e:
        logger.warning("telegram: pulizia dell'utente %s fallita: %s", user_id, e)

    async with get_async_session_maker()() as session:
        u = await session.get(User, user_id)
        tenant_id = (u.tenant_id if u else None) or "default"
        await session.execute(
            delete(PasswordSetupToken).where(PasswordSetupToken.user_id == user_id)
        )
        # Le FK CASCADE non esistono sui DB SQLite patchati: pulizia esplicita.
        await api_keys_db.delete_all_for_user(session, [user_id])
        # Un'identita' orfana farebbe fallire il primo login SSO successivo
        # della stessa persona (vincolo unico su provider+subject).
        await session.execute(
            delete(UserSsoIdentity).where(UserSsoIdentity.user_id == user_id)
        )
        await session.execute(delete(User).where(User.id == user_id))
        await session.execute(
            delete(UserProfileAccess).where(UserProfileAccess.user_id == user_id)
        )
        await session.commit()

    # Group memberships and direct access rules (also invalidates the cache).
    from ..access.store import delete_user_access

    await delete_user_access(user_id)

    # Private profiles of the user (Phase 3): the FK cascade is not reliable
    # on SQLite, and the in-memory overlay must forget them too.
    from ..access.private_profiles import delete_all_for_user

    await delete_all_for_user(user_id)

    # Se era l'ultimo utente da migrare, la migrazione SSO si chiude adesso:
    # altrimenti resta "attiva" e blocca i nuovi account con sso_not_linked.
    _invalidate_cache(tenant_id)
    provider = (await get_login_settings(tenant_id)).get("sso_provider")
    if provider:
        await _check_migration_completion(tenant_id, provider)
    return {"status": "success"}


@router.get("/feedback")
async def get_feedback_summary(days: int = Query(7, ge=1, le=365)):
    """Aggregated rating counts per profile and model over the last ``days``.

    Privacy: admins must not read other users' chats, so this endpoint never
    returns message content, feedback comments, prompts or user/conversation ids.
    """
    from datetime import timedelta
    from ..data.models import LlmProvider

    since = datetime.now(timezone.utc) - timedelta(days=days)
    totals = {"positive": 0, "negative": 0}
    by_profile: Dict[str, Dict[str, int]] = {}
    by_model: Dict[str, Dict[str, int]] = {}

    async with get_async_session_maker()() as session:
        providers = (await session.execute(select(LlmProvider))).scalars().all()
        model_of = _model_name_resolver(providers)
        rows = (
            await session.execute(
                select(
                    Message.rating,
                    Message.profile_name,
                    Conversation.profile_slug,
                    Conversation.metadata_json,
                    func.count(),
                )
                .join(Conversation, Message.conversation_id == Conversation.id)
                .where(Message.rating.in_((1, -1)), Message.created_at >= since)
                .group_by(
                    Message.rating,
                    Message.profile_name,
                    Conversation.profile_slug,
                    Conversation.metadata_json,
                )
            )
        ).all()

    # Messages store the profile slug; show the profile's display name instead.
    profile_names: Dict[str, str] = {}

    def _profile(raw: str) -> tuple[str, str]:
        p = profile_manager.get_profile(raw)
        slug = p.slug if p else raw
        profile_names.setdefault(slug, (p.name if p and p.name else raw))
        return slug, profile_names[slug]

    for rating, profile_name, profile_slug, meta_str, count in rows:
        key = "positive" if rating == 1 else "negative"
        totals[key] += count
        slug, _ = _profile(profile_name or profile_slug or "default")
        model = model_of(meta_str)
        for bucket, name in ((by_profile, slug), (by_model, model)):
            entry = bucket.setdefault(name, {"positive": 0, "negative": 0})
            entry[key] += count

    def _by_total(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        return sorted(items, key=lambda r: -(r["positive"] + r["negative"]))

    return {
        "window_days": days,
        "totals": totals,
        "by_profile": _by_total(
            [
                {"profile": profile_names[slug], "slug": slug, **c}
                for slug, c in by_profile.items()
            ]
        ),
        "by_model": _by_total([{"model": name, **c} for name, c in by_model.items()]),
    }


@router.get("/profiling/bottlenecks")
async def get_profiling_bottlenecks():
    """Restituisce le analisi e i colli di bottiglia basati sui JSONL del profiler."""
    from ..profiling.bottleneck import detector

    return detector.detect()
