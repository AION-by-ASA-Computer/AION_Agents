/** Logic of the "Devices" page: approval defaults, consent, ports and the API client. */

import assert from "node:assert/strict";
import { test } from "node:test";

import { createDevicesApi, DeviceApiError, type ChildDevice, type DeviceNode } from "../api.ts";
import {
  capabilityKey,
  childOnline,
  confirmationDigits,
  connectableChildren,
  effectivePolicy,
  errorKey,
  formatCountdown,
  grantableCapabilities,
  initialGrant,
  needsConsent,
  newPendingNode,
  normalizePortName,
  portPolicyOptions,
  secondsLeft,
  toggle,
} from "../model.ts";

const child = (over: Partial<ChildDevice> = {}): ChildDevice => ({
  id: "c1",
  key: "cam",
  name: "Camera",
  label: "Camera",
  location: null,
  class: "camera",
  state: "online",
  indicator: "screen",
  approval_state: "pending",
  consent_policy: "ask",
  declared_capabilities: ["actuator.set", "camera.snapshot", "device.status"],
  declared_events: ["vision.motion"],
  granted_capabilities: [],
  granted_events: [],
  ...over,
});

const node = (over: Partial<DeviceNode> = {}): DeviceNode => ({
  id: "n1",
  class: "phone",
  platform: "web",
  approval_state: "approved",
  online: true,
  created_at: null,
  last_seen_at: null,
  name: "Phone",
  location: null,
  children: [],
  ...over,
});

// Reserved and always-granted tools are never offered as a choice.
test("only real choices are grantable", () => {
  assert.deepEqual(grantableCapabilities(child()), ["camera.snapshot"]);
});

// A new part starts with nothing ticked; an approved one shows its grants.
test("initial grant is opt-in and reflects an existing approval", () => {
  assert.deepEqual(initialGrant(child()), { capabilities: [], events: [], consent: "ask" });
  const approved = child({
    approval_state: "approved",
    consent_policy: "session",
    granted_capabilities: ["camera.snapshot", "camera.clip"],
    granted_events: ["vision.motion"],
  });
  assert.deepEqual(initialGrant(approved), {
    capabilities: ["camera.snapshot"],
    events: ["vision.motion"],
    consent: "session",
  });
  assert.deepEqual(toggle(["b"], "a", true), ["a", "b"]);
  assert.deepEqual(toggle(["a", "b"], "a", false), ["b"]);
});

// Consent concerns captures and vendor tools, not speaking or showing a message.
test("consent applies only to captures", () => {
  assert.equal(needsConsent(["speaker.say", "device.status"]), false);
  assert.equal(needsConsent(["camera.snapshot"]), true);
  assert.equal(needsConsent(["com.acme.zoom"]), true);
});

// A connection can make consent stricter, never looser.
test("a port only tightens consent", () => {
  assert.deepEqual(portPolicyOptions("session"), ["ask", "never"]);
  assert.deepEqual(portPolicyOptions("never"), []);
  assert.equal(effectivePolicy("ask", "station"), "ask");
  assert.equal(effectivePolicy("station", "never"), "never");
  assert.equal(effectivePolicy("session", null), "session");
});

test("port names are normalised like the backend does", () => {
  assert.equal(normalizePortName("  Front   Door "), "front door");
  for (const bad of ["", "   ", "a/b", "..", "x".repeat(65), "a\u0007b"]) {
    assert.equal(normalizePortName(bad), null, JSON.stringify(bad));
  }
});

test("confirmation number and countdown formatting", () => {
  assert.equal(confirmationDigits(" 482 913 77"), "482913");
  assert.equal(formatCountdown(600), "10:00");
  assert.equal(formatCountdown(9), "0:09");
  const now = Date.parse("2026-01-01T00:00:00Z");
  assert.equal(secondsLeft("2026-01-01T00:00:10+00:00", now), 10);
  assert.equal(secondsLeft("2025-12-31T23:59:00+00:00", now), 0);
  assert.equal(secondsLeft("nonsense", now), 0);
});

// The pairing dialog closes on the device that was not there before.
test("detects the newly paired device", () => {
  const old = node({ id: "old", approval_state: "pending" });
  const fresh = node({ id: "new", approval_state: "pending" });
  assert.equal(newPendingNode([old], new Set(["old"])), null);
  assert.equal(newPendingNode([old, fresh], new Set(["old"]))?.id, "new");
});

test("only approved parts of approved devices can be connected", () => {
  const ok = child({ id: "ok", approval_state: "approved" });
  const nodes = [
    node({ children: [ok, child({ id: "pending" })] }),
    node({ id: "n2", approval_state: "pending", children: [child({ id: "x", approval_state: "approved" })] }),
  ];
  assert.deepEqual(
    connectableChildren(nodes).map((c) => c.child.id),
    ["ok"],
  );
  assert.equal(childOnline(node({ online: false }), ok), false);
  assert.equal(childOnline(node(), ok), true);
});

test("known names are translated, vendor names are not", () => {
  assert.equal(capabilityKey("camera.snapshot"), "devicesPage.capability.camera_snapshot");
  assert.equal(capabilityKey("com.acme.zoom"), null);
  assert.equal(capabilityKey("toString"), null);
  assert.equal(errorKey("wrong_confirmation_code"), "devicesPage.error.wrong_confirmation_code");
  assert.equal(errorKey("boom"), "devicesPage.error.generic");
});

// Paths are escaped and backend refusals keep their code.
test("API client builds requests and reports refusals", async () => {
  const seen: { url: string; init: RequestInit }[] = [];
  const replies = [
    new Response(JSON.stringify({ port: "front door" }), { status: 200 }),
    new Response(JSON.stringify({ detail: { code: "device_not_approved", message: "no" } }), { status: 409 }),
    new Response(JSON.stringify({ detail: [{ loc: ["body"] }] }), { status: 422 }),
  ];
  const api = createDevicesApi({
    base: "/api",
    headers: { Authorization: "Bearer t" },
    fetchImpl: (async (url: string, init: RequestInit) => {
      seen.push({ url, init });
      return replies.shift()!;
    }) as typeof fetch,
  });
  await api.setPort("my agent", "front door", { device_id: "c1" });
  assert.equal(seen[0].url, "/api/v1/me/devices/ports/my%20agent/front%20door");
  assert.equal(seen[0].init.method, "PUT");
  assert.equal((seen[0].init.headers as Record<string, string>)["Content-Type"], "application/json");
  await assert.rejects(api.list(), (e: unknown) => e instanceof DeviceApiError && e.code === "device_not_approved");
  await assert.rejects(api.list(), (e: unknown) => e instanceof DeviceApiError && e.code === "http_422");
});
