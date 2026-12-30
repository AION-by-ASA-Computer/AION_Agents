/** Regression tests for preserving "Carica altri" pages across refreshes. */
import assert from "node:assert/strict";
import { test } from "node:test";

import { fetchDocumentPages } from "./datasetPagination.ts";

const makeItems = (count: number) =>
  Array.from({ length: count }, (_, i) => ({ id: `doc-${i}`, name: `file-${i}.txt` }));

test("refresh after Carica altri requests all previously loaded pages", async () => {
  const all = makeItems(450);
  const calls: Array<[number, number]> = [];
  const fetchPage = async (offset: number, limit: number) => {
    calls.push([offset, limit]);
    return { items: all.slice(offset, offset + limit), total: all.length };
  };

  const first = await fetchDocumentPages(fetchPage, { pageSize: 200, maxPageSize: 500 });
  assert.equal(first.items.length, 200);

  // After loadMore the component shows 450 items: a polling refresh must not
  // silently reset the list to the first 200/500.
  calls.length = 0;
  const refreshed = await fetchDocumentPages(fetchPage, {
    pageSize: 200,
    maxPageSize: 500,
    minItems: 450,
  });
  assert.equal(refreshed.items.length, 450);
  assert.equal(refreshed.total, 450);
  assert.deepEqual(calls, [[0, 450]]);

  // Above the API max page size the helper fetches all pages.
  const big = makeItems(750);
  const bigCalls: Array<[number, number]> = [];
  const bigRefreshed = await fetchDocumentPages(
    async (offset, limit) => {
      bigCalls.push([offset, limit]);
      return { items: big.slice(offset, offset + limit), total: big.length };
    },
    { pageSize: 200, maxPageSize: 500, minItems: 750 },
  );
  assert.equal(bigRefreshed.items.length, 750);
  assert.deepEqual(bigCalls, [[0, 500], [500, 250]]);
});
