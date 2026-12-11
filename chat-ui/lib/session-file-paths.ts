/**
 * Session file filtering utilities.
 * `isUserFacingGeneratedFile` filters out internal engine artifacts, tool
 * cache, scripts (.py, .js, .ts) and runtime configurations (.json) so only
 * user-facing output files are shown (download chips, timeline);
 * `sessionFileKind` sorts the agent's files into the "Output" and "Script"
 * folders of the chat files panel.
 */

const EXCLUDED_EXTENSIONS = new Set([
  "json",
  "jsonl",
  "py",
  "pyc",
  "pyo",
  "pyd",
  "js",
  "mjs",
  "cjs",
  "ts",
  "tsx",
  "jsx",
  "sh",
  "bash",
  "bat",
  "cmd",
  "ps1",
  "tmp",
  "temp",
  "log",
  "lock",
  "pid",
  "swp",
]);

/** Offloaded tool results (L1 context offloading) — hidden from user file lists. */
export function isToolOffloadSessionPath(relativePath?: string | null): boolean {
  const rel = (relativePath || "").replace(/\\/g, "/").trim();
  return rel.startsWith("derived/tool_results/");
}

/**
 * Intelligent filter for files generated in session workspace.
 * True only for actual user-facing deliverable files (e.g. .docx, .xlsx, .pdf, .csv, .zip, images, reports).
 */
export function isUserFacingGeneratedFile(relativePathOrName?: string | null): boolean {
  if (!relativePathOrName) return false;
  const rel = relativePathOrName.replace(/\\/g, "/").trim();
  if (isToolOffloadSessionPath(rel)) return false;

  const fileName = rel.split("/").pop() || "";
  if (!fileName || fileName.startsWith(".")) return false;
  // PII review payloads (older sessions saved them as workspace/pii_review.txt).
  if (/^pii_review\b/i.test(fileName)) return false;

  const dotIdx = fileName.lastIndexOf(".");
  if (dotIdx === -1) {
    // Files without extensions in workspace are typically internal scratch or binaries
    return false;
  }

  const ext = fileName.slice(dotIdx + 1).toLowerCase();
  return !EXCLUDED_EXTENSIONS.has(ext);
}

export function filterUserVisibleSessionFiles<T extends { relative_path?: string; name?: string }>(
  files: T[],
): T[] {
  return files.filter((f) => isUserFacingGeneratedFile(f.relative_path || f.name));
}

/**
 * Code and support files the agent writes to produce its results (scripts it
 * runs, the data / config files they read). Shown in the "Script" folder of
 * the chat files panel; everything else the agent writes is an output.
 * `.sql`, `.r`, `.ipynb`, `.yaml` are listed here although
 * `isUserFacingGeneratedFile` would accept them: for the user they are code,
 * not a deliverable.
 */
const SCRIPT_EXTENSIONS = new Set([
  "py",
  "js",
  "mjs",
  "cjs",
  "ts",
  "tsx",
  "jsx",
  "sh",
  "bash",
  "bat",
  "cmd",
  "ps1",
  "sql",
  "r",
  "ipynb",
  "json",
  "jsonl",
  "yaml",
  "yml",
  "toml",
]);

/**
 * Where a file written by the agent (`workspace/…`) goes in the files panel:
 * - `output`: a deliverable for the user (Word, Excel, PDF, PowerPoint,
 *   CSV, images, archives, text / Markdown / HTML reports…);
 * - `script`: code and its support files (see `SCRIPT_EXTENSIONS`);
 * - `hidden`: internal files (tool offload, PII review, dot-files, files
 *   without an extension, temp / log / lock / bytecode).
 *
 * Classification by extension only: no content sniffing, so it works the
 * same for old chats and for files listed before they are downloaded.
 */
export type SessionFileKind = "output" | "script" | "hidden";

export function sessionFileKind(relativePathOrName?: string | null): SessionFileKind {
  if (!relativePathOrName) return "hidden";
  const rel = relativePathOrName.replace(/\\/g, "/").trim();
  if (isToolOffloadSessionPath(rel)) return "hidden";
  const fileName = rel.split("/").pop() || "";
  if (!fileName || fileName.startsWith(".") || /^pii_review\b/i.test(fileName)) return "hidden";
  const dotIdx = fileName.lastIndexOf(".");
  if (dotIdx === -1) return "hidden";
  const ext = fileName.slice(dotIdx + 1).toLowerCase();
  if (SCRIPT_EXTENSIONS.has(ext)) return "script";
  return isUserFacingGeneratedFile(rel) ? "output" : "hidden";
}
