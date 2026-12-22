// What the agent card says about the two cameras of a phone.

import assert from "node:assert/strict";
import { test } from "node:test";

import type { ChildDevice, DeviceAgent, DeviceNode } from "../api.ts";
import { cameraGrant, canAllowWatching, phoneCameras } from "../setup.ts";

const child = (facing: string, over: Partial<ChildDevice> = {}) =>
  ({
    id: facing,
    key: `camera-${facing}`,
    class: "camera",
    state: "online",
    approval_state: "approved",
    granted_capabilities: ["camera.snapshot"],
    ...over,
  }) as ChildDevice;
const node = (children: ChildDevice[], online = true) => ({ id: "n", class: "phone", online, children }) as DeviceNode;
const agent = { ports: [{ kind: "camera", connected: { node_id: "n" } }] } as unknown as DeviceAgent;
const statuses = (n: DeviceNode) => phoneCameras(agent, [n])!.cameras.map((c) => [c.facing, c.status]);

test("a second camera is offered, and a switched-off one is named", () => {
  const front = child("front", { approval_state: "pending", granted_capabilities: [] });
  assert.deepEqual(statuses(node([child("back"), front])), [["back", "ready"], ["front", "add"]]);
  assert.deepEqual(statuses(node([child("back"), child("front", { state: "offline" })])), [["back", "ready"], ["front", "off"]]);
  // A phone that is away says so, not that its cameras are switched off.
  assert.deepEqual(statuses(node([child("back", { state: "offline" })], false)), [["back", "offline"]]);
  assert.deepEqual(phoneCameras(agent, [node([child("back")])])!.absent, ["front"]);
  assert.equal(phoneCameras({ ports: [] } as unknown as DeviceAgent, []), null);
});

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
