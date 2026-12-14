"""Build interleaved message timeline from SSE chunks (mirrors chat-ui reducer.ts)."""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from src.runtime.plan_display import (
    feed_plan_aware_display,
    strip_plan_blocks_for_chat_display,
)


# ``tool_event`` payload types emitted by src/runtime/subagent_orchestrator.py
# on the parent session bus.
SUBAGENT_EVENT_TYPES = frozenset({"subagent_start", "subagent_step", "subagent_end"})

# ``tool_event`` payload types of MCP approval cards
# (src/runtime/elicitation_wait_registry.py). The timeline keeps only a small
# ``elicitation`` segment (server, tool, outcome), never the server's message,
# so the chat shows "permission granted / denied" after a reload too.
ELICITATION_EVENT_TYPES = frozenset({"mcp_elicitation", "mcp_elicitation_resolved"})

# Max child tool steps kept per sub-agent in the persisted timeline.
SUBAGENT_MAX_STEPS = 40


def _seg_id(prefix: str, n: int) -> str:
    return f"{prefix}_{n}"


class TimelineBuilder:
    def __init__(self) -> None:
        self.segments: List[Dict[str, Any]] = []
        self._plan_capture_active = False
        self._plan_capture_phase = "none"
        self._plan_capture_pending = ""
        self._tool_steps: Dict[str, Dict[str, Any]] = {}
        self._tool_order: List[str] = []
        self._active_tool_by_id: Dict[str, str] = {}
        self._active_tool_by_name: Dict[str, str] = {}
        self._artifacts: Dict[str, Dict[str, Any]] = {}
        self._artifact_order: List[str] = []
        # Sub-agent progress keyed by the parent ``delegate_to_agent`` tool
        # call id; attached to that tool segment as ``subagent``.
        self._subagents: Dict[str, Dict[str, Any]] = {}
        # Agent step in progress (``llm_step`` SSE event, 1-based). Reasoning,
        # text and tool segments record it as ``llmStep`` for the "step N"
        # label of chat-ui's full tools view; None before the first step.
        self._llm_step: Optional[int] = None

    def _stamp(self, seg: Dict[str, Any]) -> Dict[str, Any]:
        """Return ``seg`` with the current agent step, when one is known."""
        if self._llm_step is not None and "llmStep" not in seg:
            return {**seg, "llmStep": self._llm_step}
        return seg

    def _same_step(self, seg: Dict[str, Any]) -> bool:
        """True when ``seg`` belongs to the step in progress (text and
        reasoning of different steps are never merged into one segment)."""
        return seg.get("llmStep") == self._llm_step

    def apply_chunk(self, chunk: Dict[str, Any]) -> None:
        ctype = str(chunk.get("type") or "")

        if ctype == "token":
            piece = chunk.get("content")
            piece = piece if isinstance(piece, str) else ""
            filtered, self._plan_capture_phase, self._plan_capture_pending = (
                feed_plan_aware_display(
                    piece, self._plan_capture_phase, self._plan_capture_pending
                )
            )
            self._plan_capture_active = self._plan_capture_phase != "none"
            if filtered:
                self._append_text(filtered)
            return

        if ctype == "llm_step":
            try:
                self._llm_step = int(chunk.get("step"))
            except (TypeError, ValueError):
                pass
            return

        if ctype == "reasoning":
            piece = chunk.get("reasoning")
            if piece is None:
                text = ""
            elif isinstance(piece, str):
                text = piece
            else:
                try:
                    text = json.dumps(piece, ensure_ascii=False)
                except (TypeError, ValueError):
                    text = str(piece)
            self._append_reasoning(text)
            return

        if ctype == "tool_event":
            ev = chunk.get("event") or {}
            if not isinstance(ev, dict):
                return
            et = str(ev.get("type") or "")
            name = str(ev.get("name") or "tool")

            if et == "chart":
                # Chart produced by a charts tool: keep only a reference in the
                # persisted timeline (the dataset lives in session_charts and is
                # re-injected by the chat-ui history endpoint), so the periodic
                # timeline_json flushes stay small.
                cid = str(ev.get("id") or "").strip()
                if cid and not any(
                    s.get("kind") == "chart" and s.get("id") == cid
                    for s in self.segments
                ):
                    seg: Dict[str, Any] = {"kind": "chart", "id": cid}
                    if ev.get("tool_call_id"):
                        seg["toolCallId"] = str(ev["tool_call_id"])
                    self.segments.append(seg)
                return

            if et in SUBAGENT_EVENT_TYPES:
                self._apply_subagent_event(ev)
                return

            if et in ELICITATION_EVENT_TYPES:
                self._apply_elicitation_event(et, ev)
                return

            if et == "request_sync":
                sync_name = str(ev.get("tool_name") or ev.get("name") or "tool")
                tid = f"sync:{sync_name}"
                if tid not in self._tool_steps:
                    self._upsert_tool(
                        {
                            "kind": "tool",
                            "id": tid,
                            "name": sync_name,
                            "input": {"_pending": True},
                            "status": "running",
                        }
                    )
                    self._tool_steps[tid] = {
                        "id": tid,
                        "name": sync_name,
                        "input": {"_pending": True},
                        "status": "running",
                    }
                    if tid not in self._tool_order:
                        self._tool_order.append(tid)
                    self._active_tool_by_name[sync_name] = tid
            elif et == "tool_start":
                tid = (
                    str(ev.get("id") or "").strip() or f"{name}:{len(self._tool_order)}"
                )
                self._upsert_tool(
                    {
                        "kind": "tool",
                        "id": tid,
                        "name": name,
                        "input": ev.get("input"),
                        "status": "running",
                    }
                )
                self._tool_steps[tid] = {
                    "id": tid,
                    "name": name,
                    "input": ev.get("input"),
                    "status": "running",
                }
                if tid not in self._tool_order:
                    self._tool_order.append(tid)
                self._active_tool_by_name[name] = tid
                eid = str(ev.get("id") or "").strip()
                if eid:
                    self._active_tool_by_id[eid] = tid
            elif et == "tool_end":
                tid = self._resolve_tool_id(ev, name)
                cur = self._tool_steps.get(tid) or {
                    "id": tid,
                    "name": name,
                    "input": ev.get("input") or {},
                }
                output = str(ev.get("output") or "")
                seg = {
                    "kind": "tool",
                    "id": tid,
                    "name": cur.get("name") or name,
                    "input": cur.get("input")
                    if cur.get("input") is not None
                    else ev.get("input"),
                    "output": output,
                    "status": "done",
                }
                if isinstance(ev.get("tokens_in"), int):
                    seg["tokens_in"] = ev["tokens_in"]
                if isinstance(ev.get("tokens_out"), int):
                    seg["tokens_out"] = ev["tokens_out"]
                self._upsert_tool(seg)
                self._tool_steps[tid] = {**cur, "output": output, "status": "done"}
                if tid not in self._tool_order:
                    self._tool_order.append(tid)
                self._active_tool_by_name.pop(name, None)
                eid = str(ev.get("id") or "").strip()
                if eid:
                    self._active_tool_by_id.pop(eid, None)
            elif et == "tool_error":
                tid = self._resolve_tool_id(ev, name)
                cur = self._tool_steps.get(tid) or {
                    "id": tid,
                    "name": name,
                    "input": ev.get("input") or {},
                }
                seg = {
                    "kind": "tool",
                    "id": tid,
                    "name": cur.get("name") or name,
                    "input": cur.get("input")
                    if cur.get("input") is not None
                    else ev.get("input"),
                    "output": str(ev.get("error") or ""),
                    "status": "error",
                    "isError": True,
                }
                self._upsert_tool(seg)
                self._tool_steps[tid] = {
                    **cur,
                    "output": str(ev.get("error") or ""),
                    "isError": True,
                    "status": "error",
                }
                if tid not in self._tool_order:
                    self._tool_order.append(tid)
                self._active_tool_by_name.pop(name, None)
                eid = str(ev.get("id") or "").strip()
                if eid:
                    self._active_tool_by_id.pop(eid, None)
            return

        if ctype == "artifact_start":
            art = chunk.get("artifact") or {}
            if not isinstance(art, dict):
                return
            aid = str(art.get("identifier") or "unknown")
            if aid not in self._artifacts:
                self._artifact_order.append(aid)
            self._artifacts[aid] = {
                "id": aid,
                "title": str(art.get("title") or aid),
                "artType": str(art.get("type") or "text"),
                "buffer": "",
            }
            a_seg = {
                "kind": "artifact",
                "id": aid,
                "title": str(art.get("title") or aid),
                "artType": str(art.get("type") or "text"),
                "buffer": "",
            }
            idx = next(
                (
                    i
                    for i, s in enumerate(self.segments)
                    if s.get("kind") == "artifact" and s.get("id") == aid
                ),
                -1,
            )
            if idx >= 0:
                self.segments[idx] = a_seg
            else:
                self.segments.append(a_seg)
            return

        if ctype == "artifact_content":
            aid = chunk.get("artifact_id")
            ids = (
                [str(aid)]
                if aid and str(aid) in self._artifacts
                else list(self._artifact_order)
            )
            piece = str(chunk.get("content") or "")
            for art_id in ids:
                a = self._artifacts.get(art_id)
                if not a:
                    continue
                buf = (a.get("buffer") or "") + piece
                self._artifacts[art_id] = {**a, "buffer": buf}
                idx = next(
                    (
                        i
                        for i, s in enumerate(self.segments)
                        if s.get("kind") == "artifact" and s.get("id") == art_id
                    ),
                    -1,
                )
                if idx >= 0:
                    self.segments[idx] = {**self.segments[idx], "buffer": buf}
            return

        if ctype == "artifact_end":
            art = chunk.get("artifact") or {}
            if not isinstance(art, dict):
                return
            aid = str(art.get("identifier") or "")
            cur = self._artifacts.get(aid)
            if not cur:
                return
            self._artifacts[aid] = {
                **cur,
                "savedPath": str(art.get("path") or ""),
                "version": int(art.get("version") or 1),
                "execution": str(art["execution"])
                if art.get("execution") is not None
                else None,
            }
            idx = next(
                (
                    i
                    for i, s in enumerate(self.segments)
                    if s.get("kind") == "artifact" and s.get("id") == aid
                ),
                -1,
            )
            if idx >= 0:
                self.segments[idx] = {
                    **self.segments[idx],
                    "savedPath": str(art.get("path") or ""),
                    "version": int(art.get("version") or 1),
                    "execution": str(art["execution"])
                    if art.get("execution") is not None
                    else None,
                    "buffer": "",
                }
            return

        if ctype == "final":
            text = chunk.get("text")
            if isinstance(text, str) and text.strip():
                visible = strip_plan_blocks_for_chat_display(text)
                if visible:
                    self._append_text(visible)
            return

        if ctype == "turn_outcome":
            msg = chunk.get("message")
            if isinstance(msg, str) and msg.strip():
                self.apply_turn_outcome(
                    msg.strip(),
                    code=str(chunk.get("code") or "") or None,
                    details=chunk.get("details")
                    if isinstance(chunk.get("details"), dict)
                    else {},
                )
            return

        if ctype == "error":
            msg = chunk.get("content") or chunk.get("message")
            if isinstance(msg, str) and msg.strip():
                self._upsert_status(msg.strip(), tone="warning")
            return

    def apply_turn_outcome(
        self,
        message: str,
        *,
        code: Optional[str] = None,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        text = (message or "").strip()
        if not text:
            return
        seg: Dict[str, Any] = {
            "kind": "status",
            "id": "live_turn_status",
            "content": text,
            "tone": "warning",
        }
        if code:
            seg["outcomeCode"] = code
        if details:
            seg["outcomeDetails"] = details
        self._upsert_status_segment(seg)

    def _upsert_status(self, content: str, *, tone: str = "info") -> None:
        self._upsert_status_segment(
            {
                "kind": "status",
                "id": "live_turn_status",
                "content": content,
                "tone": tone,
            }
        )

    def _upsert_status_segment(self, seg: Dict[str, Any]) -> None:
        idx = next(
            (
                i
                for i, s in enumerate(self.segments)
                if s.get("kind") == "status" and s.get("id") == "live_turn_status"
            ),
            -1,
        )
        if idx >= 0:
            self.segments[idx] = seg
        else:
            self.segments.append(seg)

    def to_list(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for seg in self.segments:
            s = dict(seg)
            if s.get("kind") == "artifact":
                s["buffer"] = ""
            out.append(s)
        return out

    def to_json(self) -> Optional[str]:
        segs = self.to_list()
        if not segs:
            return None
        return json.dumps(segs, ensure_ascii=False)

    def _append_reasoning(self, piece: str) -> None:
        if not piece:
            return
        if (
            self.segments
            and self.segments[-1].get("kind") == "reasoning"
            and self._same_step(self.segments[-1])
        ):
            last = self.segments[-1]
            self.segments[-1] = {**last, "content": (last.get("content") or "") + piece}
            return
        self.segments.append(
            self._stamp(
                {
                    "kind": "reasoning",
                    "id": _seg_id("reasoning", len(self.segments)),
                    "content": piece,
                }
            )
        )

    def _append_text(self, piece: str) -> None:
        if not piece:
            return
        if (
            self.segments
            and self.segments[-1].get("kind") == "text"
            and self._same_step(self.segments[-1])
        ):
            last = self.segments[-1]
            self.segments[-1] = {**last, "content": (last.get("content") or "") + piece}
            return
        self.segments.append(
            self._stamp(
                {
                    "kind": "text",
                    "id": _seg_id("text", len(self.segments)),
                    "content": piece,
                }
            )
        )

    def _apply_subagent_event(self, ev: Dict[str, Any]) -> None:
        """Merge a ``subagent_start|step|end`` event into its parent tool segment.

        Mirrors the chat-ui reducer: the ``delegate_to_agent`` tool card shows
        the sub-agent status, its tool steps and a result preview, and links to
        the child conversation. Steps are capped so long runs keep the
        persisted timeline small (the transcript holds the full detail).
        """
        tid = str(ev.get("parent_tool_call_id") or "").strip()
        if not tid:
            return
        et = str(ev.get("type") or "")
        state = self._subagents.setdefault(
            tid,
            {
                "runId": str(ev.get("run_id") or ""),
                "conversationId": str(ev.get("child_conversation_id") or ""),
                "profile": str(ev.get("profile") or ""),
                "status": "running",
                "steps": [],
                "stepCount": 0,
            },
        )
        if et == "subagent_start":
            state["profileName"] = str(ev.get("profile_name") or state["profile"])
            state["task"] = str(ev.get("task") or "")
            state["status"] = "running"
        elif et == "subagent_step":
            step = ev.get("step") if isinstance(ev.get("step"), dict) else {}
            sid = str(step.get("id") or "")
            steps: List[Dict[str, Any]] = state["steps"]
            existing = next((x for x in steps if sid and x.get("id") == sid), None)
            if existing is not None:
                existing["status"] = str(step.get("status") or existing["status"])
            else:
                if str(step.get("status") or "") == "running":
                    state["stepCount"] = int(state.get("stepCount") or 0) + 1
                steps.append(
                    {
                        "id": sid,
                        "name": str(step.get("name") or "tool"),
                        "status": str(step.get("status") or "running"),
                    }
                )
                del steps[:-SUBAGENT_MAX_STEPS]
        elif et == "subagent_end":
            state["status"] = str(ev.get("status") or "done")
            if isinstance(ev.get("steps"), int):
                state["stepCount"] = ev["steps"]
            if ev.get("error"):
                state["error"] = str(ev["error"])
            state["resultPreview"] = str(ev.get("result_preview") or "")
            files = ev.get("files")
            if isinstance(files, list):
                state["files"] = [str(f) for f in files][:50]
            # Steps still marked running when the child ended were interrupted.
            for x in state["steps"]:
                if x.get("status") == "running":
                    x["status"] = "done" if state["status"] == "done" else "error"
        idx = next(
            (
                i
                for i, seg in enumerate(self.segments)
                if seg.get("kind") == "tool" and seg.get("id") == tid
            ),
            -1,
        )
        if idx >= 0:
            self.segments[idx] = {**self.segments[idx], "subagent": dict(state)}

    def _apply_elicitation_event(self, et: str, ev: Dict[str, Any]) -> None:
        """Record an MCP approval card and its outcome (same shape as chat-ui's ElicitationSegment).

        The pending event creates the segment where the card appeared; the
        resolved event fills in status and choice. Options and message are not
        stored: a persisted card can no longer be answered.
        """
        eid = str(ev.get("id") or "").strip()
        if not eid:
            return
        idx = next(
            (
                i
                for i, s in enumerate(self.segments)
                if s.get("kind") == "elicitation" and s.get("id") == eid
            ),
            -1,
        )
        if et == "mcp_elicitation":
            if idx < 0:
                self.segments.append(
                    {
                        "kind": "elicitation",
                        "id": eid,
                        "server": str(ev.get("server") or ""),
                        "toolName": str(ev.get("tool_name") or ""),
                        "options": [],
                        "status": "pending",
                    }
                )
            return
        if idx < 0:
            return
        status = str(ev.get("status") or "")
        seg = dict(self.segments[idx])
        seg["status"] = status if status in ("answered", "declined") else "expired"
        seg["choice"] = ev.get("choice") if isinstance(ev.get("choice"), str) else None
        if isinstance(ev.get("choice_label"), str):
            seg["choiceLabel"] = ev["choice_label"]
        self.segments[idx] = seg

    def _upsert_tool(self, seg: Dict[str, Any]) -> None:
        tid = seg.get("id")
        # Keep the sub-agent block when tool_end / tool_error rewrite the segment.
        sub = self._subagents.get(str(tid or ""))
        if sub is not None and "subagent" not in seg:
            seg = {**seg, "subagent": dict(sub)}
        idx = next(
            (
                i
                for i, s in enumerate(self.segments)
                if s.get("kind") == "tool" and s.get("id") == tid
            ),
            -1,
        )
        if idx >= 0:
            # tool_end / tool_error rebuild the segment: keep the step of the
            # call that started it.
            prev_step = self.segments[idx].get("llmStep")
            if prev_step is not None and "llmStep" not in seg:
                seg = {**seg, "llmStep": prev_step}
            self.segments[idx] = seg
        else:
            self.segments.append(self._stamp(seg))

    def _resolve_tool_id(self, ev: Dict[str, Any], name: str) -> str:
        eid = str(ev.get("id") or "").strip()
        if eid and eid in self._tool_steps:
            return eid
        if eid and eid in self._active_tool_by_id:
            return self._active_tool_by_id[eid]
        if name in self._active_tool_by_name:
            return self._active_tool_by_name[name]
        for i in range(len(self._tool_order) - 1, -1, -1):
            key = self._tool_order[i]
            if self._tool_steps.get(key, {}).get("name") == name:
                return key
        return eid or name
