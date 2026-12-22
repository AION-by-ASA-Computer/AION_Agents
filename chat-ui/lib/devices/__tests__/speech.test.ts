// Which speech engines are offered for a microphone or a speaker.

import assert from "node:assert/strict";
import { test } from "node:test";

import type { ChildDevice } from "../api.ts";
import { engineGone, engineValues, speechKind, tryable, type SpeechEngines } from "../speech.ts";

const mic = (over: Partial<ChildDevice> = {}) =>
  ({ class: "microphone", declared_capabilities: ["mic.record", "mic.transcribe"], ...over }) as ChildDevice;
const speaker = { class: "speaker", declared_capabilities: ["speaker.say"] } as ChildDevice;
const engines = (over: Partial<SpeechEngines> = {}): SpeechEngines => ({
  items: [{ id: "e1", name: "Other" }],
  default: { name: "whisper", source: "server" },
  deviceAllowed: true,
  ...over,
});

test("default first, then the administrator's engines, then the device's own when it can", () => {
  assert.deepEqual(engineValues(mic(), engines()), ["", "e1", "device"]);
  assert.deepEqual(engineValues(mic({ declared_capabilities: ["mic.record"] }), engines()), ["", "e1"]);
  assert.deepEqual(engineValues(mic(), engines({ deviceAllowed: false })), ["", "e1"]);
});

test("a speaker whose default is its own voice does not list it twice", () => {
  assert.deepEqual(engineValues(speaker, engines({ items: [], default: { name: "", source: "device" } }), "tts"), [""]);
  assert.equal(speechKind(speaker), "tts");
  assert.deepEqual(engineValues(speaker, engines()), ["", "e1", "device"]);
});

test("what was chosen stays visible after it stops being offered", () => {
  assert.deepEqual(engineValues(mic({ speech_engine: "device" }), engines({ deviceAllowed: false })), ["", "e1", "device"]);
});

test("a removed engine is reported as replaced by the default", () => {
  assert.ok(engineGone("old", engines()));
  assert.ok(!engineGone("e1", engines()) && !engineGone("device", engines()) && !engineGone(null, engines()));
});

// "Try" goes to the server except for what only the device can do.
test("only server engines are tried from here", () => {
  assert.equal(tryable("", engines()), "default");
  assert.equal(tryable("e1", engines()), "e1");
  assert.equal(tryable("device", engines()), null);
  assert.equal(tryable("", engines({ default: { name: "", source: "device" } })), null);
});
