// The "talk to the agent" state machine with scripted effects, then end to end
// through the real Node client and the mock gateway.

import assert from "node:assert/strict";
import { after, before, describe, test } from "node:test";

import type { MediaBackend } from "../media.ts";
import { PhoneNode } from "../runtime.ts";
import { MemoryNodeStore } from "../store.ts";
import { MIN_AUDIO_BYTES, plainText, talkError, TalkSession, type TalkHost, type TalkTurn } from "../talk.ts";
import { MockGateway } from "../testing/mock-gateway.ts";
import { wantedChildren } from "../want.ts";

const tick = () => new Promise((r) => setTimeout(r, 0));
const until = async (condition: () => boolean) => {
  for (let i = 0; i < 300 && !condition(); i++) await new Promise((r) => setTimeout(r, 5));
  assert.ok(condition(), "condition not met in time");
};
const speech = (bytes = MIN_AUDIO_BYTES) => new Blob([new Uint8Array(bytes)], { type: "audio/wav" });

/** A host whose effects are recorded and whose turn states are scripted. */
function scripted(turns: (TalkTurn | Error)[] = [{ state: "done", transcript: "hi", text: "hello" }]) {
  const log: string[] = [];
  let audio = speech();
  let release: (() => void) | null = null;
  const host: TalkHost = {
    info: async () => ({ available: true, agents: [{ slug: "a", name: "A" }, { slug: "b", name: "B" }] }),
    record: (stop, cancel) =>
      new Promise((resolve, reject) => {
        stop.addEventListener("abort", () => resolve(audio));
        cancel.addEventListener("abort", () => reject(new DOMException("x", "AbortError")));
      }),
    listen: async () => "what time is it",
    upload: async () => "med_1",
    start: async (body) => {
      log.push(`start ${body.agent} ${body.conversationId ?? "-"}`);
      return { turnId: "t1", conversationId: `conv-${body.agent}` };
    },
    turn: async () => {
      const next = turns.length > 1 ? turns.shift()! : turns[0];
      log.push("poll");
      if (next instanceof Error) throw next;
      return next;
    },
    stop: async (id) => void log.push(`stop ${id}`),
    say: (text, signal) =>
      new Promise((resolve, reject) => {
        log.push(`say ${text}`);
        release = resolve;
        signal.addEventListener("abort", () => {
          log.push("silence");
          reject(signal.reason);
        });
      }),
    play: async (mediaPath) => {
      log.push(`play ${mediaPath}`);
      if (mediaPath.includes("broken")) throw new Error("cannot decode");
    },
    wait: async () => tick(),
  };
  return {
    host,
    log,
    finishSpeech: () => release?.(),
    setAudio: (blob: Blob) => (audio = blob),
  };
}

async function ready(fake: ReturnType<typeof scripted>) {
  const talk = new TalkSession(fake.host);
  await talk.refresh();
  return talk;
}

// A whole question: every phase is visited and the follow-up keeps the conversation.
test("listens, sends, thinks, speaks and keeps the conversation", async () => {
  const fake = scripted([{ state: "transcribing" }, { state: "running", transcript: "hi" }, { state: "done", transcript: "hi", text: "hello" }]);
  const talk = await ready(fake);
  const phases: string[] = [];
  talk.subscribe(() => phases.at(-1) !== talk.getState().phase && phases.push(talk.getState().phase));
  talk.begin();
  talk.finish();
  await until(() => talk.getState().phase === "speaking");
  assert.equal(talk.getState().answer, "hello");
  assert.equal(talk.getState().transcript, "hi");
  fake.finishSpeech();
  await until(() => talk.getState().phase === "idle");
  assert.deepEqual(phases, ["listening", "sending", "transcribing", "thinking", "speaking", "idle"]);
  talk.begin();
  talk.finish();
  await until(() => fake.log.includes("start a conv-a"));
});

// A slip of the finger sends nothing.
test("a recording without words is not sent", async () => {
  const fake = scripted();
  fake.setAudio(speech(200));
  const talk = await ready(fake);
  talk.begin();
  talk.finish();
  await until(() => talk.getState().phase === "idle");
  assert.equal(talk.getState().error, "too_short");
  assert.deepEqual(fake.log, []);
});

const sound = (seq: number, name = `m${seq}`) => ({ seq, mediaPath: `/v1/devices/media/${name}`, text: `s${seq}` });
const heard = (log: string[]) => log.filter((line) => /^(play|say)/.test(line)).map((line) => line.replace("/v1/devices/media/", ""));
const ask = async (turns: TalkTurn[]) => {
  const fake = scripted(turns);
  const talk = await ready(fake);
  talk.begin();
  talk.finish();
  return { fake, talk };
};

// Server voice: sounds play while later ones are still being made, then the turn ends.
test("plays the server's sounds in order while the answer is still being made", async () => {
  const { fake, talk } = await ask([
    { state: "running", speech: [sound(0)], speechState: "pending" },
    { state: "done", text: "s0 s1", speech: [sound(0), sound(1)], speechState: "pending" },
    { state: "done", text: "s0 s1", speech: [sound(0), sound(1)], speechState: "done" },
  ]);
  await until(() => talk.getState().phase === "idle" && heard(fake.log).length === 2);
  assert.deepEqual(heard(fake.log), ["play m0", "play m1"]);
  assert.ok(fake.log.indexOf("play /v1/devices/media/m0") < fake.log.lastIndexOf("poll"), "played before the last poll");
  assert.equal(talk.getState().answer, "s0 s1");
});

// A sound that fails hands over to the phone's voice; nothing is said twice.
test("after a failed sound the phone's voice says the rest once", async () => {
  const { fake, talk } = await ask([
    { state: "done", text: "all", speech: [sound(0), sound(1, "broken"), sound(2)], speechState: "failed", speechRest: "tail" },
  ]);
  for (const line of ["say s1", "say s2", "say tail"]) {
    await until(() => fake.log.includes(line));
    fake.finishSpeech();
  }
  await until(() => talk.getState().phase === "idle");
  assert.deepEqual(heard(fake.log), ["play m0", "play broken", "say s1", "say s2", "say tail"]);
});

// The server voice gave up before the first sound.
test("when no sound was made the rest is the whole answer", async () => {
  const { fake } = await ask([{ state: "done", text: "hello", speech: [], speechState: "failed", speechRest: "hello" }]);
  await until(() => fake.log.includes("say hello"));
  assert.deepEqual(heard(fake.log), ["say hello"]);
});

// A new question silences the answer and drops the turn still being spoken.
test("a new question stops the sounds and the earlier turn", async () => {
  const { fake, talk } = await ask([{ state: "running", speech: [sound(0, "broken")], speechState: "pending" }]);
  await until(() => fake.log.includes("say s0"));
  talk.begin();
  assert.equal(talk.getState().phase, "listening");
  await until(() => fake.log.includes("silence") && fake.log.includes("stop t1"));
  talk.stop();
});

// The phone's own engine: only words are sent, and none when nothing was understood.
test("with the phone's engine only the recognised words are sent", async () => {
  const fake = scripted([{ state: "done", text: "noon" }]);
  const sent: unknown[] = [];
  let words = "what time is it";
  fake.host.info = async () => ({ available: true, agents: [{ slug: "a", name: "A", transcription: "device" }] });
  fake.host.listen = async () => words;
  fake.host.upload = async () => assert.fail("no sound is uploaded");
  const start = fake.host.start;
  fake.host.start = async (body) => (sent.push(body), start(body));
  const talk = await ready(fake);
  talk.begin();
  await until(() => fake.log.includes("say noon"));
  assert.deepEqual(sent, [{ agent: "a", text: "what time is it" }]);
  talk.stop();
  words = "  ";
  talk.begin();
  await until(() => talk.getState().phase === "idle");
  assert.equal(talk.getState().error, "too_short");
  assert.equal(sent.length, 1);
});

// Stop silences the answer and cancels the turn on the Gateway.
test("stop cancels the turn and the speech", async () => {
  const fake = scripted([{ state: "running" }]);
  const talk = await ready(fake);
  talk.begin();
  talk.finish();
  await until(() => talk.getState().phase === "thinking");
  talk.stop();
  assert.equal(talk.getState().phase, "idle");
  await until(() => fake.log.includes("stop t1"));
});

// Leaving the page while speaking into it drops the recording.
test("hiding the page while listening drops the question", async () => {
  const fake = scripted();
  const talk = await ready(fake);
  talk.begin();
  talk.setVisible(false);
  await tick();
  assert.equal(talk.getState().error, "interrupted");
  assert.deepEqual(fake.log, []);
});

// While hidden nothing is polled or spoken; both resume when the page returns.
test("polling waits for the page to come back", async () => {
  const turns: TalkTurn[] = [{ state: "running" }];
  const fake = scripted(turns);
  const talk = await ready(fake);
  talk.begin();
  talk.finish();
  await until(() => fake.log.includes("poll"));
  talk.setVisible(false);
  turns[0] = { state: "done", text: "hello" };
  await new Promise((r) => setTimeout(r, 20));
  const polls = fake.log.length;
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(fake.log.length, polls);
  assert.equal(talk.getState().answer, "");
  talk.setVisible(true);
  await until(() => fake.log.includes("say hello"));
});

// A network hiccup is retried; a refusal ends the turn with a message.
test("poll failures: hiccups are retried, refusals are final", async () => {
  const hiccup = Object.assign(new Error("net"), { status: 0 });
  const fake = scripted([hiccup, hiccup, { state: "done", text: "ok" }]);
  const talk = await ready(fake);
  talk.begin();
  talk.finish();
  await until(() => talk.getState().answer === "ok");

  const refused = scripted([Object.assign(new Error("gone"), { status: 404 })]);
  const other = await ready(refused);
  other.begin();
  other.finish();
  await until(() => other.getState().error === "failed");
});

// Without a voice the answer stays readable; a new question interrupts the old one.
test("speech failure keeps the text, and a new question interrupts speech", async () => {
  const mute = scripted();
  mute.host.say = async () => {
    throw new Error("no voice");
  };
  const talk = await ready(mute);
  talk.begin();
  talk.finish();
  await until(() => talk.getState().phase === "idle" && talk.getState().answer === "hello");
  assert.equal(talk.getState().error, null);

  const fake = scripted();
  const chatty = await ready(fake);
  chatty.begin();
  chatty.finish();
  await until(() => chatty.getState().phase === "speaking");
  chatty.begin();
  assert.equal(chatty.getState().phase, "listening");
  assert.ok(fake.log.includes("silence"));
  chatty.stop();
});

// Each refusal has its own message.
test("errors map to messages", () => {
  assert.equal(talkError(new DOMException("x", "NotAllowedError")), "no_mic");
  assert.equal(talkError({ code: "capability_busy", status: 409 }), "busy");
  assert.equal(talkError({ status: 429 }), "rate");
  assert.equal(talkError({ code: "transcription_unavailable" }), "transcription");
  assert.equal(talkError({ code: "privacy_mode" }), "interrupted");
  assert.equal(talkError({ status: 403, code: "feature_not_allowed" }), "unavailable");
  assert.equal(talkError(new Error("?")), "failed");
  assert.equal(talkError({ code: "no_speech" }), "too_short");
});

// The real client against the mock gateway: authentication, upload and turn.
describe("talk through the phone node", () => {
  const spoken: string[] = [];
  const media: MediaBackend = {
    support: () => ({ camera: true, microphone: true, speaker: true }),
    requestPermission: async () => {},
    permissionState: async () => "granted",
    openCamera: async () => {
      throw new Error("unused");
    },
    record: (_seconds, signal, stop) =>
      new Promise((resolve, reject) => {
        stop?.addEventListener("abort", () => resolve(speech()));
        signal.addEventListener("abort", () => reject(signal.reason));
      }),
    say: async (text) => void spoken.push(text),
    play: async () => {},
    unlockSpeech: () => {},
  };
  let gateway: MockGateway;
  let node: PhoneNode;

  before(async () => {
    gateway = new MockGateway();
    // Done at the first poll: the real client waits a second between polls.
    gateway.talkDelay = 0;
    await gateway.listen();
    node = new PhoneNode({
      store: new MemoryNodeStore(),
      media,
      detectorFactory: () => ({ stop: () => {} }),
      fetchImpl: fetch,
      software: { name: "test", version: "0" },
      platform: "web",
    });
    await node.load();
    await node.pair(gateway.pairingCode, "Phone", gateway.apiBase);
    gateway.approve();
  });
  after(async () => {
    node.stopLive();
    await gateway.close();
  });

  test("asks before Start and after it, with the same ticket rules", async () => {
    const talk = new TalkSession(node.talkHost());
    await talk.refresh();
    assert.equal(talk.getState().agent, "assistant");
    await node.start();
    await until(() => node.getState().link === "online");
    talk.begin();
    assert.deepEqual(node.getState().capture, { target: "mic", kind: "audio" });
    talk.finish();
    await until(() => spoken.length === 1);
    assert.equal(spoken[0], gateway.answer);
    assert.equal(gateway.turns[0].mediaId, gateway.media[0].mediaId);
    assert.equal(gateway.media[0].target, "mic");
    assert.equal(gateway.media[0].purpose, "talk", "a spoken question says what it is");
  });

  test("the privacy pause stops the recording", async () => {
    const talk = new TalkSession(node.talkHost());
    await talk.refresh();
    talk.begin();
    await node.setPaused(true);
    await until(() => talk.getState().phase === "idle");
    assert.equal(talk.getState().error, "interrupted");
    talk.begin();
    await until(() => talk.getState().phase === "idle");
    assert.equal(node.getState().capture, null);
    await node.setPaused(false);
  });
});

// The link hint is untrusted: only known kinds move a switch.
test("the want hint of a pairing link", () => {
  assert.deepEqual(wantedChildren("camera,microphone, speaker,camera"), ["camera-back", "camera-front", "mic", "speaker"]);
  assert.deepEqual(wantedChildren("toString,__proto__,admin"), []);
});

// Markdown in an answer is neither shown nor read aloud; ordinary punctuation stays.
test("answers are plain words", () => {
  assert.equal(plainText("## Stock\nI see **a desk** and *one* [laptop](http://x) in `bay_2`."), "Stock\nI see a desk and one laptop in bay_2.");
  assert.equal(plainText("2 * 3 * 4 and file_name_x"), "2 * 3 * 4 and file_name_x");
});

// The engine is set per agent, so changing agent changes what is sent.
test("the question takes the form of the chosen agent's engine", async () => {
  const fake = scripted([{ state: "done", text: "ok" }]);
  const sent: unknown[] = [];
  fake.host.info = async () => ({
    available: true,
    agents: [
      { slug: "off", name: "Off", available: false, reason: "transcription_unavailable" },
      { slug: "own", name: "Own", transcription: "device" },
      { slug: "srv", name: "Server", transcription: "server" },
    ],
  });
  fake.host.listen = async () => "hello";
  const start = fake.host.start;
  fake.host.start = async (body) => (sent.push(body), start(body));
  const talk = await ready(fake);
  // The first agent that can be asked is preselected.
  assert.equal(talk.getState().agent, "own");
  talk.begin();
  await until(() => sent.length === 1 && talk.getState().phase === "speaking");
  fake.finishSpeech();
  await until(() => talk.getState().phase === "idle");
  talk.selectAgent("srv");
  talk.begin();
  talk.finish();
  await until(() => sent.length === 2 && talk.getState().phase === "speaking");
  fake.finishSpeech();
  await until(() => talk.getState().phase === "idle");
  assert.deepEqual(
    sent.map((body) => ("text" in (body as object) ? "text" : "mediaId")),
    ["text", "mediaId"],
  );
  talk.selectAgent("off");
  talk.begin();
  assert.equal(talk.getState().phase, "idle");
});
