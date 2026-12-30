/**
 * Highlight helpers shared by the dataset document viewer (PDF text layer and
 * extracted-page fallback). The passage returned by `dataset_search` is the
 * most relevant chunk; we mark its meaningful words on the cited page without
 * requiring a full-text search index in the browser.
 */

const WORD_RE = /[\p{L}\p{N}]{4,}/gu;

// Very common Italian/English stopwords: highlighting them would cover almost
// every line of the page and hide the actual relevant passage.
const STOPWORDS = new Set([
  "alla", "alle", "allo", "anche", "avere", "come", "con", "dalla", "dalle",
  "dallo", "degli", "della", "delle", "dello", "dopo", "dove", "essere",
  "hanno", "nella", "nelle", "nello", "ogni", "perché", "perche", "possono",
  "prima", "quale", "quali", "quando", "questa", "queste", "questi", "questo",
  "senza", "sulla", "sulle", "sullo", "tutto", "tutti", "verso",
  "about", "also", "been", "from", "have", "into", "more", "only", "other",
  "over", "that", "their", "there", "these", "they", "this", "those", "through",
  "under", "were", "what", "when", "where", "which", "with", "would",
]);

export function sanitizeHighlightSource(text?: string | null): string {
  return String(text || "")
    .replace(/<\/?untrusted_document_content[^>]*>/gi, "")
    .trim();
}

/** Distinct meaningful words (lowercase) to mark on the page. */
export function extractHighlightTerms(text?: string | null, max = 48): string[] {
  const source = sanitizeHighlightSource(text);
  if (!source) return [];
  const terms: string[] = [];
  const seen = new Set<string>();
  for (const match of source.matchAll(WORD_RE)) {
    const word = match[0].toLowerCase();
    if (word.length < 4 || STOPWORDS.has(word) || seen.has(word)) continue;
    seen.add(word);
    terms.push(word);
    if (terms.length >= max) break;
  }
  return terms;
}

function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/** Compiled case-insensitive regex (longest terms first), or null if empty. */
export function buildHighlightRegex(terms: string[]): RegExp | null {
  const clean = terms.filter(Boolean).sort((a, b) => b.length - a.length);
  if (!clean.length) return null;
  return new RegExp(`(${clean.map(escapeRegExp).join("|")})`, "gi");
}

export function escapeHtml(value: string): string {
  return value
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

/**
 * HTML string with `<mark>` around highlighted terms, safe for react-pdf's
 * `customTextRenderer` (it sanitizes attributes and strips event handlers).
 */
export function highlightHtml(value: string, regex: RegExp | null): string {
  if (!regex) return escapeHtml(value);
  regex.lastIndex = 0;
  let out = "";
  let last = 0;
  for (const match of value.matchAll(regex)) {
    const idx = match.index ?? 0;
    out += escapeHtml(value.slice(last, idx));
    out += `<mark style="background: rgba(250, 204, 21, 0.65); color: inherit; border-radius: 2px; padding: 0 1px;">${escapeHtml(match[0])}</mark>`;
    last = idx + match[0].length;
  }
  out += escapeHtml(value.slice(last));
  return out;
}

/** Split plain text into plain/highlighted parts for React rendering. */
export function splitHighlightParts(
  value: string,
  regex: RegExp | null,
): { text: string; match: boolean }[] {
  if (!value) return [];
  if (!regex) return [{ text: value, match: false }];
  regex.lastIndex = 0;
  const parts: { text: string; match: boolean }[] = [];
  let last = 0;
  for (const match of value.matchAll(regex)) {
    const idx = match.index ?? 0;
    if (idx > last) parts.push({ text: value.slice(last, idx), match: false });
    parts.push({ text: match[0], match: true });
    last = idx + match[0].length;
  }
  if (last < value.length) parts.push({ text: value.slice(last), match: false });
  return parts;
}
