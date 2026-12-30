import assert from "node:assert/strict";
import { test } from "node:test";

import { nextComposerMultiline } from "./composer-multiline.ts";

const metrics = { scrollHeight: 32, scrollWidth: 100, clientWidth: 120 };

test("short text fits in single-line mode", () => {
  assert.equal(
    nextComposerMultiline({ value: "ciao", wasMultiline: false, ...metrics }),
    false,
  );
});

test("overflowing single-line text switches to multi-line", () => {
  assert.equal(
    nextComposerMultiline({
      value: "Testo lungo più di venti caratteri",
      wasMultiline: false,
      scrollHeight: 32,
      scrollWidth: 300,
      clientWidth: 180,
    }),
    true,
  );
});

test("multi-line stays sticky while non-empty (prevents width oscillation)", () => {
  // The multi-line layout is wider, so the same text now appears to fit on
  // one line: collapsing here would overflow again in the single-line layout.
  assert.equal(
    nextComposerMultiline({
      value: "Testo lungo più di venti caratteri",
      wasMultiline: true,
      scrollHeight: 32,
      scrollWidth: 180,
      clientWidth: 300,
    }),
    true,
  );
});

test("newline expands and clearing the input collapses", () => {
  assert.equal(
    nextComposerMultiline({ value: "ciao\nmondo", wasMultiline: false, ...metrics }),
    true,
  );
  assert.equal(
    nextComposerMultiline({ value: "", wasMultiline: true, ...metrics }),
    false,
  );
});
