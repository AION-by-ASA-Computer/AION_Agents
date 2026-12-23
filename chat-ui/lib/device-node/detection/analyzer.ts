/**
 * Turns per-frame detector results into events. ADL requires edges only, with
 * hysteresis: "entered" after 3 positives in the last 5 detections, "left" after
 * 5 s without a positive. Pure logic, fed by the detection controller.
 */

export const ENTER_POSITIVES = 3;
export const ENTER_WINDOW = 5;
export const LEAVE_AFTER_MS = 5_000;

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

  /** True while the last few samples could still add up to an entry. */
  get pending(): boolean {
    return this.window.some(Boolean);
  }
}

export type FrameResult = {
  /** Share of pixels that changed since the previous frame, 0..1. */
  score: number;
  moving: boolean;
  /** `null` when the person detector did not run on this frame. */
  persons: { count: number; confidence: number } | null;
};

export type DetectionEvent = {
  name: "vision.motion" | "vision.person_entered" | "vision.person_left";
  data: Record<string, unknown>;
};

export class Analyzer {
  private motion = new EdgeDetector();
  private person = new EdgeDetector();
  private framesSinceMotion = ENTER_WINDOW;
  private lastSeen = { count: 0, confidence: 0 };

  get personPresent(): boolean {
    return this.person.present;
  }

  get motionPresent(): boolean {
    return this.motion.present;
  }

  /**
   * Whether the worker must run the detector even on a still frame: somebody who
   * stops moving has to be confirmed (and must not count as gone).
   */
  get forceDetect(): boolean {
    return this.person.present || this.person.pending || this.framesSinceMotion < ENTER_WINDOW;
  }

  push(result: FrameResult, now: number): DetectionEvent[] {
    const events: DetectionEvent[] = [];
    this.framesSinceMotion = result.moving ? 0 : this.framesSinceMotion + 1;

    const motion = this.motion.push(result.moving, now);
    if (motion) {
      events.push({
        name: "vision.motion",
        data: { state: motion === "enter" ? "started" : "ended", score: Number(result.score.toFixed(3)) },
      });
    }

    const positive = !!result.persons && result.persons.count > 0;
    if (positive) this.lastSeen = result.persons!;
    const person = this.person.push(positive, now);
    if (person === "enter") {
      events.push({ name: "vision.person_entered", data: { ...this.lastSeen } });
    } else if (person === "leave") {
      events.push({ name: "vision.person_left", data: { count: 0, confidence: this.lastSeen.confidence } });
    }
    return events;
  }
}
