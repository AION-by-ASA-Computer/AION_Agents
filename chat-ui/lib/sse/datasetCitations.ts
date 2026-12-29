/**
 * Stable dataset citation links: the model is instructed to cite
 * `[file name, p. N]` (PLAN_datasets.md §14.5), but real models also produce
 * variants such as `[GUIDA.pdf, capitoli 2–5, p. 4 e p. 8]`,
 * `*file.pdf*, cap. 2 (p. 4)` or `*Fonte: "Title" (date), pp. 2–6.*`.
 *
 * Assistant markdown turns all these markers into clickable links carrying
 * the file name and page; `ChatWorkspace` opens the right-dock document viewer
 * at that exact page with the cited passage highlighted. Known file names
 * collected from the message's dataset tool outputs let us resolve fuzzy
 * human titles like `"AION On-Premise – Soluzione e Costi"` too.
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

/** `[file name, p. N]` outside code; a file name may contain commas / spaces. */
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

export type DatasetCitationTarget = { filename: string; page: number };

function encodeTarget(target: DatasetCitationTarget): string {
  const json = JSON.stringify({ f: target.filename, p: target.page });
  return encodeURIComponent(json).replace(
    /[()'*!]/g,
    (c) => `%${c.charCodeAt(0).toString(16).toUpperCase()}`,
  );
}

/** Encode a citation target into the synthetic href `#aion-cite-…`. */
export function datasetCitationHref(filename: string, page: number): string {
  return `${DATASET_CITATION_PREFIX}${encodeTarget({ filename, page })}`;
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
    const decoded = JSON.parse(json) as { f?: unknown; p?: unknown };
    if (typeof decoded.f !== "string" || !decoded.f.trim()) return null;
    const page = Number(decoded.p);
    return { filename: decoded.f, page: Number.isFinite(page) && page > 0 ? page : 1 };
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

function fileNameTokens(name: string): string[] {
  const stem = name.replace(/\.[^.]+$/, "");
  return Array.from(
    new Set(
      stem
        .toLowerCase()
        .normalize("NFD")
        .replace(/[\u0300-\u036f]/g, "")
        .split(/[^a-z0-9]+/)
        .filter((t) => t.length >= 2),
    ),
  );
}

/** Best matching known dataset filename for a human title / citation text. */
export function bestKnownFileMatch(text: string, knownFiles: string[]): string | null {
  if (!text.trim() || !knownFiles.length) return null;
  const words = new Set(
    text
      .toLowerCase()
      .normalize("NFD")
      .replace(/[\u0300-\u036f]/g, "")
      .split(/[^a-z0-9]+/)
      .filter((t) => t.length >= 2),
  );
  let best: { file: string; score: number } | null = null;
  for (const file of knownFiles) {
    const tokens = fileNameTokens(file);
    if (tokens.length === 0) continue;
    const overlap = tokens.filter((t) => words.has(t)).length;
    const coverage = overlap / tokens.length;
    // Require meaningful overlap: titles often omit a date suffix or an ID.
    if (overlap < 2 || coverage < 0.5) continue;
    const score = coverage * 10 + overlap;
    if (!best || score > best.score) best = { file, score };
  }
  return best?.file || null;
}

function markdownLink(label: string, filename: string, page: number): string {
  return `[${label}](${datasetCitationHref(filename, page)})`;
}

/** Rewrite one bracket/tool citation containing a filename and page references. */
function linkCitationContent(
  content: string,
  filename: string,
  knownFiles: string[],
): string {
  const refs = findPageRefs(content);
  if (refs.length === 0) return markdownLink(content, filename, 1);
  const lower = content.toLowerCase();
  const fnameIdx = lower.indexOf(filename.toLowerCase());
  if (fnameIdx < 0) {
    // Fuzzy title only (e.g. `[Title, pp. 2–6]`): one link to the first page.
    return markdownLink(content, filename, refs[0].page);
  }
  const edits: { start: number; end: number; repl: string }[] = [];
  edits.push({
    start: fnameIdx,
    end: fnameIdx + filename.length,
    repl: markdownLink(filename, filename, refs[0].page),
  });
  for (const ref of refs) {
    edits.push({
      start: ref.start,
      end: ref.end,
      repl: markdownLink(ref.label, filename, ref.page),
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
  void knownFiles;
  return out;
}

/** Process a `Fonte: ...` / `Riferimenti: ...` line using known files. */
function linkSourceText(body: string, knownFiles: string[]): string | null {
  const refs = findPageRefs(body);
  const matched = bestKnownFileMatch(body, knownFiles);
  if (!matched) return null;
  const firstPage = refs[0]?.page ?? 1;
  const generated: string[] = [];
  const placeholder = (label: string, page: number): string => {
    const token = `\u0000L${generated.length}\u0000`;
    generated.push(markdownLink(label, matched, page));
    return token;
  };
  let out = body;
  const direct = knownFiles
    .slice()
    .sort((a, b) => b.length - a.length)
    .find((f) => out.toLowerCase().includes(f.toLowerCase()));
  if (direct) {
    const idx = out.toLowerCase().indexOf(direct.toLowerCase());
    out =
      out.slice(0, idx) +
      placeholder(out.slice(idx, idx + direct.length), firstPage) +
      out.slice(idx + direct.length);
  }
  // Quoted title: clickable to the first referenced page.
  out = out.replace(
    /(["“”'«»])([^"“”'«»\n]{3,180})\1/g,
    (m, quote: string, title: string) => {
      if (!bestKnownFileMatch(title, knownFiles)) return m;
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
  knownFiles: string[] = [],
): string {
  if (!text) return text;
  const uniqueKnown = Array.from(new Set(knownFiles.filter(Boolean)));
  const parts = text.split(CODE_FENCE_RE);
  const stashed: string[] = [];
  const stashRaw = (markdown: string): string => {
    const token = `\u0000CIT${stashed.length}\u0000`;
    stashed.push(markdown);
    return token;
  };
  const stashLink = (label: string, filename: string, page: number): string =>
    stashRaw(markdownLink(label, filename, page));

  for (let i = 0; i < parts.length; i += 2) {
    let chunk = parts[i];

    // 0. Existing markdown links/images/autolinks are user/assistant content:
    // stash them untouched so citation rewriting cannot nest links or rewrite
    // a file name inside an href/label.
    chunk = chunk.replace(
      /!?\[[^\]\n]*\]\([^)\n]*(?:\s+"[^"]*")?\)|<https?:\/\/[^>\s]+>/g,
      (markdown) => stashRaw(markdown),
    );

    // 1. Standard explicit markers `[file, p. N]` (keep the single pill).
    chunk = chunk.replace(
      BRACKET_CITATION_RE,
      (match, filename: string, page: string) => {
        const n = validPage(page);
        if (!n) return match;
        return stashLink(`${filename.trim()}, p. ${n}`, filename, n);
      },
    );

    // 2. Any bracket citation containing a filename/title and page refs:
    //    `[GUIDA.pdf, capitoli 2–5, p. 4 e p. 8]`, `[Title, pp. 2–6]`, ...
    chunk = chunk.replace(
      /(?<!!)\[([^\[\]\n]{1,500})\](?!\()/g,
      (match, content: string) => {
        if (!findPageRefs(content).length) return match;
        const lower = content.toLowerCase();
        const direct = uniqueKnown
          .slice()
          .sort((a, b) => b.length - a.length)
          .find((f) => lower.includes(f.toLowerCase()));
        const extMatch = content.match(
          new RegExp(`([^,;\\[\\]\\n]{1,280}?\\.${FILE_EXT})`, "i"),
        );
        const filename =
          direct ||
          (extMatch ? extMatch[1].trim() : null) ||
          bestKnownFileMatch(content, uniqueKnown);
        if (!filename) return match;
        return stashRaw(linkCitationContent(content, filename, uniqueKnown));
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
          return stashLink(`${filename}${suffix} (p. ${n})`, filename, n);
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
          return stashLink(`${filename}${suffix} p. ${n}`, filename, n);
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
        return `${prefix}${stashLink(`${filename}${suffix} (p. ${n})`, filename, n)}`;
      },
    );
    // 5. Plain filename + inline page (`file.pdf, p. 4`).
    chunk = chunk.replace(
      PLAIN_INLINE_CITATION_RE,
      (match, prefix: string, filename: string, _between: string, page: string) => {
        const n = validPage(page);
        if (!n) return match;
        return `${prefix}${stashLink(`${filename}, p. ${n}`, filename, n)}`;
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
      for (const file of uniqueKnown.slice().sort((a, b) => b.length - a.length)) {
        const escaped = file.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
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
