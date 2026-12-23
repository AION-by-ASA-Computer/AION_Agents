/**
 * Stand-in for the backend device endpoints (ADL sections 2 and 3), used by the
 * tests and by `pnpm mock:devices` to try the phone page. It really checks the
 * signature, the single-use nonce and the media hash, so a client bug shows up
 * here. It also answers "talk to the agent" (`/v1/devices/talk`) with a scripted
 * turn: transcribing, running, then done. In memory, localhost only: never deploy it.
 */

import { createHash, randomBytes, randomInt, webcrypto } from "node:crypto";
import { createServer, type IncomingMessage, type ServerResponse } from "node:http";
import type { AddressInfo } from "node:net";
import { WebSocketServer, type WebSocket } from "ws";

import type { JsonRpcMessage } from "../protocol.ts";

type Node = {
  nodeId: string;
  publicKey: webcrypto.JsonWebKey;
  name: string;
  status: "pending" | "approved" | "revoked";
  confirmationCode: string;
};

export type Media = { mediaId: string; target: string; mime: string; bytes: Buffer; purpose?: string };

// Obviously fake, built so that secret scanners do not flag it.
const CODE = `aiondev_mocklook_${"0".repeat(28)}`;

export class MockGateway {
  readonly nodes = new Map<string, Node>();
  readonly media: Media[] = [];
  /** Everything the Node sent over the socket, in order. */
  readonly received: JsonRpcMessage[] = [];
  readonly pairingCode = CODE;
  socket: WebSocket | null = null;
  /** Phones go through AION Node: sessions say `nodePath`, `/node` relays. */
  useNode = false;
  /** The Node is set but does not answer. */
  nodeDown = false;
  /** Sign-in works through `/node`, the WebSocket does not (a proxy without upgrade). */
  nodeSocketBroken = false;
  /** Accept a direct WebSocket although phones are set to use the Node. */
  directAllowed = false;
  socketPath = "";
  /** Camera pictures received. */
  pictures = 0;
  apiBase = "";

  /** "Talk to the agent": what `GET /v1/devices/talk` answers. */
  talk = {
    available: true,
    reason: undefined as string | undefined,
    agents: [{ slug: "assistant", name: "Assistant" }] as { slug: string; name: string; transcription?: "device" | "server"; available?: boolean; reason?: string }[],
  };
  /** Which form of question the microphone engine asks for, for agents that do not say their own. */
  transcription: "device" | "server" = "server";
  /** Questions started, oldest first. */
  readonly turns: { turnId: string; agent: string; mediaId?: string; text?: string; conversationId: string; polls: number; stopped: boolean }[] = [];
  /** How many polls a turn stays in each state before it is done. */
  talkDelay = 1;
  transcript = "What do you see?";
  answer = "I see a desk with a laptop.";
  /** Sounds served to `speaker.play`, by media id. */
  readonly sounds = new Map<string, { type: string; bytes: Buffer }>();
  /** Set to have finished turns speak with the server's voice. */
  speech: { seq: number; mediaPath: string; text: string }[] | undefined;

  private nonces = new Map<string, string>();
  /** Tests set this to make the next upload answer 401 invalid_ticket. */
  expireNextUpload = false;
  private tickets = new Map<string, string>();
  private pending = new Map<string, (message: JsonRpcMessage) => void>();
  private waiters: { match: (m: JsonRpcMessage) => boolean; resolve: (m: JsonRpcMessage) => void }[] = [];
  private requestId = 0;
  private http = createServer((req, res) => void this.route(req, res));
  private sockets = new WebSocketServer({
    noServer: true,
    handleProtocols: (protocols) => (protocols.has("adl.v1") ? "adl.v1" : false),
  });

  /** `publicUrl` is what a phone behind a TLS proxy uses to reach this mock. */
  async listen(port = 0, publicUrl?: string): Promise<string> {
    this.http.on("upgrade", (req, socket, head) => {
      const offered = String(req.headers["sec-websocket-protocol"] ?? "").split(",").map((p) => p.trim());
      const ticket = offered.find((p) => p.startsWith("adl.ticket."))?.slice("adl.ticket.".length);
      const nodeId = ticket && this.tickets.get(ticket);
      if (this.nodeSocketBroken && req.url?.startsWith("/node/")) return void socket.destroy();
      this.sockets.handleUpgrade(req, socket, head, (ws) => {
        if (!nodeId || (req.url !== `${this.useNode && !this.nodeDown ? "/node" : ""}/v1/devices/connect` &&
          !(this.directAllowed && req.url === "/v1/devices/connect"))) return ws.close(4401);
        this.socketPath = req.url;
        this.socket?.close(4409);
        this.socket = ws;
        ws.on("message", (data, isBinary) => {
          if (isBinary) this.pictures++;
          else this.onMessage(String(data));
        });
        ws.on("close", () => {
          if (this.socket === ws) this.socket = null;
        });
      });
    });
    await new Promise<void>((resolve) => this.http.listen(port, "127.0.0.1", resolve));
    this.apiBase = publicUrl ?? `http://localhost:${(this.http.address() as AddressInfo).port}`;
    return this.apiBase;
  }

  async close(): Promise<void> {
    this.socket?.terminate();
    this.sockets.close();
    this.http.closeAllConnections();
    await new Promise((resolve) => this.http.close(resolve));
  }

  approve(): void {
    for (const node of this.nodes.values()) node.status = "approved";
  }

  revoke(): void {
    for (const node of this.nodes.values()) node.status = "revoked";
    this.socket?.close(4403);
  }

  /** Sends a request to the connected Node and resolves with its response. */
  request(method: string, params: Record<string, unknown> = {}, id = `m${++this.requestId}`): Promise<JsonRpcMessage> {
    return new Promise((resolve, reject) => {
      if (!this.socket) return reject(new Error("no node connected"));
      this.pending.set(id, resolve);
      this.send({ jsonrpc: "2.0", id, method, params: { ...params, _meta: { ...this.meta(), ...(params._meta as object) } } });
    });
  }

  call(name: string, args: Record<string, unknown>, consent?: "granted" | "ask") {
    return this.request("tools/call", {
      name,
      arguments: args,
      _meta: consent ? { "com.aion-asa/consent": consent } : {},
    });
  }

  send(message: JsonRpcMessage): void {
    this.socket?.send(JSON.stringify(message));
  }

  /** First message, past or future, matching the predicate. */
  waitFor(match: (message: JsonRpcMessage) => boolean): Promise<JsonRpcMessage> {
    const seen = this.received.find(match);
    if (seen) return Promise.resolve(seen);
    return new Promise((resolve) => this.waiters.push({ match, resolve }));
  }

  private meta() {
    return {
      "io.modelcontextprotocol/protocolVersion": "2026-07-28",
      "io.modelcontextprotocol/clientInfo": { name: "mock-gateway", version: "0" },
      "io.modelcontextprotocol/clientCapabilities": {},
    };
  }

  private onMessage(text: string) {
    const message = JSON.parse(text) as JsonRpcMessage;
    this.received.push(message);
    if (message.id !== undefined && !message.method) {
      this.pending.get(String(message.id))?.(message);
      this.pending.delete(String(message.id));
    }
    this.waiters = this.waiters.filter((w) => {
      if (!w.match(message)) return true;
      w.resolve(message);
      return false;
    });
  }

  private async route(req: IncomingMessage, res: ServerResponse) {
    res.setHeader("Access-Control-Allow-Origin", req.headers.origin ?? "*");
    res.setHeader("Access-Control-Allow-Headers", "authorization, content-type, x-adl-sha256, x-adl-target, x-adl-purpose");
    res.setHeader("Access-Control-Allow-Methods", "GET, POST, OPTIONS");
    if (req.method === "OPTIONS") return res.writeHead(204).end();

    const chunks: Buffer[] = [];
    for await (const chunk of req) chunks.push(chunk as Buffer);
    const raw = Buffer.concat(chunks);
    const reply = (status: number, body: unknown) => {
      res.writeHead(status, { "Content-Type": "application/json" }).end(JSON.stringify(body));
    };
    const fail = (status: number, code: string) => reply(status, { detail: { code, message: code } });

    // The relay of AION Node, or its absence.
    if (req.url?.startsWith("/node/")) {
      // No route at all: a bare 404, without the error body of AION.
      if (!this.useNode) return void res.writeHead(404).end();
      if (this.nodeDown) return void res.writeHead(502).end();
      req.url = req.url.slice("/node".length);
    }

    if (req.url === "/v1/devices/media") {
      const ticket = req.headers.authorization?.replace("Bearer ", "") ?? "";
      if (!this.tickets.has(ticket) || this.expireNextUpload) {
        this.expireNextUpload = false;
        return fail(401, "invalid_ticket");
      }
      if (createHash("sha256").update(raw).digest("hex") !== req.headers["x-adl-sha256"]) {
        return fail(400, "hash_mismatch");
      }
      const media = {
        mediaId: `med_${this.media.length + 1}`,
        target: String(req.headers["x-adl-target"]),
        mime: String(req.headers["content-type"]),
        bytes: raw,
        purpose: req.headers["x-adl-purpose"]?.toString(),
      };
      this.media.push(media);
      return reply(200, { mediaId: media.mediaId, expiresAt: new Date(Date.now() + 3_600_000).toISOString() });
    }

    if (req.method === "GET" && req.url?.startsWith("/v1/devices/media/")) {
      const ticket = req.headers.authorization?.replace("Bearer ", "") ?? "";
      if (!this.tickets.has(ticket)) return fail(401, "invalid_ticket");
      const sound = this.sounds.get(req.url.slice("/v1/devices/media/".length));
      if (!sound) return fail(404, "media_not_found");
      return void res.writeHead(200, { "Content-Type": sound.type }).end(sound.bytes);
    }

    if (req.url?.startsWith("/v1/devices/talk")) {
      const ticket = req.headers.authorization?.replace("Bearer ", "") ?? "";
      if (!this.tickets.has(ticket)) return fail(401, "invalid_ticket");
      const [, turnId, action] = /^\/v1\/devices\/talk(?:\/([^/]+))?(?:\/(stop))?$/.exec(req.url) ?? [];
      const engine = (slug: string) => this.talk.agents.find((a) => a.slug === slug)?.transcription ?? this.transcription;
      if (!turnId && req.method === "GET") {
        const agents = this.talk.agents.map((a) => ({ available: true, ...a, transcription: engine(a.slug) }));
        return reply(200, { ...this.talk, agents });
      }
      if (!turnId) {
        const request = JSON.parse(raw.toString()) as { agent: string; mediaId?: string; text?: string; conversationId?: string };
        if ((request.text !== undefined) !== (engine(request.agent) === "device")) {
          return reply(409, { detail: { code: "speech_engine_changed", transcription: engine(request.agent) } });
        }
        if (!this.talk.agents.some((a) => a.slug === request.agent)) return fail(403, "talk_unavailable");
        if (this.turns.some((t) => !t.stopped && t.polls <= this.talkDelay * 2)) return fail(409, "capability_busy");
        const turn = {
          turnId: `turn_${this.turns.length + 1}`,
          agent: request.agent,
          mediaId: request.mediaId,
          text: request.text,
          conversationId: request.conversationId ?? `conv_${this.turns.length + 1}`,
          polls: 0,
          stopped: false,
        };
        this.turns.push(turn);
        return reply(202, { turnId: turn.turnId, conversationId: turn.conversationId });
      }
      const turn = this.turns.find((t) => t.turnId === turnId);
      if (!turn) return fail(404, "turn_not_found");
      if (action) {
        turn.stopped = true;
        return reply(200, { ok: true });
      }
      const poll = turn.polls++;
      if (poll < this.talkDelay) return reply(200, { state: "transcribing" });
      if (poll < this.talkDelay * 2) return reply(200, { state: "running", transcript: this.transcript });
      const spoken = this.speech ? { speech: this.speech, speechState: "done" } : {};
      return reply(200, { state: "done", transcript: this.transcript, text: this.answer, ...spoken });
    }

    const body = raw.length ? (JSON.parse(raw.toString()) as Record<string, string & Record<string, string>>) : {};

    switch (req.url) {
      case "/v1/devices/pair": {
        if (body.code !== CODE || "d" in body.publicKey) return fail(400, "invalid_pairing_code");
        const node: Node = {
          nodeId: `node_${randomBytes(4).toString("hex")}`,
          publicKey: body.publicKey as webcrypto.JsonWebKey,
          name: body.nodeName,
          status: "pending",
          confirmationCode: String(randomInt(100_000, 1_000_000)),
        };
        this.nodes.set(node.nodeId, node);
        return reply(200, {
          nodeId: node.nodeId,
          status: node.status,
          confirmationCode: node.confirmationCode,
          apiBase: this.apiBase,
        });
      }
      case "/v1/devices/session/challenge":
      case "/v1/devices/session": {
        const node = this.nodes.get(body.nodeId);
        if (!node) return fail(404, "unknown_node");
        if (node.status === "pending") return fail(409, "pending_approval");
        if (node.status === "revoked") return fail(410, "revoked");
        if (req.url.endsWith("challenge")) {
          const nonce = randomBytes(16).toString("base64url");
          this.nonces.set(node.nodeId, nonce);
          return reply(200, { nonce, expiresInSec: 60 });
        }
        const valid = await this.verify(node, body.nonce, body.signature);
        this.nonces.delete(node.nodeId);
        if (!valid) return fail(401, "invalid_signature");
        const ticket = `adlt_${randomBytes(24).toString("base64url")}`;
        this.tickets.set(ticket, node.nodeId);
        // While the Node is not there the server says to stay direct.
        return reply(200, { ticket, expiresInSec: 600, nodePath: this.useNode && !this.nodeDown ? "/node" : null });
      }
      default:
        return fail(404, "not_found");
    }
  }

  private async verify(node: Node, nonce: string, signature: string): Promise<boolean> {
    if (this.nonces.get(node.nodeId) !== nonce) return false;
    const key = await webcrypto.subtle.importKey(
      "jwk",
      node.publicKey,
      { name: "ECDSA", namedCurve: "P-256" },
      false,
      ["verify"],
    );
    const host = new URL(this.apiBase).host;
    return webcrypto.subtle.verify(
      { name: "ECDSA", hash: "SHA-256" },
      key,
      Buffer.from(signature, "base64url"),
      new TextEncoder().encode(`adl.v1\n${node.nodeId}\n${host}\n${nonce}`),
    );
  }
}
