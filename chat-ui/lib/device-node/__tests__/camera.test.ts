// The camera rules on their own: when to take the picture, and waits that must end.

import assert from "node:assert/strict";
import { test } from "node:test";

import { bounded } from "../bounded.ts";
import { awaitExposure, BLACK_WAIT_MS, exposureStep, frameStats, isBlack, SETTLE_MS } from "../exposure.ts";

const BLACK = { mean: 0.4, max: 2 };
const LIT = { mean: 90, max: 250 };

/** A synthetic camera whose first `blackFrames` frames are black, one frame every 33 ms of fake time. */
function syntheticCamera(blackFrames: number, openForMs = 0) {
  let frame = 0;
  let clock = 10_000;
  return {
    measure: () => (frame < blackFrames ? BLACK : LIT),
    nextFrame: async () => {
      frame++;
      clock += 33;
    },
    openedAt: clock - openForMs,
    now: () => clock,
    frames: () => frame,
  };
}

test("black is uniformly black, not a dark scene with a light in it", () => {
  assert.ok(isBlack(BLACK));
  assert.ok(!isBlack({ mean: 2, max: 200 }));
  assert.ok(!isBlack({ mean: 30, max: 60 }));
  assert.deepEqual(frameStats(new Uint8ClampedArray([0, 0, 0, 255, 255, 255, 255, 255])), { mean: 127.5, max: 255 });
});

test("the decision waits for exposure, then for a picture, then gives up", () => {
  assert.equal(exposureStep(false, 0, 0), "wait");
  assert.equal(exposureStep(false, SETTLE_MS, 0), "take");
  assert.equal(exposureStep(true, 60_000, 0), "wait");
  assert.equal(exposureStep(true, 60_000, BLACK_WAIT_MS), "take_black");
});

// What a phone does right after opening: black frames first.
test("black first frames are skipped", async () => {
  const camera = syntheticCamera(30);
  assert.deepEqual(await awaitExposure(camera), { black: false });
  assert.equal(camera.frames(), 30, "taken at the first lit frame");
});

// Station mode: the camera is open already, so there is nothing to wait for.
test("an open camera is taken at once", async () => {
  const camera = syntheticCamera(0, 60_000);
  assert.deepEqual(await awaitExposure(camera), { black: false });
  assert.equal(camera.frames(), 0);
});

test("a covered lens is sent as black after the limit", async () => {
  const camera = syntheticCamera(Infinity);
  assert.deepEqual(await awaitExposure(camera), { black: true });
  assert.ok(camera.frames() * 33 >= BLACK_WAIT_MS && camera.frames() * 33 < BLACK_WAIT_MS + 66);
});

test("a wait ends on an answer, a timeout or an abort, and a late result is discarded", async () => {
  assert.equal(await bounded(Promise.resolve(1), 1000), 1);
  const late: number[] = [];
  let answer = (value: number) => void value;
  const slow = new Promise<number>((resolve) => (answer = resolve));
  await assert.rejects(bounded(slow, 5, undefined, (value) => late.push(value)), { name: "TimeoutError" });
  answer(7);
  await slow;
  assert.deepEqual(late, [7]);
  const controller = new AbortController();
  const waiting = bounded(new Promise(() => {}), 60_000, controller.signal);
  controller.abort(new Error("stop"));
  await assert.rejects(waiting, /stop/);
});
