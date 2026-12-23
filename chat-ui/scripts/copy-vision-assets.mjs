/**
 * Copies the MediaPipe runtime from node_modules into `public/vision/vendor/`,
 * so the /device page serves it from our own origin instead of a CDN. Runs
 * before `dev` and `build`; the copies are not committed.
 */

import { copyFileSync, mkdirSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const packageDir = dirname(createRequire(import.meta.url).resolve("@mediapipe/tasks-vision"));
const out = join(root, "public", "vision", "vendor");

mkdirSync(out, { recursive: true });
copyFileSync(join(packageDir, "vision_bundle.cjs"), join(out, "vision_bundle.js"));
for (const variant of ["internal", "nosimd_internal"]) {
  for (const extension of ["js", "wasm"]) {
    const file = `vision_wasm_${variant}.${extension}`;
    copyFileSync(join(packageDir, "wasm", file), join(out, file));
  }
}
