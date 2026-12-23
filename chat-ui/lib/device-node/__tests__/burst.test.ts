// The timing of an observation on a fake clock: spacing, parallel uploads, ways to end.

import assert from "node:assert/strict";
import { test } from "node:test";

import { PARALLEL_UPLOADS, runBurst, type BurstOptions } from "../burst.ts";

function scene(over: Partial<BurstOptions<number, string>> = {}) {
  let clock = 0;
  let shots = 0;
  const stop = new AbortController();
  const cancel = new AbortController();
  const stats = { sent: [] as number[], running: 0, most: 0 };
  const options: BurstOptions<number, string> = {
    seconds: 8,
    count: 9,
    stop: stop.signal,
    cancel: cancel.signal,
    now: () => clock,
    sleep: async (ms) => void (clock += ms),
    // Every picture takes 40 ms to encode.
    grab: async () => {
      clock += 40;
      return shots++;
    },
    upload: async (shot) => {
      stats.most = Math.max(stats.most, ++stats.running);
      await new Promise((r) => setTimeout(r, 2));
      stats.running--;
      stats.sent.push(shot);
      return `m${shot}`;
    },
    ...over,
  };
  return { options, stop, cancel, stats };
}

test("pictures are timed from the start, so encoding does not add up", async () => {
  const { options, stats } = scene();
  const result = await runBurst(options);
  assert.deepEqual(result.frames.map((f) => f.offsetMs), [0, 1000, 2000, 3000, 4000, 5000, 6000, 7000, 8000]);
  assert.deepEqual(result.frames.map((f) => f.sent), ["m0", "m1", "m2", "m3", "m4", "m5", "m6", "m7", "m8"]);
  assert.equal(stats.most, PARALLEL_UPLOADS);
  assert.equal(result.ended, "complete");
});

test("a cancellation stops the uploads that have not started", async () => {
  const { options, cancel, stats } = scene();
  const upload = options.upload;
  options.upload = (shot) => {
    cancel.abort(new Error("cancelled"));
    return upload(shot);
  };
  await assert.rejects(runBurst(options), /cancelled/);
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(stats.sent.length, 1);
});

test("a failed upload fails the observation", async () => {
  const { options } = scene({ upload: async () => Promise.reject(new Error("too big")) });
  await assert.rejects(runBurst(options), /too big/);
});
