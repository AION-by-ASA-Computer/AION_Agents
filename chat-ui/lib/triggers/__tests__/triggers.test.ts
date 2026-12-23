// Device triggers: rules of the form and the calls to the backend.

import assert from "node:assert/strict";
import { test } from "node:test";

import { createTriggersApi, TriggerError, type CatalogueItem, type TriggerKind, type TriggerParams } from "../api.ts";
import { canCheck, canKeepLooking, checkReason, choosable, defaultParams, firstIncomplete, missing, newTrigger, running, sortCatalogue, toDraft, toggleEvent, toInput, type Draft } from "../model.ts";

const event = (kind: TriggerKind, params: TriggerParams = defaultParams(kind)) => ({ kind, params });
const draft = (over: Partial<Draft> = {}): Draft => ({ ...newTrigger(), agent_slug: "guard", port: "eyes", events: [event("person_entered")], name: "Door", instructions: "Tell me", ...over });

test("each step says what is missing", () => {
  assert.equal(missing(newTrigger(), "where"), "port");
  assert.equal(missing(newTrigger(), "what"), "kind");
  assert.equal(missing(draft({ events: [event("described")] }), "what"), "text");
  assert.equal(missing(draft({ events: [event("motion_started"), event("object_detected")] }), "what"), "labels");
  assert.equal(missing(draft({ events: [event("person_stays", { minutes: 121 })] }), "what"), "minutes");
  assert.equal(missing(draft({ schedule: { days: [1], from: "08:00", to: "08:00", tz: "UTC" } }), "details"), "hours");
  // Crossing midnight is fine.
  assert.equal(missing(draft({ schedule: { days: [1], from: "19:00", to: "08:00", tz: "UTC" } }), "details"), null);
  assert.equal(missing(draft({ name: " " }), "action"), "name");
  assert.equal(missing(draft({ instructions: "" }), "action"), "instructions");
  assert.equal(missing(draft({ cooldown_sec: 4 }), "details"), "interval");
  assert.equal(missing(draft({ max_runs_per_hour: 121 }), "action"), "limits");
  assert.equal(firstIncomplete(draft({ cooldown_sec: 5 })), null);
  assert.equal(firstIncomplete(draft({ events: [], name: "" })), "what");
});

test("what is sent is trimmed, keeps the chat and drops a check that cannot apply", () => {
  const input = toInput(draft({ name: " Door ", check_text: " a courier? ", deliver: { chat: false, telegram: true, email: false } }));
  assert.equal(input.name, "Door");
  assert.equal(input.check_text, "a courier?");
  assert.equal(input.deliver.chat, true);
  assert.equal(toInput(draft({ events: [event("speech_started")], check_text: "x", keep_looking: true })).check_text, null);
  assert.equal(toInput(draft({ events: [event("person_left")], keep_looking: true })).keep_looking, false);
  // Editing and saving again sends the same trigger.
  assert.deepEqual(toInput(toDraft({ ...input, id: "trg_1", enabled: true })), input);
});

test("several events start it together; a thing you describe stays alone", () => {
  const two = toggleEvent([event("person_entered")], "motion_started");
  assert.deepEqual(two.map((e) => e.kind), ["person_entered", "motion_started"]);
  assert.deepEqual(toggleEvent(two, "person_entered").map((e) => e.kind), ["motion_started"]);
  const described = toggleEvent(two, "described");
  assert.deepEqual(described.map((e) => e.kind), ["described"]);
  assert.deepEqual(toggleEvent(described, "pose").map((e) => e.kind), ["pose"]);
  // The picture question needs every event to come from a picture.
  assert.equal(canCheck(two), true);
  assert.equal(canCheck([...two, event("speech_started")]), false);
  assert.equal(canKeepLooking(two), true);
  assert.equal(canKeepLooking(described), true);
  assert.equal(canKeepLooking([event("motion_ended")]), false);
});

test("cards: ready first; a missing approval can be chosen only when saving grants it", () => {
  const item = (id: string, availability: string) => ({ id, availability, port_kinds: ["camera"] }) as CatalogueItem;
  const sorted = sortCatalogue([item("pose", "not_supported"), item("described", "needs_station"), item("motion_started", "needs_approval"), item("person_entered", "ready")]);
  assert.deepEqual(sorted.map((i) => i.id), ["person_entered", "motion_started", "described", "pose"]);
  assert.deepEqual(sorted.map(choosable), [true, false, false, false]);
  assert.equal(choosable({ availability: "needs_approval", action: "grant_on_create" }), true);
  assert.equal(choosable({ availability: "needs_approval", action: "ask_admin" }), false);
});

test("a run without outcome is still going; the check's reason is read in any form", () => {
  assert.equal(running({ id: "1", outcome: null }), true);
  assert.equal(running({ id: "1", outcome: "running" }), true);
  assert.equal(running({ id: "1", outcome: "ran" }), false);
  for (const check_answer of [{ reason: "no box" }, '{"answer":"no","reason":"no box"}', "no box"])
    assert.equal(checkReason({ id: "1", outcome: "check_no", check_answer }), "no box");
});

test("calls carry the caller's headers and refusals keep their code", async () => {
  const calls: string[] = [];
  const api = createTriggersApi({
    base: "http://x",
    headers: { Authorization: "Bearer t" },
    fetchImpl: async (url, init) => {
      calls.push(`${init?.method} ${url}`);
      if (String(url).includes("/test")) return Response.json({ detail: { code: "rate_limited" } }, { status: 429 });
      return init?.method === "DELETE" ? new Response(null, { status: 204 }) : Response.json({ items: [] });
    },
  });
  await api.catalogue("a b", "eyes");
  await api.draft({ text: "x", language: "it", timezone: "UTC" });
  await api.setEnabled("trg_1", false);
  await api.remove("trg_1");
  await assert.rejects(api.test("trg_1"), (e: TriggerError) => e.code === "rate_limited" && e.status === 429);
  assert.deepEqual(calls.slice(0, 4), [
    "GET http://x/v1/me/device-triggers/catalogue?agent=a%20b&port=eyes",
    "POST http://x/v1/me/automations/draft",
    "POST http://x/v1/me/device-triggers/trg_1/disable",
    "DELETE http://x/v1/me/device-triggers/trg_1",
  ]);
});
