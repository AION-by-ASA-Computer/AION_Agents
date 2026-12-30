/** Regression tests for markdown-link preservation during citation rewriting. */
import assert from "node:assert/strict";
import { test } from "node:test";

import {
  datasetCitationHref,
  formatDatasetCitations,
  parseDatasetCitationHref,
} from "./datasetCitations.ts";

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


test("fuzzy bracket title links to the real known file name", () => {
  const real = "AION-On-Premise-Soluzione-e-Costi-Ottobre-2026-2.pdf";
  const input = "Vedi ([Soluzione e Costi, p. 2]) per i dettagli.";
  const out = formatDatasetCitations(input, [real]);
  const match = out.match(/\[([^\]]+)\]\(([^)]+)\)/);
  assert.ok(match, out);
  assert.equal(match[1], "Soluzione e Costi, p. 2");
  assert.deepEqual(parseDatasetCitationHref(match[2]), {
    filename: real,
    page: 2,
    folderPath: "",
  });
});

test("exact bracket file name keeps its own target", () => {
  const real = "AION-On-Premise-Soluzione-e-Costi-Ottobre-2026-2.pdf";
  const out = formatDatasetCitations(`[${real}, p. 3]`, ["other.pdf", real]);
  const match = out.match(/\[([^\]]+)\]\(([^)]+)\)/);
  assert.ok(match, out);
  assert.deepEqual(parseDatasetCitationHref(match[2]), {
    filename: real,
    page: 3,
    folderPath: "",
  });
});


test("full path citation keeps folder and document metadata", () => {
  const file = {
    path: "HR/Policy/manuale.pdf",
    filename: "manuale.pdf",
    folderPath: "HR/Policy",
    documentId: "doc-1",
    datasetId: "ds-1",
  };
  const out = formatDatasetCitations("[HR/Policy/manuale.pdf, p. 3]", [file]);
  const match = out.match(/\[([^\]]+)\]\(([^)]+)\)/);
  assert.ok(match, out);
  assert.equal(match[1], "HR/Policy/manuale.pdf, p. 3");
  assert.deepEqual(parseDatasetCitationHref(match[2]), {
    filename: "manuale.pdf",
    page: 3,
    folderPath: "HR/Policy",
    documentId: "doc-1",
    datasetId: "ds-1",
  });
});

test("similar versioned files resolve the version named in the citation", () => {
  const files = [
    {
      path: "docs/Soluzione e Costi Rev 1.pdf",
      documentId: "doc-rev1",
      datasetId: "ds-1",
    },
    {
      path: "docs/Soluzione e Costi Rev 2.pdf",
      documentId: "doc-rev2",
      datasetId: "ds-1",
    },
  ];
  const out = formatDatasetCitations("[Soluzione e Costi Rev 2, p. 5]", files);
  const match = out.match(/\[([^\]]+)\]\(([^)]+)\)/);
  assert.ok(match, out);
  assert.equal(match[1], "Soluzione e Costi Rev 2, p. 5");
  assert.deepEqual(parseDatasetCitationHref(match[2]), {
    filename: "Soluzione e Costi Rev 2.pdf",
    page: 5,
    folderPath: "docs",
    documentId: "doc-rev2",
    datasetId: "ds-1",
  });
});

test("ambiguous fuzzy title is not linked to a guessed file", () => {
  const files = [
    { path: "docs/Soluzione e Costi Rev 1.pdf", documentId: "doc-rev1" },
    { path: "docs/Soluzione e Costi Rev 2.pdf", documentId: "doc-rev2" },
  ];
  const out = formatDatasetCitations("[Soluzione e Costi, p. 5]", files);
  assert.equal(out.includes("#aion-cite-"), false, out);
});

test("legacy href with a full path splits folder and file name", () => {
  const href = datasetCitationHref("HR/Policy/manuale.pdf", 2);
  assert.deepEqual(parseDatasetCitationHref(href), {
    filename: "manuale.pdf",
    page: 2,
    folderPath: "HR/Policy",
  });
});

test("a bare name matching no known file does not pin the dataset root", () => {
  // The document may sit in a folder: the viewer must search all of them.
  const out = formatDatasetCitations("[policy.pdf, p. 2]", []);
  const match = out.match(/\[([^\]]+)\]\(([^)]+)\)/);
  assert.ok(match, out);
  assert.deepEqual(parseDatasetCitationHref(match[2]), { filename: "policy.pdf", page: 2 });
});
