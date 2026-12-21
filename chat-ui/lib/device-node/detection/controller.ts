/**
 * Drives person detection while station mode watches: grabs a small frame twice
 * a second, hands it to the worker and turns the answers into events. The
 * worker, the WASM runtime and the model are only loaded once this starts.
 */

import type { DetectorFactory } from "../media.ts";
import { Analyzer, type FrameResult } from "./analyzer.ts";

const FRAME_INTERVAL_MS = 500;
const FRAME_WIDTH = 320;
/** Served from our own origin (`public/vision/`), never a CDN. */
export const WORKER_URL = "/vision/detector-worker.js";

export const browserDetector: DetectorFactory = (camera, { onEvent, onStatus, onPresence }) => {
  onStatus("loading");
  const worker = new Worker(WORKER_URL);
  const analyzer = new Analyzer();
  let timer: ReturnType<typeof setTimeout> | null = null;
  let stopped = false;

  const next = () => {
    if (stopped) return;
    timer = setTimeout(async () => {
      try {
        const bitmap = await camera.frame(FRAME_WIDTH);
        if (stopped) return bitmap.close();
        worker.postMessage({ type: "frame", bitmap, forceDetect: analyzer.forceDetect }, [bitmap]);
      } catch {
        next();
      }
    }, FRAME_INTERVAL_MS);
  };

  const fail = () => {
    if (stopped) return;
    worker.terminate();
    stopped = true;
    onStatus("failed");
    onPresence(false, false);
  };

  worker.onerror = fail;
  worker.onmessage = (event: MessageEvent) => {
    if (stopped) return;
    const message = event.data as { type: "ready" } | { type: "error" } | ({ type: "result" } & FrameResult);
    if (message.type === "error") return fail();
    if (message.type === "ready") {
      onStatus("running");
    } else {
      for (const detected of analyzer.push(message, Date.now())) onEvent(detected.name, detected.data);
      onPresence(analyzer.personPresent, analyzer.motionPresent);
    }
    next();
  };
  worker.postMessage({ type: "init" });

  return {
    stop() {
      stopped = true;
      if (timer) clearTimeout(timer);
      worker.terminate();
    },
  };
};
