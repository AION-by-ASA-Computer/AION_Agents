// Which device each port of an agent uses: the choices, the proposal and the calls.

import assert from "node:assert/strict";
import { test } from "node:test";

import type { DeviceAgent, DeviceNode, DevicePortNeed } from "../api.ts";
import { BOTH, bothPort, canGiveBoth, choices, connectCalls, currentPick, hasChoice, propose, sharedDevices } from "../mapping.ts";

const camera = (facing: string, over: object = {}) => ({
  id: facing,
  key: `camera-${facing}`,
  name: facing,
  class: "camera",
  state: "online",
  approval_state: "pending",
  declared_capabilities: ["camera.snapshot"],
  ...over,
});
const phone = (children: object[], online = true) =>
  ({ id: "n", name: "My phone", approval_state: "approved", online, children }) as unknown as DeviceNode;
const port = (name: string, over: Partial<DevicePortNeed> = {}) =>
  ({ name, kind: "camera", connected: null, ...over }) as DevicePortNeed;
const on = (device_id: string) => ({ device_id, device_name: device_id, node_id: "n", online: true });
const both = choices([phone([camera("back"), camera("front")])]);

// The case seen on a real phone: two camera ports must not both get the back camera.
test("two ports get two cameras, by hint or by order", () => {
  assert.deepEqual(propose([port("eyes"), port("face")], both), { eyes: "back", face: "front" });
  assert.deepEqual(propose([port("eyes"), port("face", { facing: "back" })], both), { face: "back", eyes: "front" });
});

test("a port stays empty when no device is free", () => {
  const one = choices([phone([camera("back")])]);
  assert.deepEqual(propose([port("eyes"), port("face")], one), { eyes: "back" });
  assert.deepEqual(propose([port("eyes", { connected: on("back") }), port("face")], one), {});
  assert.ok(!hasChoice([port("eyes")], one));
  assert.ok(hasChoice([port("eyes")], both));
});

test("a switched-off camera is named so, and one disabled by the person is not proposed", () => {
  const list = choices([phone([camera("back", { approval_state: "disabled" }), camera("front", { state: "offline" })])]);
  assert.deepEqual(list.map((c) => [c.facing, c.status]), [["back", "ready"], ["front", "off"]]);
  assert.deepEqual(propose([port("eyes")], list), { eyes: "front" });
  assert.equal(choices([phone([camera("back", { state: "offline" })], false)])[0].status, "offline");
});

test("duplicates are pointed out and only changes are sent", () => {
  const ports = [port("eyes", { connected: on("back") }), port("face", { connected: on("back") })];
  assert.deepEqual(sharedDevices({ ports } as DeviceAgent), [["eyes", "face"]]);
  assert.deepEqual(connectCalls(ports, { eyes: "back", face: "front" }, both), [{ node: "n", ports: { face: "front" } }]);
  assert.deepEqual(connectCalls(ports, {}, both), []);
});

// "Both cameras" exists for an agent with one camera port only, and is turned off explicitly.
test("both cameras are given to a single camera port, and taken back", () => {
  assert.equal(bothPort({ ports: [port("eyes"), port("ears", { kind: "microphone" })] } as DeviceAgent), "eyes");
  assert.equal(bothPort({ ports: [port("eyes"), port("face")] } as DeviceAgent), null);
  assert.ok(canGiveBoth(both) && !canGiveBoth(choices([phone([camera("back")])])));
  assert.deepEqual(connectCalls([port("eyes")], { eyes: BOTH }, both, "eyes"), [
    { node: "n", ports: { eyes: "back" }, both: ["eyes"] },
  ]);
  const given = port("eyes", { connected: { ...on("front"), both: true } });
  assert.equal(currentPick(given), BOTH);
  assert.deepEqual(connectCalls([given], { eyes: BOTH }, both, "eyes"), []);
  assert.deepEqual(connectCalls([given], { eyes: "front" }, both, "eyes"), [{ node: "n", ports: { eyes: "front" }, both: [] }]);
});
