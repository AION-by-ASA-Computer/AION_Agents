// End to end: the real Node client against the mock gateway over localhost, with fake media.

import { RecognitionError } from "../recognition.ts";
import assert from "node:assert/strict";
import { after, before, beforeEach, describe, test } from "node:test";

import type { CameraHandle, DetectorFactory, MediaBackend } from "../media.ts";
import type { JsonRpcMessage, Manifest } from "../protocol.ts";
import { nodeWorked } from "../http.ts";
import { PhoneNode } from "../runtime.ts";
import { MemoryNodeStore } from "../store.ts";
import { MockGateway } from "../testing/mock-gateway.ts";

type Fake = {
  media: MediaBackend;
  open: number;
  lose: () => void;
  emit: (name: string, data: Record<string, unknown>) => void;
  detector: DetectorFactory;
  /** While set, recordings hang until aborted. */
  holdRecording: boolean;
  /** A browser that never answers the next camera request of this kind. */
  hang: "open" | "snapshot" | "record" | null;
  black: boolean;
  /** Cameras opened, in order, and the highest number open at once. */
  opened: string[];
  most: number;
  /** The camera stops giving pictures. */
  unplugged: boolean;
  holdSound: boolean;
  deaf: boolean;
  played: number[];
};

/** Fake camera, microphone, speaker and motion detector. */
function fakeDevices(): Fake {
  const fake = { open: 0, holdRecording: false, holdSound: false, deaf: false, played: [], hang: null, black: false, opened: [], most: 0, unplugged: false, lose: () => {}, emit: () => {} } as unknown as Fake;
  const jpeg = () => new Blob([new Uint8Array([0xff, 0xd8, 0xff, 0xd9])], { type: "image/jpeg" });
  const openCamera = async (facing: string): Promise<CameraHandle> => {
    // Deaf to cancellation, as `getUserMedia` is.
    if (fake.hang === "open") return new Promise<never>(() => {});
    fake.open++;
    fake.opened.push(facing);
    fake.most = Math.max(fake.most, fake.open);
    let stopped = false;
    return {
      stream: {},
      snapshot: async () =>
        fake.hang === "snapshot" ? new Promise<never>(() => {}) : { blob: jpeg(), width: 640, height: 480, black: fake.black },
      ready: async () => {},
      still: async () => {
        if (fake.unplugged) throw new DOMException("camera stopped", "InvalidStateError");
        return { blob: jpeg(), width: 768, height: 432, black: fake.black };
      },
      pixels: async () => new Uint8ClampedArray(64 * 48 * 4),
      onLost: (callback) => (fake.lose = callback),
      stop: () => {
        if (!stopped) fake.open--;
        stopped = true;
      },
    };
  };
  fake.media = {
    support: () => ({ camera: true, microphone: true, speaker: true, playback: true }),
    requestPermission: async () => {},
    permissionState: async () => "granted",
    openCamera,
    record: (_seconds, signal) =>
      new Promise((resolve, reject) => {
        if (fake.hang === "record") return;
        if (!fake.holdRecording) return resolve(new Blob(["RIFF"], { type: "audio/wav" }));
        signal.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
      }),
    say: async () => {},
    play: async (sound, signal) => {
      fake.played.push(sound.size);
      if (fake.holdSound) await new Promise((_resolve, reject) => signal.addEventListener("abort", () => reject(signal.reason)));
    },
    listen: async ({ signal, onStart }) => {
      onStart?.();
      signal.throwIfAborted();
      if (fake.deaf) throw new RecognitionError("unavailable", "never started");
      return "buongiorno";
    },
    unlockSpeech: () => {},
  };
  fake.detector = (_camera, callbacks) => {
    fake.emit = callbacks.onEvent;
    return { stop: () => (fake.emit = () => {}) };
  };
  return fake;
}

const until = async (condition: () => boolean) => {
  for (let i = 0; i < 300 && !condition(); i++) await new Promise((r) => setTimeout(r, 10));
  assert.ok(condition(), "condition not met in time");
};

const errorCode = (message: JsonRpcMessage) => (message.error?.data as { adlCode?: string } | undefined)?.adlCode;
const output = (message: JsonRpcMessage) =>
  (message.result as { structuredContent: Record<string, unknown> }).structuredContent;
const changed = (m: JsonRpcMessage) => m.method === "notifications/com.aion-asa/device_changed";

describe("phone node", () => {
  let gateway: MockGateway;
  let fake: Fake;
  let node: PhoneNode;
  let store: MemoryNodeStore;

  const manifest = async () => {
    const reply = await gateway.request("server/discover");
    const result = reply.result as { capabilities: { extensions: Record<string, Manifest> } };
    return result.capabilities.extensions["com.aion-asa/device"];
  };
  const childState = async (id: string) => (await manifest()).children.find((c) => c.id === id)?.state;

  before(async () => {
    gateway = new MockGateway();
    await gateway.listen();
  });
  after(async () => {
    node.stopLive();
    await gateway.close();
  });

  let mediaBefore = 0;

  // Every test starts from a freshly paired, approved and connected node in personal mode.
  beforeEach(async () => {
    node?.stopLive();
    await until(() => !gateway.socket);
    gateway.received.length = 0;
    mediaBefore = gateway.media.length;
    fake = fakeDevices();
    store = new MemoryNodeStore();
    node = new PhoneNode({
      store,
      media: fake.media,
      detectorFactory: fake.detector,
      fetchImpl: fetch,
      software: { name: "aion-phone", version: "test" },
      platform: "web",
    });
    await node.load();
    for (const id of ["camera-back", "camera-front", "mic", "speaker", "display"] as const) {
      await node.setEnabled(id, true);
    }
    const code = await node.pair(gateway.pairingCode, "Test phone", gateway.apiBase);
    assert.match(code, /^\d{6}$/);
    assert.equal(await node.checkApproval(), "pending");
    gateway.approve();
    assert.equal(await node.checkApproval(), "approved");
    await node.start();
    await until(() => !!gateway.socket && node.getState().link === "online");
  });

  // Discovery lists the allowed children and only the tools they support.
  test("discover, tools and events", async () => {
    const found = await manifest();
    assert.deepEqual(found.children.map((c) => c.id), ["camera-back", "camera-front", "mic", "speaker", "display"]);
    const tools = (await gateway.request("tools/list")).result as { tools: { name: string }[] };
    assert.deepEqual(tools.tools.map((t) => t.name), [
      "device.status",
      "camera.snapshot",
      "camera.burst",
      "mic.transcribe",
      "mic.record",
      "speaker.say",
      "speaker.play",
      "display.show",
    ]);
    // Cameras declare their events in Personal mode too, so they can be granted in advance.
    const vision = ["vision.motion"];
    const listed = (await gateway.request("events/list")).result as { events: { name: string }[] };
    assert.deepEqual(listed.events.map((e) => e.name), vision);
    assert.deepEqual(found.children.map((c) => (c as unknown as { events: string[] }).events), [vision, vision, [], [], []]);
  });

  // Personal mode asks on the phone even with consent already granted, then uploads.
  test("snapshot asks first and uploads the photo", async () => {
    const call = gateway.call("camera.snapshot", { target: "camera-back" }, "granted");
    await until(() => node.getState().prompt?.kind === "consent");
    assert.equal(fake.open, 0, "camera stays closed until the person agrees");
    // The first upload is refused as expired: the node renews the ticket and retries once.
    gateway.expireNextUpload = true;
    node.answer(true);
    const result = output(await call);
    assert.equal(result.mime, "image/jpeg");
    assert.equal(gateway.media.at(-1)!.mediaId, result.mediaId);
    // The talk header is for spoken questions only, never for the result of a call.
    assert.equal(gateway.media.at(-1)!.purpose, undefined);
    assert.equal(fake.open, 0);
  });

  // A refusal is reported as user_declined and nothing is recorded.
  test("declined recording", async () => {
    const call = gateway.call("mic.record", { target: "mic", seconds: 2 }, "ask");
    await until(() => !!node.getState().prompt);
    node.answer(false);
    assert.equal(errorCode(await call), "user_declined");
  });

  // Speaking, showing a question and reading the status.
  test("speaker, display and status", async () => {
    assert.deepEqual(output(await gateway.call("speaker.say", { target: "speaker", text: "ciao" })), { spoken: true });
    const call = gateway.call("display.show", { target: "display", text: "Ok?", options: ["Yes", "No"] });
    await until(() => node.getState().prompt?.kind === "display");
    node.answer(true, "No");
    assert.deepEqual(output(await call), { choice: "No", dismissed: false });
    assert.equal(output(await gateway.call("device.status", { target: "mic" })).state, "online");
    assert.equal(errorCode(await gateway.call("mic.record", { target: "speaker" })), "unknown_target");
  });

  // The browser's recognition: asked like a recording, answers words, uploads nothing.
  test("transcribes with consent, and stops offering a recognition that does not start", async () => {
    const uploads = gateway.media.length;
    const listen = () => gateway.call("mic.transcribe", { target: "mic", seconds: 3, language: "it" }, "ask");
    const declared = async () => (await manifest()).children.find((c) => c.id === "mic")!.capabilities["mic.transcribe"];
    assert.deepEqual(await declared(), { processing: "unknown" });
    let reply = listen();
    await until(() => !!node.getState().prompt);
    node.answer(true);
    const result = output(await reply);
    assert.equal(result.text, "buongiorno");
    assert.equal(gateway.media.length, uploads);
    fake.deaf = true;
    reply = listen();
    await until(() => !!node.getState().prompt);
    node.answer(true);
    assert.ok((await reply).error);
    assert.equal(await declared(), undefined);
    assert.equal(node.getState().capture, null);
    fake.deaf = false;
    await node.setEnabled("mic", true);
    assert.deepEqual(await declared(), { processing: "unknown" });
  });

  // A sound of the server is fetched with the ticket, played, and only from the media path.
  test("plays a sound the server made and nothing else", async () => {
    gateway.sounds.set("tts_1", { type: "audio/wav", bytes: Buffer.from("RIFF0000") });
    const play = (mediaPath: string) => gateway.call("speaker.play", { target: "speaker", mediaPath });
    assert.deepEqual(output(await play("/v1/devices/media/tts_1")), { played: true });
    assert.deepEqual(fake.played, [8]);
    for (const path of ["https://evil.example/a.wav", "/v1/devices/media/../talk", "/v1/devices/media/..", "/v1/devices/talk"]) {
      assert.equal((await play(path)).error?.code, -32602, path);
    }
    assert.ok((await play("/v1/devices/media/gone")).error);
    gateway.sounds.set("page", { type: "text/html", bytes: Buffer.from("<p>") });
    assert.ok((await play("/v1/devices/media/page")).error);
    assert.deepEqual(fake.played, [8]);
  });

  // Holding the talk button silences the agent, or the microphone would record it.
  test("a spoken question and the pause stop a sound", async () => {
    gateway.sounds.set("tts_2", { type: "audio/mpeg", bytes: Buffer.from("ID3") });
    fake.holdSound = fake.holdRecording = true;
    const playing = () => gateway.call("speaker.play", { target: "speaker", mediaPath: "/v1/devices/media/tts_2" });
    let reply = playing();
    await until(() => fake.played.length === 1);
    const question = new AbortController();
    const recording = node.talkHost().record(new AbortController().signal, question.signal);
    assert.equal(errorCode(await reply), "capability_busy");
    question.abort();
    await assert.rejects(recording);
    fake.played = [];
    reply = playing();
    await until(() => fake.played.length === 1);
    await node.setPaused(true);
    assert.equal(errorCode(await reply), "privacy_mode");
    await node.setPaused(false);
    fake.holdSound = fake.holdRecording = false;
  });

  // Station mode is the consent of whoever holds the phone, per part; the Gateway must agree too.
  test("station mode takes pictures without asking and keeps asking for the rest", async () => {
    const marked = async () =>
      (await manifest()).children.filter((c) => (c as { unattended?: boolean }).unattended).map((c) => c.id);
    const shot = (id: string, consent = "granted") => gateway.call("camera.snapshot", { target: id }, consent);
    /** Runs a call that must show the prompt, and declines it. */
    const asks = async (call: Promise<JsonRpcMessage>) => {
      await until(() => node.getState().prompt?.kind === "consent");
      node.answer(false);
      assert.equal(errorCode(await call), "user_declined");
    };
    assert.deepEqual(await marked(), [], "personal mode");
    await node.setMode("station");
    assert.deepEqual(await marked(), ["camera-back", "camera-front"]);
    for (const id of ["camera-back", "camera-front"]) {
      assert.ok(output(await shot(id)).mediaId, `${id} without a prompt`);
      assert.equal(node.getState().photoNotice, true, "and still shown");
    }
    await asks(shot("camera-back", "required"));
    await asks(gateway.call("mic.record", { target: "mic", seconds: 1 }, "granted"));
    node.setUnattended("mic", true);
    assert.deepEqual(await marked(), ["camera-back", "camera-front", "mic"]);
    node.setUnattended("camera", false);
    assert.deepEqual(await marked(), ["mic"]);
    await asks(shot("camera-front"));
    await node.setPaused(true);
    assert.deepEqual(await marked(), [], "privacy withdraws it");
    await node.setPaused(false);
    await node.setMode("personal");
    assert.deepEqual(await marked(), []);
    assert.ok(gateway.received.some(changed));
  });

  // A phone that was a station before this existed has not been told yet.
  test("an older station asks until Start is tapped under the notice", async () => {
    await store.setSettings({ ...(await store.getSettings()), mode: "station" });
    node.stopLive();
    await until(() => !gateway.socket);
    await node.load();
    const marked = async () => node.getManifest().children.some((c) => c.unattended);
    assert.equal(await marked(), false);
    node.acknowledgeStation();
    assert.equal(await marked(), true);
  });

  // Privacy pause interrupts a running recording, refuses new captures and reports offline.
  test("privacy pause wins", async () => {
    await node.setMode("station");
    node.setUnattended("mic", true);
    fake.holdRecording = true;
    const call = gateway.call("mic.record", { target: "mic", seconds: 30 }, "granted");
    await until(() => node.getState().capture?.kind === "audio");
    await node.setPaused(true);
    assert.equal(errorCode(await call), "privacy_mode");
    assert.equal(fake.open, 0, "station camera released");
    assert.equal(errorCode(await gateway.call("camera.snapshot", { target: "camera-back" }, "granted")), "privacy_mode");
    assert.equal(await childState("camera-back"), "offline");
    assert.ok(gateway.received.some(changed));
    await node.setPaused(false);
    assert.equal(await childState("camera-back"), "online");
  });

  // Leaving the foreground releases the camera and never leaves a child looking active.
  test("hidden page reports offline", async () => {
    await node.setMode("station");
    assert.equal(fake.open, 1);
    await node.setVisible(false);
    assert.equal(fake.open, 0);
    assert.equal(await childState("camera-back"), "offline");
    assert.equal(
      errorCode(await gateway.call("speaker.say", { target: "speaker", text: "x" })),
      "not_in_foreground",
    );
    await node.setVisible(true);
    assert.equal(fake.open, 1);
    assert.equal(await childState("camera-back"), "online");
  });

  // A dead camera track turns the child into an error and tells the gateway.
  test("lost camera reports error", async () => {
    await node.setMode("station");
    gateway.received.length = 0;
    fake.lose();
    await gateway.waitFor(changed);
    assert.equal(await childState("camera-back"), "error");
    assert.equal(await childState("camera-front"), "online");
  });

  // Station events reach the subscription with a snapshot uploaded before emission.
  test("motion events carry a snapshot and replay after reconnect", async () => {
    await node.setMode("station");
    const params = { name: "vision.motion", arguments: { target: "camera-back", attach: "snapshot" } };
    void gateway.request("events/stream", { ...params, cursor: null }, "sub-1");
    await gateway.waitFor((m) => m.method === "notifications/events/active");
    fake.emit("vision.motion", { state: "started", score: 0.8 });
    const event = await gateway.waitFor((m) => m.method === "notifications/events/event");
    const data = event.params!.data as { media: { mediaId: string }[] };
    assert.equal(data.media[0].mediaId, gateway.media.at(-1)!.mediaId);

    // Emitted while nobody is subscribed: delivered on the next stream, after the cursor.
    gateway.socket!.close(4401);
    await until(() => !gateway.socket);
    fake.emit("vision.motion", { state: "ended", score: 0 });
    await until(() => !!gateway.socket && node.getState().link === "online");
    gateway.received.length = 0;
    void gateway.request("events/stream", { ...params, cursor: event.params!.cursor }, "sub-2");
    const replayed = await gateway.waitFor((m) => m.method === "notifications/events/event");
    assert.equal((replayed.params!.data as { state: string }).state, "ended");
  });

  // Told to use AION Node, the phone moves to /node with the same pairing, and only there sends pictures.
  test("moves to AION Node and sends pictures until stopped", async () => {
    const open = (params = { target: "camera-back", fps: 5, maxWidth: 640 }) => gateway.request("com.aion-asa/frames.open", params);
    await node.setMode("station");
    assert.ok((await open()).error, "no pictures on a direct connection");
    const nodeId = (await store.getIdentity())!.nodeId;
    node.stopLive();
    await until(() => !gateway.socket);
    gateway.useNode = true;
    try {
      await node.start();
      await until(() => !!gateway.socket && node.getState().link === "online" && fake.open === 1);
      assert.equal(gateway.socketPath, "/node/v1/devices/connect");
      const identity = (await store.getIdentity())!;
      assert.deepEqual([identity.apiBase, identity.nodeId], [`${gateway.apiBase}/node`, nodeId]);

      // The capability is offered only while pictures may flow; each stream has its own id.
      const offers = async () => "com.aion-asa/frames" in (await manifest()).children[0].capabilities;
      assert.equal(await offers(), true);
      const opened = (await open()).result as { streamId: number };
      await until(() => gateway.pictures > 0);
      assert.equal(node.getState().video, "sending");
      const ticket = (await gateway.request("com.aion-asa/media.ticket")).result as { ticket: string };
      assert.match(ticket.ticket, /^adlt_/);

      // Stop says so to AION Node, takes the offer back and refuses a new stream.
      gateway.received.length = 0;
      node.setVideoStopped(true);
      const closed = await gateway.waitFor((m) => m.method === "com.aion-asa/frames.closed");
      assert.equal(closed.params!.streamId, opened.streamId);
      await gateway.waitFor(changed);
      assert.equal(node.getState().video, "stopped");
      assert.equal(await offers(), false);
      assert.equal(errorCode(await open()), "user_declined");
      await node.setPaused(true);
      assert.equal(node.getState().video, "off");
      assert.equal(errorCode(await open()), "privacy_mode");
      await node.setPaused(false);
      node.setVideoStopped(false);
      const again = (await open()).result as { streamId: number };
      assert.notEqual(again.streamId, opened.streamId);
      await gateway.request("com.aion-asa/frames.close", { target: "camera-back", streamId: again.streamId });
      assert.equal(node.getState().video, "off");

      // The Node stops answering: the phone asks the direct address and stays there.
      gateway.nodeDown = true;
      node.stopLive();
      await until(() => !gateway.socket);
      await node.start();
      await until(() => !!gateway.socket && node.getState().link === "online");
      assert.equal(gateway.socketPath, "/v1/devices/connect");
      gateway.nodeDown = false;
      node.stopLive();
      // As after the wait that follows a failure.
      nodeWorked((await store.getIdentity())!);
      await until(() => !gateway.socket);
      await node.start();
      await until(() => gateway.socketPath.startsWith("/node/") && node.getState().link === "online");

      // Back to a direct connection when AION Node is taken away.
      gateway.useNode = false;
      node.stopLive();
      await until(() => !gateway.socket);
      await node.start();
      await until(() => !!gateway.socket && node.getState().link === "online");
      assert.equal((await store.getIdentity())!.apiBase, gateway.apiBase);
    } finally {
      gateway.useNode = false;
    }
  });

  // A broken /node route must not be retried in a loop: the phone settles on the direct address.
  test("stays direct when the Node path cannot hold a connection", async () => {
    node.stopLive();
    await until(() => !gateway.socket);
    gateway.useNode = gateway.nodeSocketBroken = true;
    // The mock refuses direct sockets while the Node is in use; let this one through.
    gateway.directAllowed = true;
    // Browsers report a refused upgrade with "close"; Node's WebSocket only with "error".
    class BrowserLike extends WebSocket {
      constructor(url: string, protocols: string[]) {
        super(url, protocols);
        let closed = false;
        this.addEventListener("close", () => (closed = true));
        this.addEventListener("error", () => setTimeout(() => !closed && this.onclose?.({ code: 1006 } as CloseEvent), 0));
      }
    }
    (node as unknown as { deps: { WebSocketImpl: typeof WebSocket } }).deps.WebSocketImpl = BrowserLike;
    try {
      await node.start();
      await until(() => !!gateway.socket && node.getState().link === "online");
      assert.equal(gateway.socketPath, "/v1/devices/connect");
      assert.equal((await store.getIdentity())!.apiBase, gateway.apiBase);
    } finally {
      gateway.useNode = gateway.nodeSocketBroken = gateway.directAllowed = false;
    }
  });

  // Close codes: replaced stays down, revoked ends the pairing's life.
  test("replaced and revoked do not reconnect", async () => {
    await node.setMode("station");
    assert.equal(fake.open, 1);
    gateway.socket!.close(4409);
    await until(() => node.getState().link === "replaced");
    assert.equal(fake.open, 0, "a replaced node stops watching");
    node.restartConnection();
    await until(() => node.getState().link === "online" && fake.open === 1);
    gateway.revoke();
    await until(() => node.getState().link === "revoked");
    assert.equal(fake.open, 0, "a revoked node stops watching");
  });

  // What the Gateway sends when the person presses Stop or a call runs out of time.
  const cancel = (requestId: string) => gateway.send({ jsonrpc: "2.0", method: "notifications/cancelled", params: { requestId } });
  const call = (id: string, name: string, args: Record<string, unknown>) =>
    gateway.request("tools/call", { name, arguments: args, _meta: { "com.aion-asa/consent": "ask" } }, id);
  const photo = async () => {
    const reply = gateway.call("camera.snapshot", { target: "camera-back" }, "ask");
    await until(() => node.getState().prompt?.kind === "consent");
    node.answer(true);
    return reply;
  };
  /** The camera must be usable again: not `capability_busy`, nothing left open or on screen. */
  const free = async () => {
    fake.hang = null;
    await until(() => !node.getState().prompt && !node.getState().capture);
    assert.equal(output(await photo()).mime, "image/jpeg");
    assert.equal(fake.open, 0);
  };

  // A black picture is still sent, and said to be black.
  test("black picture is flagged", async () => {
    fake.black = true;
    const reply = await photo();
    assert.equal(output(reply).warning, "picture_black");
    assert.match((reply.result as { content: { text: string }[] }).content[0].text, /black.*lens may be covered/);
  });

  // A browser that never answers must not leave the camera busy.
  for (const hang of ["open", "snapshot"] as const) {
    test(`cancel releases a camera that hangs on ${hang}`, async () => {
      fake.hang = hang;
      const reply = call("c1", "camera.snapshot", { target: "camera-back" });
      await until(() => !!node.getState().prompt);
      node.answer(true);
      await until(() => node.getState().capture?.kind === "photo");
      cancel("c1");
      assert.equal(errorCode(await reply), "timeout");
      assert.equal(gateway.media.length, mediaBefore);
      await free();
    });

    test(`hiding the page releases a camera that hangs on ${hang}`, async () => {
      fake.hang = hang;
      const reply = gateway.call("camera.snapshot", { target: "camera-back" }, "ask");
      await until(() => !!node.getState().prompt);
      node.answer(true);
      await until(() => node.getState().capture?.kind === "photo");
      await node.setVisible(false);
      assert.equal(errorCode(await reply), "not_in_foreground");
      await node.setVisible(true);
      await free();
    });
  }

  // Stop while the question is on screen: the prompt closes and nothing is uploaded.
  test("cancel closes the consent prompt", async () => {
    const reply = call("c2", "camera.snapshot", { target: "camera-back" });
    await until(() => !!node.getState().prompt);
    cancel("c2");
    assert.equal(errorCode(await reply), "timeout");
    assert.equal(node.getState().prompt, null);
    assert.equal(fake.open, 0);
    await free();
  });

  // Cancelling one call must not dismiss the question another one is asking.
  test("cancel leaves another call's prompt", async () => {
    const shown = call("c3", "display.show", { target: "display", text: "Ok?" });
    await until(() => node.getState().prompt?.kind === "display");
    fake.holdRecording = true;
    const spoken = call("c4", "speaker.say", { target: "speaker", text: "x" });
    await spoken;
    cancel("c4");
    await new Promise((r) => setTimeout(r, 50));
    assert.equal(node.getState().prompt?.kind, "display");
    cancel("c3");
    await shown;
    assert.equal(node.getState().prompt, null);
  });

  // Stop while recording: the microphone is released and nothing is uploaded.
  test("cancel stops a recording without uploading", async () => {
    fake.holdRecording = true;
    const uploads = gateway.media.length;
    const reply = call("c5", "mic.record", { target: "mic", seconds: 30 });
    await until(() => !!node.getState().prompt);
    node.answer(true);
    await until(() => node.getState().capture?.kind === "audio");
    cancel("c5");
    assert.equal(errorCode(await reply), "timeout");
    assert.equal(node.getState().capture, null);
    assert.equal(gateway.media.length, uploads);
    fake.holdRecording = false;
    fake.holdRecording = false;
    await free();
    const recorded = gateway.call("mic.record", { target: "mic", seconds: 1 }, "ask");
    await until(() => !!node.getState().prompt);
    node.answer(true);
    assert.equal(output(await recorded).mime, "audio/wav");
    assert.equal(gateway.media.at(-1)!.purpose, undefined);
  });

  // The link drops while a question is open, then comes back.
  test("a lost connection closes the prompt and frees the camera", async () => {
    void gateway.call("camera.snapshot", { target: "camera-back" }, "ask");
    await until(() => !!node.getState().prompt);
    gateway.socket!.close(4401);
    await until(() => !node.getState().prompt);
    await until(() => !!gateway.socket && node.getState().link === "online");
    await free();
  });

  // The question to the agent uses the same "one capture" slot as the camera.
  test("a stopped question frees the camera even if the microphone never answers", async () => {
    fake.hang = "record";
    const host = node.talkHost();
    const cancelled = new AbortController();
    const recording = host.record(new AbortController().signal, cancelled.signal);
    await until(() => node.getState().capture?.kind === "audio");
    cancelled.abort();
    await assert.rejects(recording);
    await free();
  });

  // The manifest says which camera looks where, and both stay usable in station mode.
  test("both cameras are offered in station mode", async () => {
    await node.setMode("station");
    const cameras = (await manifest()).children.filter((c) => c.class === "camera");
    assert.deepEqual(cameras.map((c) => [c.facing, c.state]), [["back", "online"], ["front", "online"]]);
  });

  // A phone runs one camera at a time: the station lets go, the photo is taken, the station resumes.
  test("the other camera borrows the phone from the station", async () => {
    await node.setMode("station");
    fake.opened.length = 0;
    fake.most = 1;
    const reply = await gateway.call("camera.snapshot", { target: "camera-front" }, "granted");
    assert.equal(output(reply).mime, "image/jpeg");
    await until(() => !!node.getState().preview);
    assert.deepEqual(fake.opened, ["user", "environment"]);
    assert.equal(fake.most, 1, "never two cameras at once");
  });

  // Whatever ends the borrowed capture, the station comes back.
  for (const end of ["failure", "cancel", "hidden"] as const) {
    test(`the station resumes after a ${end} on the other camera`, async () => {
      await node.setMode("station");
      fake.hang = end === "failure" ? null : "snapshot";
      if (end === "failure") gateway.media.length = mediaBefore;
      const open = fake.media.openCamera;
      if (end === "failure") {
        fake.media.openCamera = async (facing) => {
          if (facing === "user") throw new DOMException("busy", "NotReadableError");
          return open(facing);
        };
      }
      const reply = call(`b-${end}`, "camera.snapshot", { target: "camera-front" });
      if (end !== "failure") {
        // Station mode, consent not granted: the person is asked.
        await until(() => !!node.getState().prompt);
        node.answer(true);
        await until(() => fake.opened.at(-1) === "user");
        if (end === "cancel") cancel(`b-${end}`);
        else await node.setVisible(false);
      } else {
        await until(() => !!node.getState().prompt);
        node.answer(true);
      }
      assert.ok((await reply).error);
      if (end === "hidden") {
        assert.equal(fake.open, 0, "nothing stays open on a hidden page");
        await node.setVisible(true);
      }
      await until(() => fake.open === 1 && !!node.getState().preview && !node.getState().capture);
      assert.equal(fake.opened.at(-1), "environment");
    });
  }

  // Switching a camera on opens it, which must not happen on top of the station camera.
  test("switching a camera on pauses the station", async () => {
    await node.setEnabled("camera-front", false);
    await node.setMode("station");
    let openWhileAsking = -1;
    fake.media.requestPermission = async () => void (openWhileAsking = fake.open);
    await node.setEnabled("camera-front", true);
    assert.equal(openWhileAsking, 0);
    await until(() => fake.open === 1);
  });

  const burst = (id: string, args: Record<string, unknown> = {}) =>
    call(id, "camera.burst", { target: "camera-back", seconds: 2, count: 5, ...args });
  /** Allows the observation and waits until it is running. */
  const allow = async () => {
    await until(() => !!node.getState().prompt);
    node.answer(true);
    await until(() => !!node.getState().capture?.endsAt);
  };
  const frames = (reply: JsonRpcMessage) => output(reply).frames as { mediaId: string; offsetMs: number }[];

  // One question, then pictures spread over the time, first at 0 and last at the end.
  test("burst asks once and sends evenly spaced pictures", async () => {
    const reply = burst("w1");
    await until(() => !!node.getState().prompt);
    assert.equal((node.getState().prompt as { seconds?: number }).seconds, 2);
    assert.equal(fake.open, 0);
    await allow();
    const result = await reply;
    assert.equal(node.getState().prompt, null);
    const offsets = frames(result).map((f) => f.offsetMs);
    assert.equal(offsets.length, 5);
    offsets.forEach((offset, i) => assert.ok(Math.abs(offset - i * 500) < 250, `picture ${i} at ${offset}`));
    assert.equal(output(result).seconds, 2);
    assert.equal(output(result).partial, undefined);
    assert.equal(gateway.media.length - mediaBefore, 5);
    assert.equal(fake.open, 0);
  });

  // Stop on the phone, leaving the page or a dead camera: what was seen is still sent.
  for (const end of ["stop", "hidden", "lost"] as const) {
    test(`burst ends as partial on ${end}`, async () => {
      const reply = burst(`w-${end}`, { seconds: 4, count: 9 });
      await allow();
      await until(() => gateway.media.length - mediaBefore >= 2);
      if (end === "stop") node.stopWatching();
      else if (end === "hidden") await node.setVisible(false);
      else fake.unplugged = true;
      const result = await reply;
      assert.equal(output(result).partial, true);
      assert.ok(frames(result).length >= 2 && frames(result).length < 9);
      assert.ok((output(result).seconds as number) < 4);
      assert.equal(node.getState().capture, null);
      assert.equal(fake.open, 0);
    });
  }

  // Stop in chat, the privacy pause: an error, and nothing more leaves the phone.
  for (const end of ["cancel", "pause"] as const) {
    test(`burst uploads nothing more after ${end}`, async () => {
      const reply = burst(`x-${end}`, { seconds: 4, count: 9 });
      await allow();
      await until(() => gateway.media.length - mediaBefore >= 1);
      if (end === "cancel") cancel(`x-${end}`);
      else await node.setPaused(true);
      assert.equal(errorCode(await reply), end === "cancel" ? "timeout" : "privacy_mode");
      const sent = gateway.media.length;
      await new Promise((r) => setTimeout(r, 600));
      assert.equal(gateway.media.length, sent);
      assert.equal(node.getState().capture, null);
      assert.equal(fake.open, 0);
    });
  }

  // Stopped before there is anything to compare: a refusal, not a result.
  test("burst stopped at once is declined", async () => {
    const reply = burst("w2", { seconds: 4, count: 2 });
    await allow();
    node.stopWatching();
    assert.equal(errorCode(await reply), "user_declined");
  });

  // Station mode with consent granted: no question; the other camera borrows the phone.
  test("burst from the other camera in station mode", async () => {
    await node.setMode("station");
    fake.most = 1;
    const reply = await gateway.call("camera.burst", { target: "camera-front", seconds: 1, count: 2 }, "granted");
    assert.equal(frames(reply).length, 2);
    await until(() => fake.open === 1 && !!node.getState().preview);
    assert.equal(fake.most, 1);
  });
});
