/**
 * Watches for movement while station mode is on: compares a small picture twice
 * a second. Cheap enough for the page itself; the pictures never leave it.
 */

import type { DetectorFactory } from "../media.ts";
import { MotionAnalyzer } from "./motion.ts";

const FRAME_INTERVAL_MS = 500;

export const motionDetector: DetectorFactory = (camera, { onEvent, onPresence }) => {
  const analyzer = new MotionAnalyzer();
  let timer: ReturnType<typeof setTimeout> | null = null;
  let stopped = false;

  const next = () => {
    timer = setTimeout(async () => {
      try {
        const pixels = await camera.pixels();
        if (stopped) return;
        const event = analyzer.push(pixels, Date.now());
        if (event) onEvent(event.name, event.data);
        onPresence(analyzer.present || analyzer.moving);
      } catch {
        // The camera is briefly given to a capture: look again later.
      }
      if (!stopped) next();
    }, FRAME_INTERVAL_MS);
  };
  next();

  return {
    stop() {
      stopped = true;
      if (timer) clearTimeout(timer);
    },
  };
};
