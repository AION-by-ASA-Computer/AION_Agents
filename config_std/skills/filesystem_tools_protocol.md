---
name: filesystem_tools_protocol
description: "Protocol for advanced session workspace navigation and editing (grep, glob, chunk read, edit)."
tags: [core, protocol, filesystem, coding]
status: verified
source: curated
version: 6
---

# Filesystem Tools Protocol

Tools marked **search** are not in the initial tool list. Call `tool_search` with the exact name, then call the tool on the next step. Tools marked **loaded** are already callable.

## Documents and project files are NOT in the session sandbox

`sandbox_*` tools (`sandbox_list_files`, `sandbox_grep_content`, `sandbox_read_text_file`, ...) only see the current chat session files (`uploads/`, `workspace/`, `derived/`). They do **not** see agent datasets or the shared project files.

If datasets are available in this chat (`dataset_search`, `dataset_grep`, `dataset_list_documents`, `dataset_read_pages`, `dataset_fetch_file`), **you MUST search them** for any question about documents, tests, reports, procedures or project files **before** saying nothing was found. An empty `uploads/` or `workspace/` is expected and is not proof that documents are missing. Preferred path: `dataset_search` first; `dataset_grep` for exact codes/terms; `dataset_list_documents` for the file inventory/status; `dataset_read_pages` for the extracted text; `dataset_fetch_file` only when you need the original file for sandbox processing.

## When to use each filesystem tool

| Scenario | Recommended tool |
|----------|------------------|
| Search project/company documents, tests or project files | **`dataset_search`** (mandatory when datasets are available) / `dataset_grep` / `dataset_list_documents` — **not** `sandbox_grep_content` |
| Read extracted pages of a dataset document | **`dataset_read_pages`** (then `dataset_fetch_file` only for the original) |
| Create a new file | **loaded** `sandbox_write_workspace_file` — read first if the file may already exist |
| Append to a large JSON/CSV in chunks | **search** `sandbox_append_workspace_file` — when one write would truncate tool JSON |
| Small targeted change on existing file | **loaded** `sandbox_edit_workspace_file` — always `relative_path`, `old_string`, `new_string` (optional `replace_all`) |
| Multi-file or incremental patch | **search** `sandbox_apply_patch` |
| Find where a pattern appears | **loaded** `sandbox_grep_content` |
| List files by wildcard/pattern | **search** `sandbox_fnmatch_glob` |
| Read part of a large file | **loaded** `sandbox_read_file_chunk` |
| Read a whole workspace script / text file | **loaded** `sandbox_read_text_file` — **omit `max_bytes`** (do not pass 3000/5000) |
| List offloaded tool outputs (web_fetch, etc.) | **loaded** `sandbox_list_files(subdir="tool_results")` then `sandbox_read_file_chunk` on `derived/tool_results/...` |
| Search inside offloaded tool text | **loaded** `sandbox_grep_content(..., relative_root="derived", glob_filter="tool_results/*.txt")` |
| Execute Python script | **loaded** `sandbox_run_python_file` (`workspace/*.py` only) |
| Office skill helpers (unpack/pack) | `skill_view(docx)` then **search** `sandbox_exec_allowlisted` on `scripts/office/...` |
| After docx unpack (read/grep/edit XML) | Unpack to **`workspace/unpacked/`**; then `sandbox_grep_content`, `sandbox_read_text_file`, `sandbox_edit_workspace_file` under `workspace/unpacked/` |
| Install npm packages (docx, …) | `sandbox_install_npm_packages` (not `sandbox_exec_allowlisted`) |
| Find orchestration plan for this chat | **`list_session_execution_plans`** — **never** `sandbox_fnmatch_glob("execution_plan_*.md")` |
| Execution plan progress / task list | **`get_execution_plan`** (plan_id optional) — **not** workspace files |
| Edit execution plan (goal, tasks, deps) | **`update_execution_plan`** — full markdown to DB |


## Workflow: multi-file refactor

```text
1. sandbox_fnmatch_glob("**/*.py") to list candidate files
2. sandbox_grep_content("old_pattern") to locate matches
3. For each file:
   a) sandbox_read_file_chunk(file) to confirm context
   b) sandbox_edit_workspace_file(file, old, new) to patch
4. sandbox_run_python_file to validate runtime behavior
```

## Workflow: offloaded tool results (AION offload)

When context shows `[AION offload]` or the tool trace lists paths under `derived/tool_results/`:

```text
1. sandbox_list_files(subdir="tool_results")  # or read path from tool trace / ledger
2. sandbox_read_file_chunk("derived/tool_results/0003_web_fetch_page_call.txt", offset_lines=0, max_lines=200)
3. For scores/patterns: sandbox_grep_content("2-1", relative_root="derived", glob_filter="tool_results/*.txt", fixed_string=True)
```

- `derived/tool_results/` is **read-only** session storage (not under `workspace/`).
- Use `offset_lines=0` first — offload files are often a few very long lines.

## Workflow: large-file analysis

```text
1. sandbox_read_file_chunk(file, max_lines=50) for preview + total_lines
2. If truncated=true, continue with offset_lines
3. sandbox_grep_content(pattern, glob_filter="filename.ext") for precise search
```

## Tool preference order (OpenCode-style)

1. **`sandbox_edit_workspace_file`** — smallest change on an existing file
2. **`sandbox_apply_patch`** — multi-hunk / multi-file (when exposed for your model)
3. **`sandbox_write_workspace_file`** — new file or full rewrite only when edit/patch is impractical

## `sandbox_edit_workspace_file` — required parameters

The model must pass **all** of these fields in a single call:

```json
{
  "relative_path": "workspace/file_name.py",
  "old_string": "exact text to replace",
  "new_string": "new text"
}
```

Do not call the tool with only `old_string` / `replace_all`: `relative_path` is missing and the server rejects the request.

## Common error handling

**Edit `missing_arguments`**
- Re-read the file with `sandbox_read_file_chunk` and retry the call with all three required parameters.

**Edit `zero_matches`**
- Re-read the section with `sandbox_read_file_chunk`.
- Use `sandbox_grep_content(..., fixed_string=True)` to locate exact text.
- The file may have changed since the previous read.

**Run `file_not_found` / `empty_file`**
- Create the script with `sandbox_write_workspace_file` before `sandbox_run_node_file` or `sandbox_run_python_file`.

**Grep `invalid_regex`**
- Use `fixed_string=True` for literal matching.
- Or escape regex special characters.

**Read `File too large (max 3000 bytes)`**
- The model passed a tiny `max_bytes`; the server ignores values below 64KB and uses `AION_SANDBOX_READ_TEXT_MAX_BYTES` (default 2MB).
- For files beyond that cap, use `sandbox_read_file_chunk` with `offset_lines`.

**Grep `invalid_root` / empty glob after unpack**
- Unpack output must be under `workspace/unpacked/` (recommended) or use `relative_root="unpacked"` if you used session-root `unpacked/`.
- Do not pass `max_bytes` to `sandbox_grep_content` — use `max_file_bytes` (alias `max_bytes` is also accepted).

## Notes

- `pandoc` must be on PATH in the backend container/host; prefer unpack + sandbox grep/read for `.docx` edits.
- Paths are always relative to the session root; writable code lives under `workspace/`.
- Read-only tool offload files live under `derived/tool_results/` (see workflow above).
