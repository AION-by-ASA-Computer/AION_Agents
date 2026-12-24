/**
 * Regression tests for the "access revoked" overlay shown on every new chat.
 * Run with `npm test` (Node's built-in runner, no extra dependency).
 */
import assert from "node:assert/strict";
import { test } from "node:test";

import { notFoundRetryDelayMs, resolveEventsNotFound } from "./events-not-found.ts";

/** Fake answer of `GET /chat-ui/conversations/{id}`. */
const answer = (status: number, body: unknown = {}) => async () => ({
  status,
  json: async () => body,
});

// A chat that has no row yet must stay usable: this is the bug that shipped.
test("new chat is not reported as revoked", async () => {
  assert.equal(await resolveEventsNotFound(answer(200, { is_new: true })), "not_created");
});

// A real denial must still show the overlay.
test("unreadable chat is reported as revoked", async () => {
  assert.equal(await resolveEventsNotFound(answer(404)), "revoked");
});

// Created between the two requests: reconnect.
test("existing readable chat is retried", async () => {
  assert.equal(await resolveEventsNotFound(answer(200, { id: "c1" })), "retry");
});

// Temporary failures must never lock the user out of the chat.
test("server and network errors are retried", async () => {
  assert.equal(await resolveEventsNotFound(answer(500)), "retry");
  assert.equal(await resolveEventsNotFound(answer(401)), "retry");
  assert.equal(
    await resolveEventsNotFound(async () => {
      throw new Error("offline");
    }),
    "retry",
  );
});

// The wait for the first message backs off and is capped.
test("retry delay grows up to the cap", () => {
  assert.deepEqual([0, 1, 2, 9].map(notFoundRetryDelayMs), [1500, 3000, 6000, 6000]);
});
