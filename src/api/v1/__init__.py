from fastapi import APIRouter

from . import (
    agent_documents,
    chat,
    connections,
    conversations,
    elicitation,
    extensions_settings,
    files,
    mcp_integrations,
    openai_compat,
    projects,
    project_workspace_memory,
    query_memory,
    runtime_settings,
    speech,
    steps,
    user_memory,
    llm_providers,
    me_access,
    me_automations,
    me_profiles,
    me_api_keys,
    whatsapp,
    voice,
    me_telegram,
    telegram_webhook,
    tools_web,
    extensions,
    device_talk,
    devices,
    me_device_ports,
    me_device_triggers,
    me_devices,
)
from src.api.cron_user import router as cron_user_router
from src.api.conversation_events import router as conversation_events_router

api_v1_router = APIRouter(prefix="/v1")
api_v1_router.include_router(conversations.router, tags=["v1-conversations"])
api_v1_router.include_router(conversation_events_router)
api_v1_router.include_router(chat.router, tags=["v1-chat"])
api_v1_router.include_router(openai_compat.router)
api_v1_router.include_router(query_memory.router, tags=["v1-query-memory"])
# Project workspaces (PLAN_projects.md, phase 2).
api_v1_router.include_router(projects.router)
# Shared memory of a project (/v1/projects/{slug}/memory*, phase 4).
api_v1_router.include_router(project_workspace_memory.router)
api_v1_router.include_router(user_memory.router, tags=["v1-user-memory"])
api_v1_router.include_router(files.router, tags=["v1-files"])
api_v1_router.include_router(tools_web.router)
api_v1_router.include_router(steps.router, tags=["v1-steps"])
api_v1_router.include_router(mcp_integrations.router, tags=["v1-mcp-integrations"])
# Approval cards for remote MCP servers that use form elicitation (Gmail, ...).
api_v1_router.include_router(elicitation.router)
# Data bridge (#201): scope-gated programmatic access to MCP connections.
api_v1_router.include_router(connections.router)
api_v1_router.include_router(runtime_settings.router)
api_v1_router.include_router(llm_providers.router)
api_v1_router.include_router(extensions_settings.router)
api_v1_router.include_router(cron_user_router, tags=["v1-cron-jobs"])
api_v1_router.include_router(me_api_keys.router)
api_v1_router.include_router(me_access.router)
api_v1_router.include_router(me_profiles.router, prefix=me_profiles.PREFIX)
# Same endpoints under the user-facing name (/v1/me/agents), additive alias.
api_v1_router.include_router(me_profiles.router, prefix=me_profiles.AGENTS_PREFIX)
# /v1/agents/{slug}/documents*: read-only knowledge documents of an agent.
api_v1_router.include_router(agent_documents.router)
api_v1_router.include_router(whatsapp.router)
api_v1_router.include_router(voice.router)
api_v1_router.include_router(speech.router)
api_v1_router.include_router(me_telegram.router)
# Public Telegram webhook (webhook delivery mode): authenticated by the bot secret.
api_v1_router.include_router(telegram_webhook.router)
# Extension pairing (public, rate limited) and navigation feed.
api_v1_router.include_router(extensions.router)
# Device gateway: node endpoints (node tickets only) and the owner's devices.
api_v1_router.include_router(devices.router)
api_v1_router.include_router(device_talk.router)
# Before me_devices: /me/devices/agents is not a node id.
api_v1_router.include_router(me_device_ports.router)
api_v1_router.include_router(me_devices.router)
api_v1_router.include_router(me_device_triggers.router)
api_v1_router.include_router(me_automations.router)
