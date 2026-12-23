/**
 * The MCP server half of the Node: answers the JSON-RPC requests the Gateway
 * sends over the socket (discover, tools, events). It knows nothing about the
 * browser — what the devices do is delegated to a `DeviceHost`.
 */

import {
  AdlError,
  CONSENT_META,
  DEVICE_EXTENSION,
  EVENTS_EXTENSION,
  MCP_VERSION,
  RPC_INTERNAL,
  RPC_INVALID_PARAMS,
  RPC_METHOD_NOT_FOUND,
  rpcCodeFor,
  type JsonRpcId,
  type JsonRpcMessage,
  type Manifest,
} from "./protocol.ts";
import { FRAMES_CLOSE, FRAMES_OPEN, framesRequest, MEDIA_TICKET, type FramesRequest } from "./frames.ts";
import type { EventHub, StreamArgs } from "./events.ts";

export type Consent = "granted" | "ask";
export type ToolContext = { consent: Consent; signal: AbortSignal };
export type ToolOutput = { structuredContent: Record<string, unknown>; text: string };

export interface DeviceHost {
  getManifest(): Manifest;
  /** Throws `AdlError` for refusals the Gateway must understand. */
  callTool(name: string, target: string, args: Record<string, unknown>, context: ToolContext): Promise<ToolOutput>;
  /** AION Node wants pictures: returns the new stream's id. Throws `AdlError` when it may not. */
  openFrames(request: FramesRequest): number;
  /** Ends the stream with this id, or any stream; nothing is announced. */
  closeFrames(streamId?: number): void;
  /** The phone's own ticket, for AION Node to upload an event's picture with. */
  mediaTicket(): Promise<string>;
}

/** A tool argument out of range: answered as JSON-RPC "invalid params". */
export class InvalidArguments extends Error {}

type Send = (message: JsonRpcMessage) => void;

/** Tool schemas, minus `target` which is filled from the manifest. */
const TOOLS: Record<string, { description: string; properties: Record<string, unknown>; required?: string[] }> = {
  "device.status": { description: "State, battery, network and permissions of a child device.", properties: {} },
  "camera.snapshot": {
    description: "Take one photo and return its media id.",
    properties: { maxWidth: { type: "integer", minimum: 64, maximum: 4096 } },
  },
  "camera.burst": {
    description: "Take several photos spread evenly over some seconds and return their media ids.",
    properties: {
      seconds: { type: "integer", minimum: 1, maximum: 30 },
      count: { type: "integer", minimum: 2, maximum: 16 },
      maxWidth: { type: "integer", minimum: 64, maximum: 4096 },
    },
    required: ["seconds", "count"],
  },
  "mic.transcribe": {
    description: "Listen for a number of seconds and return the words understood.",
    properties: { seconds: { type: "integer", minimum: 1, maximum: 60 }, language: { type: "string" } },
    required: ["seconds"],
  },
  "mic.record": {
    description: "Record audio for a number of seconds and return its media id.",
    properties: { seconds: { type: "integer", minimum: 1, maximum: 60 } },
    required: ["seconds"],
  },
  "speaker.say": {
    description: "Say a sentence out loud.",
    properties: { text: { type: "string", maxLength: 1000 }, language: { type: "string" } },
    required: ["text"],
  },
  "speaker.play": {
    description: "Play a sound made by the server.",
    properties: { mediaPath: { type: "string" } },
    required: ["mediaPath"],
  },
  "display.show": {
    description: "Show a message or question on the screen and return the person's choice.",
    properties: {
      text: { type: "string" },
      options: { type: "array", items: { type: "string" }, maxItems: 4 },
      timeoutSec: { type: "integer", minimum: 1, maximum: 600 },
    },
    required: ["text"],
  },
};

const EVENT_DESCRIPTIONS: Record<string, string> = {
  "vision.motion": "Movement started or ended in front of the camera.",
};

export class NodeServer {
  private host: DeviceHost;
  private hub: EventHub;
  private calls = new Map<JsonRpcId, AbortController>();

  constructor(host: DeviceHost, hub: EventHub) {
    this.host = host;
    this.hub = hub;
  }

  /** Socket closed: nothing in flight can be answered any more. */
  reset(): void {
    for (const controller of this.calls.values()) controller.abort(new AdlError("offline"));
    this.calls.clear();
    this.hub.reset();
    this.host.closeFrames();
  }

  async handle(message: JsonRpcMessage, send: Send): Promise<void> {
    const { id, method, params = {} } = message;
    if (!method) return;
    if (method === "notifications/cancelled") {
      const requestId = params.requestId as JsonRpcId;
      if (!this.hub.unsubscribe(requestId)) this.calls.get(requestId)?.abort(new AdlError("timeout", "cancelled"));
      return;
    }
    if (id === undefined) return;

    const reply = (result: Record<string, unknown>) =>
      send({ jsonrpc: "2.0", id, result: { resultType: "complete", ...result } });
    const fail = (code: number, text: string, data?: unknown) =>
      send({ jsonrpc: "2.0", id, error: { code, message: text, data } });

    try {
      switch (method) {
        case "server/discover":
          return reply(this.discover());
        case "tools/list":
          return reply({ tools: this.listTools() });
        case "tools/call":
          return await this.callTool(id, params, reply, fail);
        case "events/list":
          return reply({ events: this.listEvents() });
        case "events/stream":
          return await this.stream(id, params, send, fail);
        case FRAMES_OPEN:
          return reply({ streamId: this.host.openFrames(framesRequest(params)) });
        case FRAMES_CLOSE:
          this.host.closeFrames(Number(params.streamId));
          return reply({});
        case MEDIA_TICKET:
          return reply({ ticket: await this.host.mediaTicket() });
        default:
          return fail(RPC_METHOD_NOT_FOUND, `unknown method ${method}`);
      }
    } catch (error) {
      if (error instanceof AdlError) {
        return fail(rpcCodeFor(error.adlCode), error.message, { adlCode: error.adlCode });
      }
      if (error instanceof InvalidArguments) return fail(RPC_INVALID_PARAMS, error.message);
      // Internal details stay on the phone: they could carry anything.
      return fail(RPC_INTERNAL, "internal error");
    }
  }

  private discover(): Record<string, unknown> {
    const manifest = this.host.getManifest();
    return {
      supportedVersions: [MCP_VERSION],
      capabilities: {
        tools: {},
        extensions: { [EVENTS_EXTENSION]: {}, [DEVICE_EXTENSION]: manifest },
      },
      // Devices change with the person's choices: never cache, never share.
      ttlMs: 0,
      cacheScope: "private",
      _meta: { "io.modelcontextprotocol/serverInfo": manifest.software },
    };
  }

  private listTools() {
    const { children } = this.host.getManifest();
    return Object.entries(TOOLS).flatMap(([name, tool]) => {
      const targets = children.filter((child) => name in child.capabilities).map((child) => child.id);
      if (targets.length === 0) return [];
      return {
        name,
        description: tool.description,
        inputSchema: {
          type: "object",
          properties: { target: { type: "string", enum: targets }, ...tool.properties },
          required: ["target", ...(tool.required ?? [])],
        },
      };
    });
  }

  private listEvents() {
    const names = new Set(this.host.getManifest().children.flatMap((child) => child.events));
    return [...names].map((name) => ({
      name,
      description: EVENT_DESCRIPTIONS[name] ?? name,
      delivery: ["push"],
      inputSchema: {
        type: "object",
        properties: {
          target: { type: "string" },
          minConfidence: { type: "number" },
          attach: { type: "string", enum: ["snapshot"] },
        },
        required: ["target"],
      },
      payloadSchema: {
        type: "object",
        properties: { target: { type: "string" }, media: { type: "array" }, mediaError: { type: "string" } },
        required: ["target", "media"],
      },
    }));
  }

  private async callTool(
    id: JsonRpcId,
    params: Record<string, unknown>,
    reply: (result: Record<string, unknown>) => void,
    fail: (code: number, message: string, data?: unknown) => void,
  ) {
    const name = String(params.name ?? "");
    const args = (params.arguments ?? {}) as Record<string, unknown>;
    if (!(name in TOOLS)) return fail(RPC_INVALID_PARAMS, `unknown tool ${name}`);
    if (typeof args.target !== "string") return fail(RPC_INVALID_PARAMS, "target is required");
    if (this.calls.size >= this.host.getManifest().limits.maxConcurrentCalls) throw new AdlError("capability_busy");

    // Anything but an explicit "granted" means the person has to be asked.
    const meta = (params._meta ?? {}) as Record<string, unknown>;
    const consent: Consent = meta[CONSENT_META] === "granted" ? "granted" : "ask";
    const controller = new AbortController();
    this.calls.set(id, controller);
    try {
      const output = await this.host.callTool(name, args.target, args, { consent, signal: controller.signal });
      reply({ content: [{ type: "text", text: output.text }], structuredContent: output.structuredContent });
    } finally {
      // After a reconnect the same id may already belong to a newer call.
      if (this.calls.get(id) === controller) this.calls.delete(id);
    }
  }

  private async stream(
    id: JsonRpcId,
    params: Record<string, unknown>,
    send: Send,
    fail: (code: number, message: string, data?: unknown) => void,
  ) {
    const name = String(params.name ?? "");
    const args = (params.arguments ?? {}) as StreamArgs;
    if (!(name in EVENT_DESCRIPTIONS)) return fail(RPC_INVALID_PARAMS, `unknown event ${name}`);
    const child = this.host.getManifest().children.find((c) => c.id === args.target);
    if (!child || child.class !== "camera") throw new AdlError("unknown_target");
    await this.hub.subscribe(
      id,
      name,
      args,
      typeof params.cursor === "string" ? params.cursor : null,
      typeof params.maxAgeMs === "number" ? params.maxAgeMs : undefined,
      send,
    );
  }
}
