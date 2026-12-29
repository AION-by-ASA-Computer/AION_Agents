---
sidebar_position: 1
title: Optional agent features
description: Context compression, skills written in chat and hooks, and when to turn each one on or off.
---

# Optional agent features

This page explains three optional mechanisms of the agent: context compression, skills written in chat and hooks. Each one is switched on or off on its own. It is for developers and administrators deciding how a deployment should behave.

:::note
AION no longer writes skills by itself. The automatic generation from tool use, the skill patcher and the periodic suggestions ("nudge") were removed with their variables (`AION_SKILL_DISTILL_*`, `AION_SKILL_PATCH_ENABLED`, `AION_NUDGE_*`: ignored if still in `.env`). What an agent has to remember goes in the [Mnemos memory](../memory/mnemos.md).
:::

---

## Context Compression

**Module:** `src/memory/context_compressor.py`

### Why compression?

**Problem:** LLM models have token limits (typically 32k-128k). If the context exceeds the limit:
1. **Truncated responses:** `finish_reason=length`.
2. **Costs and Latency:** More tokens = more cost and slower responses.

**Solution:** Compress the context keeping key information through LLM summarization, preserving the last messages intact.

---

## Approval System

**Module:** `src/security/approval_manager.py`
**DB Table:** `approval_rules`

### Why approval system?

:::warning Not active
`src/security/approval_manager.py` exists but no tool calls it: `AION_APPROVAL_*` currently has no effect and no tool asks for approval. Plan-mode approval (`draft_execution_plan`) is a separate mechanism. The description below is the intended design.
:::

It guarantees security in the execution of sensitive tools (shell, python, file writing).
- **Auto-allow**: For safe tools or already approved rules.
- **Ask**: Explicitly requests the user's intervention via SSE `approval_required`.
- **Smart Learning**: If `AION_APPROVAL_LEARN=1`, the system learns from the user's approvals by creating persistent rules in `aion.db`.

---

## Skills written in chat

**MCP server:** `skills_hub` (plugin AION)

With `skill_save`, `skill_append` and `skill_delete` an agent can write the skills of the organisation, which everybody then uses. The tools are off by default and at every start: see [Skills and System Prompts](../configuration/skills-and-prompts.md#security-and-write-gating-aion_skill_write_enabled).

---

## Hook System and Subagents

**Modules:** `src/runtime/hooks.py`, `src/runtime/subagent_orchestrator.py`
Introduced in V2 to allow extreme extensibility. Hooks allow injecting logic in each phase of the lifecycle (e.g., PII redaction, custom logging, message transformation). Sub-agents let the agent delegate a self-contained task to another profile: see [Sub-agents](../agents/subagents.md).

---

## Summary: When to enable what

| Feature | Enable when... | Disable when... | Overhead |
|---------|-------------------|----------------------|----------|
| **Compression** | Long sessions (>50 messages) | Short sessions, maximum precision | +1-2s per turn |
| **Approval** | Production, sensitive tools (shell) | Local development environment | Turn block for user input |
| **Skills written in chat** | A trusted person builds skills by talking to an agent | Always otherwise (default) | Negligible (gating tool) |

---

## Configuration (V2)

```bash
# Compression
AION_CONTEXT_COMPRESS_ENABLED=1
AION_CONTEXT_COMPRESS_THRESHOLD=0.5
AION_CONTEXT_COMPRESS_MODEL_WINDOW=32768
AION_CONTEXT_COMPRESS_KEEP_LAST=6

# Approval (not active: approval_manager is not wired to any tool)
# AION_APPROVAL_ENABLED=1
# AION_APPROVAL_LEARN=1
# AION_APPROVAL_CRITICAL_TOOLS=sandbox_execute_python,shell_execute

```

---

## Related documents

- [Agent Pipeline](../api-and-runtime/agent-pipeline.md) - Where these features run
- [REST API v1](../api-and-runtime/rest-api.md) - SSE events for Approval
- [Environment variables](../configuration/environment.md) - Complete list of variables
- [Skills and System Prompts](../configuration/skills-and-prompts.md) - How skills and the skills_hub MCP server work
