/**
 * When is a camera picture worth taking? A camera that was just opened delivers
 * black or dim frames until its exposure settles (seen on phones), so the Node
 * waits a little, and keeps waiting while the picture is uniformly black.
 *
 * The rule is a pure function and the loop takes its camera and clock from the
 * caller, so both run under `node --test`. Used by `browser-media.ts`.
 */

/** Luminance of a picture, 0 (black) to 255. */
export type FrameStats = { mean: number; max: number };

/** A freshly opened camera gets this long to adjust exposure and focus. */
export const SETTLE_MS = 700;
/** Longest wait for a black picture to become something else. */
export const BLACK_WAIT_MS = 2_000;
/** Below both limits nothing can be made out: not just a dark scene with a light in it. */
const BLACK_MEAN = 6;
const BLACK_MAX = 40;

export function isBlack({ mean, max }: FrameStats): boolean {
  return mean < BLACK_MEAN && max < BLACK_MAX;
}

/**
 * `wait` for another frame, `take` the picture, or `take_black`: still black at
 * the limit (covered lens, dark room), so it is sent and said to be black.
 * `openForMs` counts from the first moving frame, `waitedMs` from the request.
 */
export function exposureStep(black: boolean, openForMs: number, waitedMs: number): "wait" | "take" | "take_black" {
  if (black) return waitedMs < BLACK_WAIT_MS ? "wait" : "take_black";
  // A camera that has been open for a while (station mode) is taken at once.
  return openForMs < SETTLE_MS ? "wait" : "take";
}

/** Waits for the right moment. `measure` reads the current frame, `nextFrame` waits for a new one. */
export async function awaitExposure(camera: {
  measure(): FrameStats;
  nextFrame(): Promise<void>;
  openedAt: number;
  now?: () => number;
}): Promise<{ black: boolean }> {
  const now = camera.now ?? Date.now;
  const asked = now();
  for (;;) {
    const step = exposureStep(isBlack(camera.measure()), now() - camera.openedAt, now() - asked);
    if (step !== "wait") return { black: step === "take_black" };
    await camera.nextFrame();
  }
}

/** Luminance statistics of RGBA pixels (a small copy of the frame is enough). */
export function frameStats(rgba: Uint8ClampedArray): FrameStats {
  let sum = 0;
  let max = 0;
  for (let i = 0; i < rgba.length; i += 4) {
    const luminance = 0.299 * rgba[i] + 0.587 * rgba[i + 1] + 0.114 * rgba[i + 2];
    sum += luminance;
    if (luminance > max) max = luminance;
  }
  return { mean: rgba.length ? sum / (rgba.length / 4) : 0, max };
}
