// Which agents offer to use the phone, with which kinds, and the pairing link hint.

import assert from "node:assert/strict";
import { test } from "node:test";

import { createDevicesApi, type DeviceAgent, type DeviceNode, type DevicePortNeed } from "../api.ts";
import { agentPhone, missingKinds, pairLinkWithWant, phoneAgents, unavailableKey, usableNodes } from "../setup.ts";

const port = (kind: DevicePortNeed["kind"], connected = false, name: string = kind): DevicePortNeed => ({
  name,
  kind,
  required: false,
  description: null,
  consent_min: null,
  connected: connected ? { device_id: "d", device_name: "Mic", node_id: "n", online: true } : null,
});
const agent = (ports: DevicePortNeed[], unavailable: DeviceAgent["unavailable"] = []): DeviceAgent => ({
  slug: "a",
  name: "A",
  ready: false,
  unavailable,
  ports,
});

// Only unconnected, allowed and working kinds are offered; the others are explained or left out.
test("what an agent asks of the phone", () => {
  const result = agentPhone(
    agent([port("speaker"), port("camera"), port("microphone"), port("display", true, "screen"), port("sensor")], ["microphone"]),
    ["camera", "microphone", "display"],
  );
  assert.deepEqual(result.wanted, ["camera"]);
  assert.deepEqual(result.unavailable, ["microphone"]);
  assert.deepEqual(result.connected, ["screen"]);
});

// An agent with nothing for this person is not listed, e.g. when personal devices are forbidden.
test("agents without anything to show are dropped", () => {
  assert.equal(phoneAgents({ personal_kinds: [], items: [agent([port("camera")])] }).length, 0);
  assert.equal(phoneAgents({ personal_kinds: ["camera"], items: [agent([port("camera")])] }).length, 1);
});

test("the want hint goes in the fragment, next to the code", () => {
  assert.equal(pairLinkWithWant("https://h/devices/pair#code=x", ["camera", "microphone"]), "https://h/devices/pair#code=x&want=camera,microphone");
  assert.equal(pairLinkWithWant("https://h/devices/pair#code=x", []), "https://h/devices/pair#code=x");
});

// A paired phone is offered before a new QR code, if it has one of the parts.
test("devices that can be reused", () => {
  const node = (approval: DeviceNode["approval_state"], cls: string) =>
    ({ id: approval + cls, approval_state: approval, children: [{ class: cls, approval_state: "pending" }] }) as unknown as DeviceNode;
  const nodes = [node("approved", "camera"), node("pending", "camera"), node("approved", "speaker")];
  assert.deepEqual(usableNodes(nodes, ["camera"]).map((n) => n.id), ["approvedcamera"]);
  // A phone with that part switched off is still offered, after those that have it.
  const phone = { ...node("approved", "speaker"), id: "phone", class: "phone" };
  assert.deepEqual(usableNodes([phone, ...nodes], ["camera"]).map((n) => n.id), ["approvedcamera", "phone"]);
});

test("missing ports are explained by kind", () => {
  assert.deepEqual(missingKinds(agent([port("microphone", false, "ears"), port("camera")]), ["ears"]), ["microphone"]);
  // Seen against the real backend: it lists unavailable ports as missing too.
  const deaf = { ...agent([port("microphone", false, "ears"), port("camera")]), unavailable: ["microphone" as const] };
  assert.deepEqual(missingKinds(deaf, ["ears"]), []);
  assert.equal(unavailableKey("microphone"), "devicesPage.setup.unavailable.microphone");
  assert.equal(unavailableKey("sensor"), "devicesPage.setup.unavailable.other");
});

// The new calls of the contract: paths, methods and bodies.
test("agents, connect and private agent ports", async () => {
  const calls: string[] = [];
  const api = createDevicesApi({
    base: "http://api",
    headers: {},
    fetchImpl: async (url, init) => {
      calls.push(`${init?.method} ${String(url).replace("http://api/v1/me/devices", "")} ${init?.body ?? ""}`.trim());
      return new Response("{}");
    },
  });
  await api.listAgents();
  await api.connect("n 1", { agent: "a" });
  await api.setAgentPort("usr_x", "front door", { kind: "camera" });
  await api.deleteAgentPort("usr_x", "front door");
  assert.deepEqual(calls, [
    "GET /agents",
    'POST /n%201/connect {"agent":"a"}',
    'PUT /agents/usr_x/ports/front%20door {"kind":"camera"}',
    "DELETE /agents/usr_x/ports/front%20door",
  ]);
});
