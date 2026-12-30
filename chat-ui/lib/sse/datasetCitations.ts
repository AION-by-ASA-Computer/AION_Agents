/**
 * Stable dataset citation links: the model is instructed to cite
 * `[full document path, p. N]` (the `folder/name` reported by the dataset
 * tools; PLAN_datasets.md §14.5), but real models also produce variants such
 * as `[GUIDA.pdf, capitoli 2–5, p. 4 e p. 8]`, `*file.pdf*, cap. 2 (p. 4)` or
 * `*Fonte: "Title" (date), pp. 2–6.*`.
 *
 * Assistant markdown turns all these markers into clickable links carrying
 * the canonical file name, folder, document/dataset ids and page;
 * `ChatWorkspace` opens the right-dock document viewer at that exact page
 * with the cited passage highlighted. Paths and metadata collected from the
 * message's dataset tool outputs let us resolve fuzzy human titles like
 * `"AION On-Premise – Soluzione e Costi"` only when the match is unambiguous.
 */

const CODE_FENCE_RE = /(```[\s\S]*?```|`[^`]+`)/g;

const PAGE_WORD = "(?:pp?\\.|pag\\.?|pagina|page|pages)";
const PAGE_RANGE = "(?:\\s*[-–—]\\s*\\d{1,5})?";
const FILE_EXT =
  "(?:pdf|docx?|pptx?|xlsx?|xls|csv|txt|md|rtf|odt|odp|ppt)";
const PAGE_REF_RE = new RegExp(
  `\\b${PAGE_WORD}\\s*(\\d{1,5})${PAGE_RANGE}`,
  "gi",
);

/** `[full document path, p. N]` outside code; a path may contain commas / spaces. */
const BRACKET_CITATION_RE = new RegExp(
  `(?<!!)\\[([^\\[\\]\\n]{1,300}),\\s*${PAGE_WORD}\\s*(\\d{1,5})${PAGE_RANGE}\\]`,
  "gi",
);
// Emphasis can be `*`/`**` or `_`/`__`; filenames often contain underscores,
// so the character class depends on the marker used.
const EMPHASIS_PAREN_RES = [
  new RegExp(
    `(\\*\\*|\\*)([^*\\n]{1,300}?\\.${FILE_EXT})\\1([^\\n\\[\\]]{0,160}?)\\(\\s*${PAGE_WORD}\\s*(\\d{1,5})${PAGE_RANGE}\\s*\\)`,
    "gi",
  ),
  new RegExp(
    `(__|_)([^_\\n]{1,300}?\\.${FILE_EXT})\\1([^\\n\\[\\]]{0,160}?)\\(\\s*${PAGE_WORD}\\s*(\\d{1,5})${PAGE_RANGE}\\s*\\)`,
    "gi",
  ),
];
/** `*file.pdf*, p. 4` */
const EMPHASIS_INLINE_RES = [
  new RegExp(
    `(\\*\\*|\\*)([^*\\n]{1,300}?\\.${FILE_EXT})\\1((?:\\s*[,;:]?\\s*|\\s+cap\\.?\\s*[\\w.-]{1,20}\\s*)?)${PAGE_WORD}\\s*(\\d{1,5})${PAGE_RANGE}`,
    "gi",
  ),
  new RegExp(
    `(__|_)([^_\\n]{1,300}?\\.${FILE_EXT})\\1((?:\\s*[,;:]?\\s*|\\s+cap\\.?\\s*[\\w.-]{1,20}\\s*)?)${PAGE_WORD}\\s*(\\d{1,5})${PAGE_RANGE}`,
    "gi",
  ),
];
/** `file.pdf, cap. 2 (p. 4)` (plain text, not inside another word/path). */
const PLAIN_PAREN_CITATION_RE = new RegExp(
  `(^|[^\\w./-])([^\\s\\[\\]()*_]{1,280}?\\.${FILE_EXT})([^\\n\\[\\]()]{0,80}?)\\(\\s*${PAGE_WORD}\\s*(\\d{1,5})${PAGE_RANGE}\\s*\\)`,
  "gi",
);
/** `file.pdf, p. 4` (plain text, compact form). */
const PLAIN_INLINE_CITATION_RE = new RegExp(
  `(^|[^\\w./-])([^\\s\\[\\]()*_]{1,280}?\\.${FILE_EXT})(\\s*[,;:]?\\s*)${PAGE_WORD}\\s*(\\d{1,5})${PAGE_RANGE}`,
  "gi",
);

const SOURCE_WORD = "(?:Fonte|Fonti|Riferimenti|Riferimento|Sources?|References?)";
const SOURCE_EMPHASIS_RE = new RegExp(
  `(\\*\\*|__|\\*|_)([^\\n]*?\\b${SOURCE_WORD}\\s*:[^*\\n]*?)\\1`,
  "gi",
);
const SOURCE_PLAIN_RE = new RegExp(
  `(^|\\n)([ \\t]*(?:${SOURCE_WORD})\\s*:[^\\n]+)`,
  "gi",
);

export const DATASET_CITATION_PREFIX = "#aion-cite-";

export type DatasetCitationTarget = {
  filename: string;
  page: number;
  /** Virtual folder inside the dataset (`""` = dataset root). */
  folderPath?: string;
  documentId?: string;
  datasetId?: string;
};

export type KnownDatasetFile = {
  /** Full virtual path (`folder/file`), when available. */
  path?: string;
  filename?: string;
  folderPath?: string;
  documentId?: string;
  datasetId?: string;
};

export type KnownDatasetFileInput = string | KnownDatasetFile;

type NormalizedKnownFile = {
  path: string;
  filename: string;
  /** undefined = folder unknown (a citation that matched no known file). */
  folderPath?: string;
  documentId?: string;
  datasetId?: string;
};

function normalizeFolder(folder?: string | null): string {
  return String(folder || "")
    .replace(/\\/g, "/")
    .replace(/^\/+|\/+$/g, "");
}

function splitDocumentPath(raw: string): { folderPath: string; filename: string } {
  const clean = raw.trim().replace(/\\/g, "/").replace(/^\/+|\/+$/g, "");
  const idx = clean.lastIndexOf("/");
  if (idx < 0) return { folderPath: "", filename: clean };
  return {
    folderPath: clean.slice(0, idx),
    filename: clean.slice(idx + 1),
  };
}

function joinDocumentPath(folderPath: string, filename: string): string {
  return folderPath ? `${folderPath}/${filename}` : filename;
}

function normalizeKnownFile(input: KnownDatasetFileInput): NormalizedKnownFile | null {
  if (typeof input === "string") {
    const path = input.trim().replace(/\\/g, "/").replace(/^\/+|\/+$/g, "");
    if (!path) return null;
    const { folderPath, filename } = splitDocumentPath(path);
    if (!filename) return null;
    return { path: joinDocumentPath(folderPath, filename), filename, folderPath };
  }
  if (!input || typeof input !== "object") return null;
  const fromPath = input.path ? splitDocumentPath(input.path) : null;
  const hasFolderField = typeof input.folderPath === "string";
  const folderPath = hasFolderField
    ? normalizeFolder(input.folderPath)
    : fromPath?.folderPath ?? "";
  const filename = (input.filename || fromPath?.filename || "").trim();
  if (!filename) return null;
  return {
    path: joinDocumentPath(folderPath, filename),
    filename,
    folderPath,
    documentId: input.documentId?.trim() || undefined,
    datasetId: input.datasetId?.trim() || undefined,
  };
}

function encodeTarget(target: DatasetCitationTarget): string {
  const payload: Record<string, unknown> = {
    f: target.filename,
    p: target.page,
  };
  if (target.folderPath !== undefined) payload.fp = target.folderPath;
  if (target.documentId) payload.d = target.documentId;
  if (target.datasetId) payload.ds = target.datasetId;
  const json = JSON.stringify(payload);
  return encodeURIComponent(json).replace(
    /[()'*!]/g,
    (c) => `%${c.charCodeAt(0).toString(16).toUpperCase()}`,
  );
}

/** Encode a citation target into the synthetic href `#aion-cite-…`. */
export function datasetCitationHref(
  filename: string,
  page: number,
  extras: Pick<DatasetCitationTarget, "folderPath" | "documentId" | "datasetId"> = {},
): string {
  return `${DATASET_CITATION_PREFIX}${encodeTarget({
    filename,
    page,
    ...extras,
  })}`;
}

/** Decode an `#aion-cite-…` href; null for any other link. */
export function parseDatasetCitationHref(href: string | undefined | null): DatasetCitationTarget | null {
  if (!href || !href.startsWith(DATASET_CITATION_PREFIX)) return null;
  const raw = href.slice(DATASET_CITATION_PREFIX.length);
  let json = raw;
  try {
    json = decodeURIComponent(raw);
  } catch {
    json = raw;
  }
  try {
    const decoded = JSON.parse(json) as {
      f?: unknown;
      p?: unknown;
      fp?: unknown;
      d?: unknown;
      ds?: unknown;
    };
    if (typeof decoded.f !== "string" || !decoded.f.trim()) return null;
    const page = Number(decoded.p);
    let folderPath =
      typeof decoded.fp === "string" ? normalizeFolder(decoded.fp) : undefined;
    let filename = decoded.f.trim();
    // Legacy links encoded the whole path/title in `f`.
    if (folderPath === undefined && /[\\/]/.test(filename)) {
      const split = splitDocumentPath(filename);
      folderPath = split.folderPath;
      filename = split.filename;
    }
    if (!filename) return null;
    const target: DatasetCitationTarget = {
      filename,
      page: Number.isFinite(page) && page > 0 ? page : 1,
    };
    if (folderPath !== undefined) target.folderPath = folderPath;
    if (typeof decoded.d === "string" && decoded.d.trim()) target.documentId = decoded.d.trim();
    if (typeof decoded.ds === "string" && decoded.ds.trim()) target.datasetId = decoded.ds.trim();
    return target;
  } catch {
    return null;
  }
}

function validPage(value: string): number | null {
  const n = Number.parseInt(value, 10);
  return Number.isFinite(n) && n >= 1 ? n : null;
}

type PageRef = { start: number; end: number; label: string; page: number };

function findPageRefs(text: string): PageRef[] {
  const refs: PageRef[] = [];
  PAGE_REF_RE.lastIndex = 0;
  for (const match of text.matchAll(PAGE_REF_RE)) {
    const page = validPage(match[1]);
    if (!page) continue;
    const start = match.index ?? 0;
    refs.push({ start, end: start + match[0].length, label: match[0], page });
  }
  return refs;
}

function tokenize(text: string): string[] {
  return Array.from(
    new Set(
      text
        .toLowerCase()
        .normalize("NFD")
        .replace(/[\u0300-\u036f]/g, "")
        .split(/[^a-z0-9]+/)
        .filter((t) => t.length >= 2 || /^\d+$/.test(t)),
    ),
  );
}

function fileNameTokens(name: string): string[] {
  const stem = name.replace(/\.[^.]+$/, "");
  return tokenize(stem);
}

/** Exact known file for a full path (or a unique bare file name). */
function directKnownFile(
  reference: string,
  knownFiles: NormalizedKnownFile[],
): NormalizedKnownFile | null {
  const ref = reference.trim().toLowerCase().replace(/\\/g, "/");
  if (!ref) return null;
  const sorted = knownFiles.slice().sort((a, b) => b.path.length - a.path.length);
  const byPath = sorted.find((f) => ref.includes(f.path.toLowerCase()));
  if (byPath) return byPath;
  const bare = ref.replace(/^\/+|\/+$/g, "");
  const byName = knownFiles.filter((f) => f.filename.toLowerCase() === bare);
  return byName.length === 1 ? byName[0] : null;
}

/** Fuzzy match; refuses ties between different paths (no silent wrong source). */
function fuzzyKnownFile(
  text: string,
  knownFiles: NormalizedKnownFile[],
): { file: NormalizedKnownFile | null; ambiguous: boolean } {
  if (!text.trim() || !knownFiles.length) return { file: null, ambiguous: false };
  const words = new Set(tokenize(text));
  if (words.size === 0) return { file: null, ambiguous: false };
  let best: { file: NormalizedKnownFile; score: number } | null = null;
  let tied = false;
  for (const file of knownFiles) {
    const tokens = fileNameTokens(file.filename);
    if (tokens.length === 0) continue;
    const overlap = tokens.filter((t) => words.has(t)).length;
    const coverage = overlap / tokens.length;
    // A short human title can match only a part of a long file name
    // ("Soluzione e Costi" vs "AION-On-Premise-Soluzione-e-Costi-...pdf"):
    // accept it when it covers most of the title's own words too.
    const titleCoverage = overlap / words.size;
    if (overlap < 2 || (coverage < 0.5 && titleCoverage < 0.5)) continue;
    const score = coverage * 10 + overlap;
    if (!best || score > best.score) {
      best = { file, score };
      tied = false;
    } else if (score === best.score && file.path !== best.file.path) {
      tied = true;
    }
  }
  if (!best) return { file: null, ambiguous: false };
  if (tied) return { file: null, ambiguous: true };
  return { file: best.file, ambiguous: false };
}

/** Best matching known dataset file path for a human title / citation text. */
export function bestKnownFileMatch(
  text: string,
  knownFiles: KnownDatasetFileInput[],
): string | null {
  const catalog = knownFiles
    .map(normalizeKnownFile)
    .filter((f): f is NormalizedKnownFile => Boolean(f));
  return fuzzyKnownFile(text, catalog).file?.path ?? null;
}

function fallbackFileForReference(reference: string): NormalizedKnownFile {
  const { folderPath, filename } = splitDocumentPath(reference);
  const name = filename || reference.trim();
  return {
    // A bare name says nothing about the folder: leaving it unknown lets the
    // viewer search every folder instead of only the dataset root.
    folderPath: folderPath || undefined,
    filename: name,
    path: joinDocumentPath(folderPath, name),
  };
}

function resolveKnownFile(
  reference: string,
  knownFiles: NormalizedKnownFile[],
  opts: { allowFallback?: boolean } = {},
): NormalizedKnownFile | null {
  const direct = directKnownFile(reference, knownFiles);
  if (direct) return direct;
  const fuzzy = fuzzyKnownFile(reference, knownFiles);
  if (fuzzy.file) return fuzzy.file;
  // Ambiguous labels must never silently open the wrong document.
  if (fuzzy.ambiguous) return null;
  return opts.allowFallback === false ? null : fallbackFileForReference(reference);
}

function markdownLink(label: string, file: NormalizedKnownFile, page: number): string {
  return `[${label}](${datasetCitationHref(file.filename, page, {
    folderPath: file.folderPath,
    documentId: file.documentId,
    datasetId: file.datasetId,
  })})`;
}

/** Rewrite one bracket/tool citation containing a filename and page references. */
function linkCitationContent(content: string, file: NormalizedKnownFile): string {
  const refs = findPageRefs(content);
  if (refs.length === 0) return markdownLink(content, file, 1);
  const lower = content.toLowerCase();
  let needle = file.path;
  let fnameIdx = lower.indexOf(needle.toLowerCase());
  if (fnameIdx < 0) {
    needle = file.filename;
    fnameIdx = lower.indexOf(needle.toLowerCase());
  }
  if (fnameIdx < 0) {
    // Fuzzy title only (e.g. `[Title, pp. 2–6]`): one link to the first page.
    return markdownLink(content, file, refs[0].page);
  }
  const edits: { start: number; end: number; repl: string }[] = [];
  edits.push({
    start: fnameIdx,
    end: fnameIdx + needle.length,
    repl: markdownLink(needle, file, refs[0].page),
  });
  for (const ref of refs) {
    edits.push({
      start: ref.start,
      end: ref.end,
      repl: markdownLink(ref.label, file, ref.page),
    });
  }
  edits.sort((a, b) => a.start - b.start);
  let out = "";
  let cursor = 0;
  for (const edit of edits) {
    if (edit.start < cursor) continue; // generated links do not overlap real refs
    out += content.slice(cursor, edit.start) + edit.repl;
    cursor = edit.end;
  }
  out += content.slice(cursor);
  return out;
}

/** Process a `Fonte: ...` / `Riferimenti: ...` line using known files. */
function linkSourceText(
  body: string,
  knownFiles: NormalizedKnownFile[],
): string | null {
  const refs = findPageRefs(body);
  const direct = directKnownFile(body, knownFiles);
  const matched = direct || fuzzyKnownFile(body, knownFiles).file;
  if (!matched) return null;
  const firstPage = refs[0]?.page ?? 1;
  const generated: string[] = [];
  const placeholder = (label: string, page: number): string => {
    const token = `\u0000L${generated.length}\u0000`;
    generated.push(markdownLink(label, matched, page));
    return token;
  };
  let out = body;
  if (direct) {
    const idx = out.toLowerCase().indexOf(direct.path.toLowerCase());
    if (idx >= 0) {
      out =
        out.slice(0, idx) +
        placeholder(out.slice(idx, idx + direct.path.length), firstPage) +
        out.slice(idx + direct.path.length);
    }
  }
  // Quoted title: clickable to the first referenced page.
  out = out.replace(
    /(["“”'«»])([^"“”'«»\n]{3,180})\1/g,
    (m, quote: string, title: string) => {
      if (
        !directKnownFile(title, knownFiles) &&
        !fuzzyKnownFile(title, knownFiles).file
      ) {
        return m;
      }
      return `${quote}${placeholder(title, firstPage)}${quote}`;
    },
  );
  // Page references (`p. 4`, `pp. 2–6`): each becomes a page-specific link.
  out = out.replace(PAGE_REF_RE, (m, pageRaw: string) => {
    const page = validPage(pageRaw);
    return page ? placeholder(m, page) : m;
  });
  return out.replace(/\u0000L(\d+)\u0000/g, (_m, idx: string) => generated[Number(idx)] ?? "");
}

/**
 * Turn citation markers outside fenced / inline code into markdown links that
 * `renderMarkdownLink` recognizes and opens in the document viewer at the
 * cited page. Already-generated links are stashed so later patterns never
 * rewrite inside them.
 */
export function formatDatasetCitations(
  text: string,
  knownFiles: KnownDatasetFileInput[] = [],
): string {
  if (!text) return text;
  const uniqueKnown: NormalizedKnownFile[] = [];
  const seenKnown = new Set<string>();
  for (const input of knownFiles) {
    const file = normalizeKnownFile(input);
    if (!file) continue;
    const key = `${file.path}\u0000${file.documentId || ""}\u0000${file.datasetId || ""}`;
    if (seenKnown.has(key)) continue;
    seenKnown.add(key);
    uniqueKnown.push(file);
  }
  const parts = text.split(CODE_FENCE_RE);
  const stashed: string[] = [];
  const stashRaw = (markdown: string): string => {
    const token = `\u0000CIT${stashed.length}\u0000`;
    stashed.push(markdown);
    return token;
  };
  const stashLink = (label: string, file: NormalizedKnownFile, page: number): string =>
    stashRaw(markdownLink(label, file, page));

  for (let i = 0; i < parts.length; i += 2) {
    let chunk = parts[i];

    // 0. Existing markdown links/images/autolinks are user/assistant content:
    // stash them untouched so citation rewriting cannot nest links or rewrite
    // a file name inside an href/label.
    chunk = chunk.replace(
      /!?\[[^\]\n]*\]\([^)\n]*(?:\s+"[^"]*")?\)|<https?:\/\/[^>\s]+>/g,
      (markdown) => stashRaw(markdown),
    );

    // 1. Standard explicit markers `[full document path, p. N]` (keep the
    //    single pill). The bracketed text may be a natural title rather than
    //    the real file name (`[Soluzione e Costi, p. 2]`): resolve it against
    //    the files seen in the conversation's tool outputs so the viewer can
    //    open the right document, while keeping the visible label untouched.
    chunk = chunk.replace(
      BRACKET_CITATION_RE,
      (match, filename: string, page: string) => {
        const n = validPage(page);
        if (!n) return match;
        const target = resolveKnownFile(filename, uniqueKnown);
        if (!target) return match;
        return stashLink(`${filename.trim()}, p. ${n}`, target, n);
      },
    );

    // 2. Any bracket citation containing a filename/title and page refs:
    //    `[GUIDA.pdf, capitoli 2–5, p. 4 e p. 8]`, `[Title, pp. 2–6]`, ...
    chunk = chunk.replace(
      /(?<!!)\[([^\[\]\n]{1,500})\](?!\()/g,
      (match, content: string) => {
        if (!findPageRefs(content).length) return match;
        const direct = directKnownFile(content, uniqueKnown);
        const extMatch = content.match(
          new RegExp(`([^,;\\[\\]\\n]{1,280}?\\.${FILE_EXT})`, "i"),
        );
        const extRef = extMatch ? extMatch[1].trim() : "";
        const file =
          direct ||
          (extRef ? resolveKnownFile(extRef, uniqueKnown) : null) ||
          fuzzyKnownFile(content, uniqueKnown).file;
        if (!file) return match;
        return stashRaw(linkCitationContent(content, file));
      },
    );
    // 2. Italic/bold filenames followed by a parenthetical page.
    for (const re of EMPHASIS_PAREN_RES) {
      chunk = chunk.replace(
        re,
        (match, _marker: string, filename: string, between: string, page: string) => {
          const n = validPage(page);
          if (!n) return match;
          const suffix = between.replace(/\s+/g, " ").replace(/\s+$/, "");
          const file = resolveKnownFile(filename, uniqueKnown);
          if (!file) return match;
          return stashLink(`${filename}${suffix} (p. ${n})`, file, n);
        },
      );
    }
    // 3. Italic/bold filenames with inline page (`*file.pdf*, p. 4`).
    for (const re of EMPHASIS_INLINE_RES) {
      chunk = chunk.replace(
        re,
        (match, _marker: string, filename: string, between: string, page: string) => {
          const n = validPage(page);
          if (!n) return match;
          const suffix = between.replace(/\s+/g, " ").replace(/\s+$/, "");
          const file = resolveKnownFile(filename, uniqueKnown);
          if (!file) return match;
          return stashLink(`${filename}${suffix} p. ${n}`, file, n);
        },
      );
    }
    // 4. Plain filenames followed by a parenthetical page.
    chunk = chunk.replace(
      PLAIN_PAREN_CITATION_RE,
      (match, prefix: string, filename: string, between: string, page: string) => {
        const n = validPage(page);
        if (!n) return match;
        const suffix = between.replace(/\s+/g, " ").replace(/\s+$/, "");
        const file = resolveKnownFile(filename, uniqueKnown);
        if (!file) return match;
        return `${prefix}${stashLink(`${filename}${suffix} (p. ${n})`, file, n)}`;
      },
    );
    // 5. Plain filename + inline page (`file.pdf, p. 4`).
    chunk = chunk.replace(
      PLAIN_INLINE_CITATION_RE,
      (match, prefix: string, filename: string, _between: string, page: string) => {
        const n = validPage(page);
        if (!n) return match;
        const file = resolveKnownFile(filename, uniqueKnown);
        if (!file) return match;
        return `${prefix}${stashLink(`${filename}, p. ${n}`, file, n)}`;
      },
    );

    // 6. `Fonte: ...` / `Riferimenti: ...` blocks, including fuzzy human titles
    //    like `*Fonte: "AION On-Premise – Soluzione e Costi" (ottobre 2026), pp. 2–6.*`
    if (uniqueKnown.length > 0 && findPageRefs(chunk).length > 0) {
      chunk = chunk.replace(
        SOURCE_EMPHASIS_RE,
        (match, _marker: string, body: string) => {
          const linked = linkSourceText(body, uniqueKnown);
          return linked ? stashRaw(linked) : match;
        },
      );
      chunk = chunk.replace(
        SOURCE_PLAIN_RE,
        (match, lead: string, body: string) => {
          const linked = linkSourceText(body, uniqueKnown);
          return linked ? `${lead}${stashRaw(linked)}` : match;
        },
      );
      // Known filename mentioned outside brackets followed by page refs on
      // the same line: link the filename to the first referenced page.
      const mentionTargets = new Map<string, NormalizedKnownFile>();
      for (const file of uniqueKnown) {
        mentionTargets.set(file.path, file);
        const sameName = uniqueKnown.filter(
          (f) => f.filename.toLowerCase() === file.filename.toLowerCase(),
        );
        if (sameName.length === 1) mentionTargets.set(file.filename, file);
      }
      for (const [mention, file] of Array.from(mentionTargets.entries()).sort(
        (a, b) => b[0].length - a[0].length,
      )) {
        const escaped = mention.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
        const re = new RegExp(escaped, "gi");
        chunk = chunk.replace(re, (m, offset: number) => {
          const rest = chunk.slice(offset + m.length, offset + m.length + 220);
          const firstRef = findPageRefs(rest)[0];
          if (!firstRef) return m;
          return stashRaw(markdownLink(m, file, firstRef.page));
        });
      }
    }

    parts[i] = chunk;
  }

  let out = parts.join("");
  // Stashed content can contain older stash tokens (e.g. an existing link
  // inside a "Fonte:" line is stashed first, then the rewritten source line
  // wraps it in another stash token): restore repeatedly until stable.
  for (let pass = 0; pass < 16; pass += 1) {
    const next = out.replace(
      /\u0000CIT(\d+)\u0000/g,
      (_m, idx: string) => stashed[Number(idx)] ?? "",
    );
    if (next === out) break;
    out = next;
  }
  return out;
}
