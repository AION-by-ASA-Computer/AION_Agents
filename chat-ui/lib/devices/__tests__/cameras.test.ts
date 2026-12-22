// What allowing a camera to watch changes.

import assert from "node:assert/strict";
import { test } from "node:test";

import type { ChildDevice } from "../api.ts";
import { cameraGrant, canAllowWatching } from "../setup.ts";

const child = (facing: string, over: Partial<ChildDevice> = {}) =>
  ({ id: facing, key: `camera-${facing}`, approval_state: "approved", granted_capabilities: ["camera.snapshot"], ...over }) as ChildDevice;

// Watching is added only where the phone offers it, without touching the rest of the approval.
test("allowing to watch keeps the grant and the consent policy", () => {
  const camera = child("back", {
    declared_capabilities: ["camera.snapshot", "camera.burst"],
    granted_events: ["vision.motion"],
    consent_policy: "station",
  });
  assert.ok(canAllowWatching(camera));
  assert.deepEqual(cameraGrant(camera), {
    capabilities: ["camera.snapshot", "camera.burst"],
    events: ["vision.motion"],
    consent_policy: "station",
  });
  assert.ok(!canAllowWatching(child("back", { declared_capabilities: ["camera.snapshot"] })));
});
