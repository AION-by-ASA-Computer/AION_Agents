// The browser's speech recognition as the phone uses it, with a scripted one.

import assert from "node:assert/strict";
import { mock, test } from "node:test";

import { listen, RecognitionError, type Recognition } from "../recognition.ts";

type Fake = Recognition & { say(text: string): void };

function fakes(starts = true) {
  const made: Fake[] = [];
  const create = () => {
    const fake: Fake = {
      continuous: false,
      interimResults: false,
      lang: "",
      onstart: null,
      onresult: null,
      onerror: null,
      onend: null,
      start: () => void (starts && queueMicrotask(() => fake.onstart?.())),
      stop: () => queueMicrotask(() => fake.onend?.()),
      abort: () => {},
      say: (text) => fake.onresult?.({ results: [{ isFinal: true, 0: { transcript: text } }] }),
    };
    made.push(fake);
    return fake;
  };
  return { made, create };
}
const tick = () => new Promise((resolve) => setImmediate(resolve));
const signal = () => new AbortController().signal;

// Browsers end a listening after a pause: the words of both halves are kept.
test("listens again after a pause and returns all the words", async () => {
  const { made, create } = fakes();
  const stop = new AbortController();
  const heard: string[] = [];
  const result = listen(create, { seconds: 30, signal: signal(), stop: stop.signal, language: "it", onText: (t) => heard.push(t) });
  await tick();
  made[0].say("ciao");
  made[0].onend?.();
  await tick();
  made[1].say("a tutti");
  stop.abort();
  assert.equal(await result, "ciao a tutti");
  assert.equal(made[0].lang, "it");
  assert.deepEqual(heard, ["ciao", "ciao a tutti"]);
});

// Some embedded views have the API and never start it.
test("a recognition that never starts ends in a clear error", async () => {
  mock.timers.enable({ apis: ["setTimeout"] });
  const result = listen(fakes(false).create, { seconds: 30, signal: signal() });
  mock.timers.tick(4_000);
  await assert.rejects(result, (e) => e instanceof RecognitionError && e.reason === "unavailable");
  mock.timers.reset();
});

test("silence is an empty text, a refusal is not, an abort drops everything", async () => {
  const quiet = fakes();
  const stop = new AbortController();
  const silent = listen(quiet.create, { seconds: 30, signal: signal(), stop: stop.signal });
  await tick();
  quiet.made[0].onerror?.({ error: "no-speech" });
  stop.abort();
  assert.equal(await silent, "");

  const refused = fakes();
  const denied = listen(refused.create, { seconds: 30, signal: signal() });
  refused.made[0].onerror?.({ error: "not-allowed" });
  await assert.rejects(denied, { name: "NotAllowedError" });

  const cancel = new AbortController();
  const dropped = listen(fakes().create, { seconds: 30, signal: cancel.signal });
  cancel.abort(new Error("stopped"));
  await assert.rejects(dropped, /stopped/);
});
