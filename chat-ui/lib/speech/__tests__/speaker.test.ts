// "Listen" on a chat message: order of the pieces, one message at a time, failures.

import assert from "node:assert/strict";
import { test } from "node:test";

import { createSpeechApi, MessageSpeaker, SpeechError, type SpeechApi } from "../speaker.ts";

const tick = () => new Promise((resolve) => setTimeout(resolve, 0));
const until = async (done: () => boolean) => {
  for (let i = 0; i < 100 && !done(); i++) await tick();
  assert.ok(done());
};

/** A server with `pieces` pieces per message and an output that plays when told to. */
function rig(pieces = 3, over: Partial<SpeechApi> = {}) {
  const log: string[] = [];
  let finish: (() => void) | null = null;
  const speaker = new MessageSpeaker(
    {
      prepare: async (id) => (log.push(`prepare ${id}`), pieces),
      piece: async (id, index) => (log.push(`get ${id}/${index}`), new Blob([`${id}/${index}`])),
      ...over,
    },
    {
      unlock: () => void log.push("unlock"),
      play: async (sound, signal) => {
        log.push(`play ${await sound.text()}`);
        await new Promise<void>((resolve, reject) => {
          finish = resolve;
          signal.addEventListener("abort", () => (log.push("silence"), reject(signal.reason)), { once: true });
        });
      },
    },
  );
  const playing = async (name: string) => until(() => log.includes(`play ${name}`));
  return { speaker, log, playing, finish: () => finish?.() };
}

test("pieces are heard in order, each one asked while the previous plays", async () => {
  const { speaker, log, playing, finish } = rig();
  speaker.toggle("m1");
  // The unlock happens before anything is awaited: it must be part of the tap.
  assert.deepEqual(log.slice(0, 2), ["unlock", "prepare m1"]);
  await playing("m1/0");
  assert.ok(log.includes("get m1/1") && !log.includes("get m1/2"));
  finish();
  await playing("m1/1");
  finish();
  await playing("m1/2");
  finish();
  await until(() => speaker.getState().phase === "idle");
  assert.equal(speaker.getState().id, null);
});

test("another message takes over, and the same button stops", async () => {
  const { speaker, log, playing } = rig();
  speaker.toggle("m1");
  await playing("m1/0");
  speaker.toggle("m2");
  await playing("m2/0");
  assert.ok(log.includes("silence"));
  assert.equal(speaker.getState().id, "m2");
  speaker.toggle("m2");
  assert.deepEqual(speaker.getState(), { id: null, phase: "idle", failure: null });
});

test("a message with nothing to read and refusals are reported on that message", async () => {
  const empty = rig(0);
  empty.speaker.toggle("m1");
  await until(() => empty.speaker.getState().failure === "empty");
  for (const [status, code, failure] of [[429, "", "rate"], [503, "speech_unavailable", "failed"], [503, "speech_busy", "rate"]] as const) {
    const { speaker } = rig(1, { prepare: async () => Promise.reject(new SpeechError(status, code)) });
    speaker.toggle("m1");
    await until(() => speaker.getState().failure === failure);
    assert.equal(speaker.getState().id, "m1");
  }
});

test("the server is called with a message id and the caller's headers", async () => {
  const calls: string[] = [];
  const api = createSpeechApi("http://x", { Authorization: "Bearer t" }, async (url, init) => {
    calls.push(`${init?.method ?? "GET"} ${url} ${(init?.headers as Record<string, string>).Authorization}`);
    if (url.endsWith("/speech")) return Response.json({ available: true });
    return init?.method === "POST" ? Response.json({ pieces: 2 }) : new Response("sound");
  });
  const signal = new AbortController().signal;
  assert.equal(await api.available(), true);
  assert.equal(await api.prepare("a/b", signal), 2);
  await api.piece("a/b", 1, signal);
  assert.deepEqual(calls, [
    "GET http://x/v1/speech Bearer t",
    "POST http://x/v1/speech/messages/a%2Fb Bearer t",
    "GET http://x/v1/speech/messages/a%2Fb/1 Bearer t",
  ]);
});
