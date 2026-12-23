/**
 * Movement in front of the station camera: the difference between two small
 * pictures, turned into "started" and "ended" (ADL asks for edges, with
 * hysteresis). No model runs on the phone; recognising what moved is the work
 * of AION Node. Pure logic.
 */

export const ENTER_POSITIVES = 3;
export const ENTER_WINDOW = 5;
export const LEAVE_AFTER_MS = 5_000;
/** A pixel "changed" when its grey level moved by more than this (0..255): above sensor noise. */
const PIXEL_DELTA = 25;
/** Share of changed pixels that counts as motion. */
export const MOTION_SHARE = 0.02;

/** Share of pixels that differ between two RGBA buffers of the same size. */
export function motionScore(previous: Uint8ClampedArray, current: Uint8ClampedArray): number {
  const grey = (data: Uint8ClampedArray, i: number) => data[i] * 0.299 + data[i + 1] * 0.587 + data[i + 2] * 0.114;
  let changed = 0;
  for (let i = 0; i < current.length; i += 4) {
    if (Math.abs(grey(current, i) - grey(previous, i)) > PIXEL_DELTA) changed++;
  }
  return changed / (current.length / 4);
}

export class EdgeDetector {
  present = false;
  private window: boolean[] = [];
  private lastPositive = 0;

  push(positive: boolean, now: number): "enter" | "leave" | null {
    this.window.push(positive);
    if (this.window.length > ENTER_WINDOW) this.window.shift();
    if (positive) this.lastPositive = now;
    if (!this.present && this.window.filter(Boolean).length >= ENTER_POSITIVES) {
      this.present = true;
      return "enter";
    }
    if (this.present && !positive && now - this.lastPositive >= LEAVE_AFTER_MS) {
      this.present = false;
      this.window = [];
      return "leave";
    }
    return null;
  }
}

export type MotionEvent = { name: "vision.motion"; data: { state: "started" | "ended"; score: number } };

export class MotionAnalyzer {
  private edges = new EdgeDetector();
  private previous: Uint8ClampedArray | null = null;
  /** Whether the last picture differed from the one before: sets the frame rate at once. */
  moving = false;

  get present(): boolean {
    return this.edges.present;
  }

  push(pixels: Uint8ClampedArray, now: number): MotionEvent | null {
    const score = this.previous ? motionScore(this.previous, pixels) : 0;
    this.previous = pixels;
    this.moving = score > MOTION_SHARE;
    const edge = this.edges.push(this.moving, now);
    if (!edge) return null;
    return { name: "vision.motion", data: { state: edge === "enter" ? "started" : "ended", score: Number(score.toFixed(3)) } };
  }
}
