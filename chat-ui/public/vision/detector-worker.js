/*
 * Person detection worker of the /device page (station mode).
 *
 * Two stages: cheap frame differencing on every frame, then MediaPipe's object
 * detector (EfficientDet-Lite0, "person" only) when something moved or when the
 * page asks to keep confirming somebody. Frames arrive as ImageBitmaps, are
 * closed right after use and never leave the phone.
 *
 * Plain classic script (not bundled): MediaPipe loads its WASM with
 * importScripts, which module workers do not have.
 */
"use strict";

const DIFF_WIDTH = 64;
const DIFF_HEIGHT = 48;
/** A pixel "changed" when its grey level moved by more than this (0..255): above sensor noise. */
const PIXEL_DELTA = 25;
/** Share of changed pixels that counts as motion. */
const MOTION_SHARE = 0.02;
const MIN_CONFIDENCE = 0.5;

/** Share of pixels that differ between two RGBA buffers of the same size. */
function motionScore(previous, current) {
  let changed = 0;
  for (let i = 0; i < current.length; i += 4) {
    const grey = current[i] * 0.299 + current[i + 1] * 0.587 + current[i + 2] * 0.114;
    const before = previous[i] * 0.299 + previous[i + 1] * 0.587 + previous[i + 2] * 0.114;
    if (Math.abs(grey - before) > PIXEL_DELTA) changed++;
  }
  return changed / (current.length / 4);
}

// The detector library must not reach any other origin (no telemetry, no CDN fallback).
function sameOriginOnly(url) {
  if (new URL(url, self.location.href).origin !== self.location.origin) {
    throw new Error("cross-origin request blocked");
  }
}
const nativeFetch = self.fetch && self.fetch.bind(self);
self.fetch = (input, init) => {
  try {
    sameOriginOnly(typeof input === "string" ? input : (input.url ?? String(input)));
  } catch (error) {
    return Promise.reject(error);
  }
  return nativeFetch(input, init);
};
if (self.XMLHttpRequest) {
  const open = self.XMLHttpRequest.prototype.open;
  self.XMLHttpRequest.prototype.open = function (method, url, ...rest) {
    sameOriginOnly(url);
    return open.call(this, method, url, ...rest);
  };
}

let detector = null;
let previous = null;
let canvas = null;

async function init() {
  // The bundle is CommonJS: give it somewhere to put its exports.
  self.exports = {};
  // Copied with a .js name: importScripts refuses the MIME type servers give .cjs files.
  self.importScripts("/vision/vendor/vision_bundle.js");
  const { FilesetResolver, ObjectDetector } = self.exports;
  const fileset = await FilesetResolver.forVisionTasks("/vision/vendor");
  detector = await ObjectDetector.createFromOptions(fileset, {
    baseOptions: { modelAssetPath: "/vision/models/efficientdet_lite0.tflite", delegate: "CPU" },
    runningMode: "IMAGE",
    scoreThreshold: MIN_CONFIDENCE,
    categoryAllowlist: ["person"],
  });
}

function analyse(bitmap, forceDetect) {
  canvas ??= new OffscreenCanvas(DIFF_WIDTH, DIFF_HEIGHT);
  const context = canvas.getContext("2d", { willReadFrequently: true });
  context.drawImage(bitmap, 0, 0, DIFF_WIDTH, DIFF_HEIGHT);
  const current = context.getImageData(0, 0, DIFF_WIDTH, DIFF_HEIGHT).data;
  const score = previous ? motionScore(previous, current) : 0;
  previous = current;
  const moving = score > MOTION_SHARE;

  let persons = null;
  if (moving || forceDetect) {
    const found = detector.detect(bitmap).detections;
    const confidence = found.reduce((best, d) => Math.max(best, d.categories[0]?.score ?? 0), 0);
    persons = { count: found.length, confidence: Number(confidence.toFixed(3)) };
  }
  return { type: "result", score, moving, persons };
}

self.onmessage = async (event) => {
  const message = event.data;
  try {
    if (message.type === "init") {
      await init();
      self.postMessage({ type: "ready" });
    } else if (message.type === "frame") {
      try {
        self.postMessage(analyse(message.bitmap, message.forceDetect));
      } finally {
        message.bitmap.close();
      }
    }
  } catch {
    self.postMessage({ type: "error" });
  }
};
