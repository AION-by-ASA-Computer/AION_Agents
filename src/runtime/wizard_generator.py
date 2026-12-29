"""AI Wizard Generator per la creazione guidata di Profili ed il binding di Skill/MCP."""

import asyncio
import json
import logging
import os
import re
from typing import Any, Collection, Dict, List, Mapping, Optional

import frontmatter
from haystack.dataclasses import ChatMessage
from haystack.utils import Secret

from src.agent_profile import profile_manager
from src.haystack_chat import chat_message_text
from src.runtime.llm_adapter import resolve_llm_credentials
from src.runtime.llm_lite_llm_adapter import LiteLLMChatGeneratorWrapper
from src.runtime.wizard_plugins import (
    PARTS,
    describe,
    held_plugins,
    parts_for_new,
    parts_for_refined,
    wizard_plugins,
)
from src.skill_registry import skill_registry

logger = logging.getLogger("aion.runtime.wizard_generator")


def _normalize_skill_result(
    raw: Dict[str, Any], current_skill: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """Parsing e normalizzazione del risultato LLM per le Skill con python-frontmatter."""
    raw_name = (
        str(
            raw.get("name")
            or (current_skill and current_skill.get("name"))
            or "custom_skill"
        )
        .strip()
        .lower()
    )
    name = re.sub(r"[^a-z0-9_]", "_", raw_name)
    name = re.sub(r"_+", "_", name).strip("_")
    if not name:
        name = "custom_skill"

    raw_content = str(
        raw.get("content") or (current_skill and current_skill.get("content")) or ""
    )

    post_meta: Dict[str, Any] = {}
    post_body: str = raw_content
    try:
        if raw_content.strip():
            post = frontmatter.loads(raw_content)
            post_meta = dict(post.metadata) if post.metadata else {}
            post_body = post.content or ""
    except Exception as exc:
        logger.warning("Frontmatter parsing failed: %s", exc)

    desc = str(
        raw.get("description")
        or post_meta.get("description")
        or (current_skill and current_skill.get("description"))
        or ""
    ).strip()

    raw_tags = (
        raw.get("tags")
        or post_meta.get("tags")
        or (current_skill and current_skill.get("tags"))
        or []
    )
    if isinstance(raw_tags, str):
        tags = [t.strip().lower() for t in raw_tags.split(",") if t.strip()]
    elif isinstance(raw_tags, list):
        tags = [str(t).strip().lower() for t in raw_tags if isinstance(t, (str, int))]
    else:
        tags = []

    if not tags:
        tags = ["custom"]

    status = str(
        raw.get("status")
        or post_meta.get("status")
        or (current_skill and current_skill.get("status"))
        or "draft"
    ).strip()

    if not post_body.strip():
        post_body = (
            f"# {name.replace('_', ' ').title()}\n\nDescribe the skill protocol here..."
        )

    return {
        "name": name,
        "description": desc,
        "tags": tags,
        "status": status,
        "content": post_body.strip(),
    }


def _strip_json_fence(text: str) -> str:
    text = text.strip()
    text = re.sub(r"<think>[\s\S]*?</think>", "", text).strip()
    m = re.match(r"^```(?:json)?\s*([\s\S]*?)\s*```$", text)
    if m:
        return m.group(1).strip()
    return text


def _extract_json_object(text: str) -> Optional[Dict[str, Any]]:
    if not text or not str(text).strip():
        return None
    raw = _strip_json_fence(str(text).strip())
    if not raw:
        return None

    try:
        out = json.loads(raw)
        if isinstance(out, dict):
            return out
    except json.JSONDecodeError:
        pass

    start = raw.find("{")
    if start >= 0:
        candidate = raw[start:]
        depth = 0
        for i, ch in enumerate(candidate):
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        out = json.loads(candidate[: i + 1])
                        if isinstance(out, dict):
                            return out
                    except json.JSONDecodeError:
                        break

        for suffix in ['"}', '"\n}', '"]}', '"\n  }\n}', '"}', "}"]:
            try:
                out = json.loads(candidate + suffix)
                if isinstance(out, dict):
                    return out
            except json.JSONDecodeError:
                continue

        name_m = re.search(r'"name"\s*:\s*"([^"]+)"', candidate)
        slug_m = re.search(r'"slug"\s*:\s*"([^"]+)"', candidate)
        desc_m = re.search(r'"description"\s*:\s*"([^"]+)"', candidate)
        instr_m = re.search(
            r'"instructions"\s*:\s*"([\s\S]+?)"(?:\s*,\s*"|\s*})', candidate
        )

        if name_m or slug_m or desc_m:
            return {
                "name": name_m.group(1) if name_m else "Custom Agent",
                "slug": slug_m.group(1) if slug_m else "custom_agent",
                "description": desc_m.group(1)
                if desc_m
                else "Generated agent profile.",
                "instructions": instr_m.group(1)
                if instr_m
                else "# Role: Custom Agent\n\nProvide helpful assistance in English.",
            }

    return None


def _call_llm_for_json(
    system_prompt: str,
    user_prompt: str,
    history: Optional[List[Dict[str, str]]] = None,
    timeout: float = 90.0,
) -> Dict[str, Any]:
    base, model, token = resolve_llm_credentials()
    max_tokens = int(os.getenv("AION_WIZARD_MAX_TOKENS", "8192"))

    gen_kwargs = {
        "temperature": 0.2,
        "max_tokens": max_tokens,
        "extra_body": {"chat_template_kwargs": {"enable_thinking": False}},
    }

    api_key_secret = Secret.from_token(token) if token else None
    generator = LiteLLMChatGeneratorWrapper(
        model=model,
        api_base_url=base,
        api_key=api_key_secret,
        timeout=timeout,
        generation_kwargs=gen_kwargs,
    )

    messages = [ChatMessage.from_system(system_prompt)]
    if history:
        for item in history:
            role = item.get("role", "user")
            text = item.get("content", "")
            if role == "assistant":
                messages.append(ChatMessage.from_assistant(text))
            elif role == "user":
                messages.append(ChatMessage.from_user(text))

    messages.append(ChatMessage.from_user(user_prompt))

    res = generator.run(messages=messages)
    if not res or "replies" not in res or not res["replies"]:
        raise ValueError("Risposta vuota dal provider LLM")

    raw_reply = res["replies"][0]
    if raw_reply is None:
        raise ValueError("Risposta nulla ricevuta dal provider LLM")

    if isinstance(raw_reply, ChatMessage):
        content = chat_message_text(raw_reply)
    else:
        content = str(getattr(raw_reply, "text", raw_reply) or "")

    if not content or not str(content).strip():
        raise ValueError("Contenuto vuoto nella risposta LLM")

    parsed = _extract_json_object(str(content))
    if not parsed:
        safe_snippet = str(content)[:200] if content else "None"
        raise ValueError(
            f"Impossibile interpretare il JSON dalla risposta LLM: {safe_snippet}"
        )
    return parsed


async def suggest_profile_enhancements(
    prompt: str, history: Optional[List[Dict[str, str]]] = None
) -> Dict[str, Any]:
    """Genera suggerimenti interattivi e domande di affinamento per il profilo utente."""
    profile_manager.load_all_if_stale()
    wizard_profile = profile_manager.get_profile("aion_wizard_creator")
    base_instructions = (
        wizard_profile.instructions
        if wizard_profile
        else "You are the AI Profile Creator for AION Agent."
    )

    system_prompt = (
        f"{base_instructions}\n\n"
        "TASK: Analyze the user's agent request and provide helpful suggestions or enhancement questions.\n"
        "Output MUST be a single JSON object with:\n"
        "{\n"
        '  "summary": "Short analysis of what the agent will do...",\n'
        '  "suggestions": [\n'
        '    {"id": "memory", "label": "🧠 Memory & Context Recall", "description": "Enable long-term memory for past user conversations."},\n'
        '    {"id": "email", "label": "📧 Email Reading (IMAP)", "description": "Allow reading and responding to customer emails."},\n'
        '    {"id": "web_research", "label": "🌐 Web Research", "description": "Allow deep web browsing and online search."},\n'
        '    {"id": "database", "label": "🗄️ SQL Database Access", "description": "Allow schema inspection and SQL queries."}\n'
        "  ]\n"
        "}"
    )

    loop = asyncio.get_running_loop()
    raw = await loop.run_in_executor(
        None, _call_llm_for_json, system_prompt, prompt, history
    )
    return raw


async def generate_profile_wizard(
    prompt: str,
    history: Optional[List[Dict[str, str]]] = None,
    *,
    allowed: Optional[Mapping[str, Collection[str]]] = None,
) -> Dict[str, Any]:
    """Genera un profilo agente strictly in ENGLISH basandosi su aion_wizard_creator ed i cataloghi reali.

    The model chooses whole plugins; the result holds all their parts (see
    ``wizard_plugins``). ``allowed`` (ids per list of the agent, ``None`` = no
    limit, the admin wizard) are the parts a user may add: the model sees, and
    the draft contains, nothing else. The wizard itself (instructions of
    ``aion_wizard_creator``) is not subject to the user's profile rules: it is a
    tool, not a profile the user chats with.
    """
    profile_manager.load_all_if_stale()
    wizard_profile = profile_manager.get_profile("aion_wizard_creator")
    base_instructions = (
        wizard_profile.instructions
        if wizard_profile
        else "You are the AI Profile Creator for AION Agent."
    )

    # Reads the live skills and servers from their registries.
    plugins = wizard_plugins(allowed)
    catalog = json.dumps(describe(plugins), indent=2, ensure_ascii=False)

    system_prompt = (
        f"{base_instructions}\n\n"
        "--- SYSTEM CATALOG CONTEXT ---\n"
        "AVAILABLE PLUGINS CATALOG (each plugin groups skills and tools that work together):\n"
        f"{catalog}\n\n"
        "STRICT MANDATORY RULES:\n"
        "1. ALL OUTPUT TEXT ('name', 'description', 'instructions') MUST BE WRITTEN IN ENGLISH.\n"
        "2. NAMING SCHEMA & FORBIDDEN CHARACTERS:\n"
        "   - Use ONLY letters (a-z, A-Z), numbers (0-9), spaces, and underscores in 'name'.\n"
        "   - STRICTLY FORBIDDEN CHARACTERS: Never use special symbols like '&', '/', '\\', '(', ')', '-', '+', ':', ',', '#', '@', '!', '?'.\n"
        "   - Always spell out conjunctions (e.g., use 'and' instead of '&'). Example: 'Document Analyst and Researcher' instead of 'Document Analyst & Researcher'.\n"
        "   - The 'slug' MUST strictly be lowercase snake_case containing ONLY [a-z0-9_] (e.g., 'document_analyst_and_researcher').\n"
        "3. Give the agent WHOLE PLUGINS only: list the 'id' of every plugin the task needs, ONLY from the catalog. Never list single skills, MCP servers or tools, whatever the guidelines above say.\n"
        "4. The basic skills and tools every agent needs are added automatically.\n"
        "5. Choose only plugins relevant to the request. Long-term memory is one of them ('mnemos'): add it when the agent helps the same people over time, leave it out for one-off tasks or when the user does not want it.\n"
        "6. INSTRUCTION CONCISENESS & FLEXIBILITY:\n"
        "   - Keep 'instructions' clear, well-structured, and concise by default (avoid generic fluff, filler text, or redundant preamble).\n"
        "   - However, if the user explicitly requests a complex profile with extensive rules, detailed domain constraints, or multi-step protocols, satisfy all requirements fully without omitting requested details.\n"
        "7. Respond EXCLUSIVELY with a JSON object with the keys:\n"
        "{\n"
        '  "name": "Readable Agent Name in English",\n'
        '  "slug": "agent_name_snake_case",\n'
        '  "description": "Short role description in English",\n'
        '  "instructions": "# Role: ...\\n\\nSystem instructions in English...",\n'
        '  "plugins": ["plugin_id", ...]\n'
        "}"
    )

    loop = asyncio.get_running_loop()
    raw = await loop.run_in_executor(
        None, _call_llm_for_json, system_prompt, prompt, history
    )

    raw_slug = str(raw.get("slug") or raw.get("name") or "custom_agent").strip().lower()
    slug = re.sub(r"[^a-z0-9_]", "_", raw_slug)

    return {
        "name": str(raw.get("name") or "Custom Agent"),
        "slug": slug,
        "description": str(raw.get("description") or ""),
        "instructions": str(
            raw.get("instructions")
            or "# Role: Custom Agent\n\nProvide helpful assistance in English."
        ),
        **parts_for_new(raw, plugins),
    }


async def refine_profile_wizard(
    prompt: str,
    current_profile: Dict[str, Any],
    *,
    allowed: Optional[Mapping[str, Collection[str]]] = None,
) -> Dict[str, Any]:
    """Rifinisce ed aggiorna in-place un profilo agente esistente leggendo lo stato corrente del form.

    Plugins change only when the request needs it, and an added one is always
    whole; what the agent holds is otherwise kept. ``allowed`` as in
    ``generate_profile_wizard``.
    """
    profile_manager.load_all_if_stale()
    wizard_profile = profile_manager.get_profile("aion_wizard_creator")
    base_instructions = (
        wizard_profile.instructions
        if wizard_profile
        else "You are the AI Profile Creator for AION Agent."
    )

    # Reads the live skills and servers from their registries.
    plugins = wizard_plugins(allowed)
    catalog = json.dumps(describe(plugins), indent=2, ensure_ascii=False)

    # The model reads and changes plugins, never the single parts.
    shown = {k: v for k, v in current_profile.items() if k not in PARTS}
    shown["plugins"] = held_plugins(current_profile, plugins)

    system_prompt = (
        f"{base_instructions}\n\n"
        "--- CURRENT PROFILE BEING EDITED ---\n"
        f"{json.dumps(shown, indent=2, ensure_ascii=False)}\n\n"
        "--- SYSTEM CATALOG CONTEXT ---\n"
        "AVAILABLE PLUGINS CATALOG (each plugin groups skills and tools that work together):\n"
        f"{catalog}\n\n"
        "TASK:\n"
        "Refine and update the current profile based on the IT Manager's request:\n"
        f'USER REQUEST: "{prompt}"\n\n'
        "STRICT MANDATORY RULES:\n"
        "1. ALL OUTPUT TEXT ('name', 'description', 'instructions') MUST BE WRITTEN IN ENGLISH.\n"
        "2. NAMING SCHEMA & FORBIDDEN CHARACTERS:\n"
        "   - Use ONLY letters (a-z, A-Z), numbers (0-9), spaces, and underscores in 'name'.\n"
        "   - STRICTLY FORBIDDEN CHARACTERS: Never use special symbols like '&', '/', '\\', '(', ')', '-', '+', ':', ',', '#', '@', '!', '?'.\n"
        "   - Always spell out conjunctions (e.g., use 'and' instead of '&'). Example: 'Document Analyst and Researcher' instead of 'Document Analyst & Researcher'.\n"
        "   - The 'slug' MUST strictly be lowercase snake_case containing ONLY [a-z0-9_] (e.g., 'document_analyst_and_researcher').\n"
        "3. The agent gets WHOLE PLUGINS only. In 'add_plugins' list the 'id' of the catalog plugins the request needs and the agent does not have; add a 'partial' one, which completes it, only if the request needs its missing parts. Never list single skills, MCP servers or tools, whatever the guidelines above say.\n"
        "4. In 'remove_plugins' list only plugins the user specifically asks to remove.\n"
        "5. Leave both lists empty when the request does not concern what the agent can use.\n"
        "6. INSTRUCTION CONCISENESS & FLEXIBILITY:\n"
        "   - Keep 'instructions' clear, well-structured, and concise by default (avoid generic fluff, filler text, or redundant preamble).\n"
        "   - However, if the user explicitly requests a complex profile with extensive rules, detailed domain constraints, or multi-step protocols, satisfy all requirements fully without omitting requested details.\n"
        "7. Respond EXCLUSIVELY with a JSON object:\n"
        "{\n"
        '  "name": "Updated Agent Name in English",\n'
        '  "slug": "existing_or_new_snake_case_slug",\n'
        '  "description": "Updated short role description in English",\n'
        '  "instructions": "# Role: ...\\n\\nUpdated system instructions in English...",\n'
        '  "add_plugins": ["plugin_id", ...],\n'
        '  "remove_plugins": ["plugin_id", ...]\n'
        "}"
    )

    loop = asyncio.get_running_loop()
    raw = await loop.run_in_executor(None, _call_llm_for_json, system_prompt, prompt)

    raw_slug = (
        str(
            raw.get("slug")
            or current_profile.get("slug")
            or current_profile.get("name")
            or "custom_agent"
        )
        .strip()
        .lower()
    )
    slug = re.sub(r"[^a-z0-9_]", "_", raw_slug)

    return {
        "name": str(raw.get("name") or current_profile.get("name") or "Custom Agent"),
        "slug": slug,
        "description": str(
            raw.get("description") or current_profile.get("description") or ""
        ),
        "instructions": str(
            raw.get("instructions") or current_profile.get("instructions") or ""
        ),
        **parts_for_refined(raw, current_profile, plugins),
    }


async def generate_skill_wizard(
    prompt: str, history: Optional[List[Dict[str, str]]] = None
) -> Dict[str, Any]:
    """Genera una Skill Markdown con frontmatter YAML strictly in ENGLISH."""
    profile_manager.load_all_if_stale()
    wizard_profile = profile_manager.get_profile("aion_wizard_creator")
    base_instructions = (
        wizard_profile.instructions
        if wizard_profile
        else "You are the AI Skill Creator for AION Agent."
    )

    skill_registry.reload_if_stale()
    available_skills = skill_registry.list_summaries()
    skills_context = [s["name"] for s in available_skills]

    system_prompt = (
        f"{base_instructions}\n\n"
        f"EXISTING SKILLS IN SYSTEM: {json.dumps(skills_context)}\n\n"
        "STRICT MANDATORY RULES:\n"
        "1. ALL OUTPUT CONTENT MUST BE WRITTEN IN ENGLISH.\n"
        "2. NAMING SCHEMA & FORBIDDEN CHARACTERS:\n"
        "   - The 'name' MUST strictly be lowercase snake_case containing ONLY [a-z0-9_] (e.g., 'invoice_reconciliation').\n"
        "   - NEVER use special symbols like '&', '/', '\\', '(', ')', '-', '+', ':', ',', '#', '@', '!', '?'.\n"
        "3. Write the procedural Markdown protocol guidelines inside the 'content' field.\n"
        "4. Respond EXCLUSIVELY with a JSON object containing the keys:\n"
        "{\n"
        '  "name": "skill_name_snake_case",\n'
        '  "description": "Short description of the skill purpose in English",\n'
        '  "tags": ["tag1", "tag2"],\n'
        '  "status": "draft",\n'
        '  "content": "# Skill Title in English\\n\\n## Objective\\n...\\n\\n## Step-by-Step Instructions..."\n'
        "}"
    )

    loop = asyncio.get_running_loop()
    raw = await loop.run_in_executor(
        None, _call_llm_for_json, system_prompt, prompt, history
    )
    return _normalize_skill_result(raw)


async def refine_skill_wizard(
    prompt: str, current_skill: Dict[str, Any]
) -> Dict[str, Any]:
    """Rifinisce ed aggiorna in-place una Skill esistente leggendo lo stato corrente del form."""
    profile_manager.load_all_if_stale()
    wizard_profile = profile_manager.get_profile("aion_wizard_creator")
    base_instructions = (
        wizard_profile.instructions
        if wizard_profile
        else "You are the AI Skill Creator for AION Agent."
    )

    system_prompt = (
        f"{base_instructions}\n\n"
        "--- CURRENT SKILL BEING EDITED ---\n"
        f"{json.dumps(current_skill, indent=2, ensure_ascii=False)}\n\n"
        "TASK:\n"
        "Refine and update the current Skill protocol based on the IT Manager's request:\n"
        f'USER REQUEST: "{prompt}"\n\n'
        "STRICT MANDATORY RULES:\n"
        "1. ALL OUTPUT CONTENT MUST BE WRITTEN IN ENGLISH.\n"
        "2. NAMING SCHEMA & FORBIDDEN CHARACTERS:\n"
        "   - The 'name' MUST strictly be lowercase snake_case containing ONLY [a-z0-9_] (e.g., 'invoice_reconciliation').\n"
        "   - NEVER use special symbols like '&', '/', '\\', '(', ')', '-', '+', ':', ',', '#', '@', '!', '?'.\n"
        "3. Write the procedural Markdown protocol guidelines inside the 'content' field.\n"
        "4. Respond EXCLUSIVELY with a JSON object containing the keys:\n"
        "{\n"
        '  "name": "skill_name_snake_case",\n'
        '  "description": "Short updated description of the skill in English",\n'
        '  "tags": ["tag1", "tag2"],\n'
        '  "status": "draft",\n'
        '  "content": "# Skill Title in English\\n\\n## Objective\\n...\\n\\n## Updated Instructions..."\n'
        "}"
    )

    loop = asyncio.get_running_loop()
    raw = await loop.run_in_executor(None, _call_llm_for_json, system_prompt, prompt)
    return _normalize_skill_result(raw, current_skill)
