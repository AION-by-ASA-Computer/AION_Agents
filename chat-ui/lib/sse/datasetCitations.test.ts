/** Regression tests for markdown-link preservation during citation rewriting. */
import assert from "node:assert/strict";
import { test } from "node:test";

import { formatDatasetCitations } from "./datasetCitations.ts";

test("existing markdown links are left untouched", () => {
  const input =
    "Vedi [documentazione](https://example.com/docs) e [file.pdf, p. 3].";
  const out = formatDatasetCitations(input, ["file.pdf"]);
  assert.ok(out.includes("[documentazione](https://example.com/docs)"));
  assert.ok(out.includes("#aion-cite-"));
  assert.ok(out.includes("file.pdf, p. 3"));
});

test("citation lookalikes inside markdown link labels/urls are not rewritten", () => {
  const input =
    "Guarda [report.pdf, p. 4](https://example.com/report.pdf, p. 4) ora.";
  const out = formatDatasetCitations(input, ["report.pdf"]);
  assert.ok(
    out.includes("[report.pdf, p. 4](https://example.com/report.pdf, p. 4)"),
  );
  assert.ok(!out.includes("#aion-cite-"));
});


test("Fonte line containing an existing markdown link does not leak CIT tokens", () => {
  const input =
    "Fonte: manuale.pdf [documentazione](https://example.com/docs)  (p. 2)";
  const out = formatDatasetCitations(input, ["manuale.pdf"]);
  assert.ok(!out.includes("CIT"), out);
  assert.ok(out.includes("[documentazione](https://example.com/docs)"), out);
  assert.ok(out.includes("#aion-cite-"), out);
});
