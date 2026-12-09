"""Sandbox fixes found while generating an Excel file (2026-12-02).

Covers:
- ``classify_tool_result_text``: the output of content tools (reading a file,
  grep, listing, skill_view) is never turned into an error by keyword
  heuristics ("syntax error", "Traceback", a JSON file with an "error"
  field); only the tool's own ``{"ok": false}`` envelope or an ``Error:``
  prefix counts. SQL tools keep the keyword detection.
- ``add_skill_scripts_path``: scripts under ``scripts/`` (skill packages)
  get their folder on ``PYTHONPATH`` so ``from office.soffice import ...``
  works despite ``PYTHONSAFEPATH=1``; agent scripts in ``workspace/`` do not.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from src.runtime.mcp_tool_result import classify_tool_result_text
from src.security.session_env import add_skill_scripts_path

PY_SOURCE = (
    "try:\n    run()\nexcept SyntaxError:\n"
    "    print('syntax error: permission denied, Traceback failed')\n"
)


def test_file_content_is_not_an_error():
    """Reading source code full of error words is a success."""
    for tool in (
        "sandbox_read_text_file",
        "session_sandbox-sandbox_read_text_file",
        "sandbox_grep_content",
        "skill_view",
    ):
        is_err, out = classify_tool_result_text(PY_SOURCE, tool)
        assert is_err is False and out == PY_SOURCE, tool


def test_json_file_with_error_field_is_content():
    """A JSON *file* with an "error" key is content, not a tool failure."""
    data = json.dumps({"error": "timeout", "ok_count": 3})
    assert classify_tool_result_text(data, "sandbox_read_text_file")[0] is False


def test_content_tools_still_report_real_errors():
    """The tool's own failure envelope and ``Error:`` prefix stay errors."""
    envelope = json.dumps({"ok": False, "error": "not_found", "message": "missing"})
    is_err, out = classify_tool_result_text(envelope, "sandbox_read_file_chunk")
    assert is_err is True and json.loads(out)["error"] == "not_found"
    assert classify_tool_result_text("Error: bad subdir", "sandbox_list_files")[0]


def test_sql_tools_keep_keyword_detection():
    """Database tools still turn SQL error text into a visible error."""
    is_err, out = classify_tool_result_text(
        'ERROR: relation "x" does not exist', "postgres-execute_sql"
    )
    assert is_err is True and json.loads(out)["error"] == "sql_execution_error"


def test_skill_scripts_get_their_folder_on_pythonpath(tmp_path):
    """``scripts/recalc.py`` can import ``office`` (sibling package)."""
    env = {"PYTHONPATH": "/app"}
    add_skill_scripts_path(env, tmp_path, "scripts/recalc.py")
    parts = env["PYTHONPATH"].split(os.pathsep)
    assert parts[0] == str((tmp_path / "scripts").resolve())
    assert parts[1:] == ["/app"]
    add_skill_scripts_path(env, tmp_path, "scripts/inspect_xlsx.py")
    assert env["PYTHONPATH"].split(os.pathsep).count(parts[0]) == 1


def test_workspace_scripts_keep_safe_path(tmp_path: Path):
    """Agent-written scripts never get their folder on ``PYTHONPATH``: a
    ``workspace/inspect.py`` must not shadow the standard library."""
    env = {"PYTHONPATH": "/app"}
    add_skill_scripts_path(env, tmp_path, "workspace/inspect.py")
    assert env == {"PYTHONPATH": "/app"}
