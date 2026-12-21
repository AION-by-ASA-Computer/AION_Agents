// Byte-level behaviour against the protocol vectors, plus backoff, events, detection and WAV.

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { runInNewContext } from "node:vm";

import { base64url, decodeFrame, encodeFrame, fromHex, signingHost, signingInput, toHex } from "../codec.ts";
import { backoffMs } from "../connection.ts";
import { Analyzer, EdgeDetector } from "../detection/analyzer.ts";
import { EVENT_BUFFER_SIZE, EventHub } from "../events.ts";
import { checkApiBase, GatewayError, generateNodeKey, pairNode } from "../http.ts";
import type { JsonRpcMessage } from "../protocol.ts";
import { MemoryNodeStore } from "../store.ts";
import { encodeWav } from "../wav.ts";

const vectors = JSON.parse(readFileSync(new URL("./vectors/basic.json", import.meta.url), "utf8"));

// The binary media frame encodes and decodes exactly as the vector says.
test("binary frame matches the vector", () => {
  const { payloadHex, encodedHex, ...fields } = vectors.frame;
  assert.equal(toHex(encodeFrame({ ...fields, payload: fromHex(payloadHex) })), encodedHex);
  const decoded = decodeFrame(fromHex(encodedHex))!;
  assert.deepEqual({ ...decoded, payload: toHex(decoded.payload) }, { ...fields, payload: payloadHex });
});

// Unknown versions and truncated frames are dropped.
test("bad frames are dropped", () => {
  const frame = fromHex(vectors.frame.encodedHex);
  frame[0] = 2;
  assert.equal(decodeFrame(frame), null);
  assert.equal(decodeFrame(new Uint8Array(15)), null);
});

// The signed bytes and the host rule of the session challenge.
test("signing input matches the vector", () => {
  const { nodeId, host, nonce, utf8Hex } = vectors.signingInput;
  assert.equal(toHex(signingInput(nodeId, host, nonce)), utf8Hex);
  assert.equal(signingHost("https://AION.example.com:443/api"), "aion.example.com");
  assert.equal(signingHost("http://localhost:8001"), "localhost:8001");
  assert.equal(base64url(new Uint8Array([251, 255])), "-_8");
});

// Only TLS or loopback API bases are accepted.
test("plain HTTP is refused except on loopback", () => {
  assert.equal(checkApiBase("https://host/api/"), "https://host/api");
  assert.equal(checkApiBase("http://127.0.0.1:8001"), "http://127.0.0.1:8001");
  assert.throws(() => checkApiBase("http://192.168.1.10:8001"));
});

// The private key cannot be read back and the public JWK has no private member.
test("node key is non-extractable", async () => {
  const { privateKey, publicJwk } = await generateNodeKey();
  assert.equal(privateKey.extractable, false);
  assert.deepEqual(Object.keys(publicJwk).sort(), ["crv", "kty", "x", "y"]);
  await assert.rejects(crypto.subtle.exportKey("jwk", privateKey));
});

// Reconnection delays stay between 1 and 60 seconds.
test("backoff is full jitter within 1..60 s", () => {
  assert.equal(backoffMs(0, () => 0.99), 1000);
  assert.equal(backoffMs(10, () => 0), 1000);
  assert.equal(backoffMs(20, () => 1), 60_000);
});

// Enter needs 3 of the last 5 positives; leave needs 5 quiet seconds.
test("hysteresis emits edges only", () => {
  const edge = new EdgeDetector();
  assert.deepEqual(
    [true, false, true, false, true, true].map((p, i) => edge.push(p, i * 500)),
    [null, null, null, null, "enter", null],
  );
  assert.equal(edge.push(false, 2500 + 4999), null);
  assert.equal(edge.push(false, 2500 + 5000), "leave");
  assert.equal(edge.push(false, 20_000), null);
});

// A person who stands still keeps being checked and is not reported as gone.
test("analyzer keeps confirming a still person", () => {
  const analyzer = new Analyzer();
  const person = { count: 1, confidence: 0.9 };
  assert.equal(analyzer.forceDetect, false);
  const names = [0, 1, 2].flatMap((i) => analyzer.push({ score: 0.1, moving: true, persons: person }, i * 500));
  assert.deepEqual(names.map((e) => e.name), ["vision.motion", "vision.person_entered"]);
  for (let i = 3; i < 30; i++) {
    assert.equal(analyzer.forceDetect, true);
    analyzer.push({ score: 0, moving: false, persons: person }, i * 500);
  }
  assert.equal(analyzer.personPresent, true);
});

// The frame differencing of the worker: identical frames score 0, changed pixels are counted.
test("worker motion score", () => {
  const source = readFileSync(new URL("../../../public/vision/detector-worker.js", import.meta.url), "utf8");
  const sandbox: Record<string, unknown> = { self: {}, URL };
  runInNewContext(`${source}\nthis.score = motionScore;`, sandbox);
  const score = sandbox.score as (a: Uint8Array, b: Uint8Array) => number;
  const still = new Uint8Array(16);
  const half = new Uint8Array(16).fill(200, 0, 8);
  assert.equal(score(still, still), 0);
  assert.equal(score(still, half), 0.5);
});

// Buffered events are replayed after the cursor, filtered by age, and truncation is reported.
test("events replay after the cursor", async () => {
  const hub = new EventHub(new MemoryNodeStore());
  for (let i = 0; i < EVENT_BUFFER_SIZE + 5; i++) {
    await hub.emit({ name: "vision.motion", target: "camera-back", data: { i } });
  }
  const sent: JsonRpcMessage[] = [];
  const send = (m: JsonRpcMessage) => void sent.push(m);
  const args = { target: "camera-back" };

  await hub.subscribe("s1", "vision.motion", args, "2", undefined, send);
  assert.equal(sent[0].params!.truncated, true);
  assert.equal(sent.length, 1 + EVENT_BUFFER_SIZE);
  assert.deepEqual(sent[0].params!._meta, { "io.modelcontextprotocol/subscriptionId": "s1" });
  hub.unsubscribe("s1");

  sent.length = 0;
  await hub.subscribe("s2", "vision.motion", args, String(EVENT_BUFFER_SIZE + 3), undefined, send);
  assert.equal(sent[0].params!.truncated, false);
  assert.deepEqual(sent.slice(1).map((m) => m.params!.cursor), [String(EVENT_BUFFER_SIZE + 4), String(EVENT_BUFFER_SIZE + 5)]);
  hub.unsubscribe("s2");

  // A null cursor means "from now on".
  sent.length = 0;
  await hub.subscribe("s3", "vision.motion", args, null, undefined, send);
  assert.equal(sent.length, 1);
  hub.reset();
});

// The WAV header describes the samples that follow.
test("wav encoder", () => {
  const wav = encodeWav(new Float32Array([0, 1, -1]), 16_000);
  const view = new DataView(wav.buffer);
  assert.equal(String.fromCharCode(...wav.slice(0, 4), ...wav.slice(8, 12)), "RIFFWAVE");
  assert.equal(view.getUint32(24, true), 16_000);
  assert.equal(view.getUint32(40, true), 6);
  assert.equal(view.getInt16(46, true), 0x7fff);
});

// A pair response must not move the Node to another origin; Retry-After is read from errors.
test("pair response stays on the origin that was called", async () => {
  const reply = (status: number, body: unknown, headers = {}) => async () =>
    new Response(JSON.stringify(body), { status, headers });
  const request = { code: "c", nodeName: "n" } as Parameters<typeof pairNode>[2];
  const moved = reply(200, { nodeId: "n1", confirmationCode: "123456", apiBase: "https://evil.example/api" });
  await assert.rejects(pairNode(moved, "https://host/api", request), { code: "origin_mismatch" });
  const busy = reply(429, { detail: { code: "rate_limited" } }, { "Retry-After": "7" });
  await assert.rejects(pairNode(busy, "https://host/api", request), (e: GatewayError) => e.retryAfterMs === 7000);
});
