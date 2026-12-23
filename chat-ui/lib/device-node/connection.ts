/**
 * The Node's single outbound connection to the Gateway (ADL sections 2.2–3):
 * challenge → ticket → WebSocket, JSON-RPC pumping into the `NodeServer`, and
 * reconnection with full-jitter backoff according to the close code.
 */

import { decodeFrame } from "./codec.ts";
import { GatewayError, nodeFailed, nodeWorked, openSession, type FetchLike } from "./http.ts";
import { MAX_TEXT_FRAME_BYTES, SUBPROTOCOL, type JsonRpcMessage } from "./protocol.ts";
import type { NodeServer } from "./server.ts";
import type { Identity } from "./store.ts";

export type LinkStatus =
  | "stopped"
  | "connecting"
  | "online"
  | "waiting"
  | "pending_approval"
  | "replaced"
  | "revoked"
  | "unknown_node";

export const CLOSE_BAD_TICKET = 4401;
export const CLOSE_REVOKED = 4403;
export const CLOSE_REPLACED = 4409;
export const CLOSE_RATE_LIMITED = 4429;
export const CLOSE_MAINTENANCE = 4503;
/** Browsers may only send 1000 or 3000–4999, so "too big" cannot be the standard 1009. */
export const CLOSE_TOO_BIG = 4009;

const MIN_BACKOFF_MS = 1_000;
const MAX_BACKOFF_MS = 60_000;
/** A socket that lived this long counts as healthy and resets the backoff. */
const STABLE_MS = 10_000;
const APPROVAL_POLL_MS = 3_000;
const APPROVAL_POLL_MAX_MS = 15_000;

/** Full jitter between 1 s and an exponentially growing ceiling capped at 60 s. */
export function backoffMs(attempt: number, random: () => number = Math.random): number {
  const ceiling = Math.min(MAX_BACKOFF_MS, MIN_BACKOFF_MS * 2 ** attempt);
  return MIN_BACKOFF_MS + random() * (ceiling - MIN_BACKOFF_MS);
}

type Options = {
  identity: Identity;
  fetchImpl: FetchLike;
  server: NodeServer;
  onStatus: (status: LinkStatus) => void;
  WebSocketImpl?: typeof WebSocket;
  onMoved?: (identity: Identity) => unknown;
};

export class NodeConnection {
  private options: Options;
  private socket: WebSocket | null = null;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private attempt = 0;
  private running = false;
  /** Bumped by stop/start so that callbacks of an older attempt are ignored. */
  private generation = 0;
  private ticket: { value: string; expiresAt: number } | null = null;
  private ticketRequest: Promise<string> | null = null;
  status: LinkStatus = "stopped";

  constructor(options: Options) {
    this.options = options;
  }

  start(): void {
    if (this.running) return;
    this.running = true;
    this.attempt = 0;
    void this.connect(++this.generation);
  }

  stop(status: LinkStatus = "stopped"): void {
    this.running = false;
    this.generation++;
    if (this.timer) clearTimeout(this.timer);
    this.timer = null;
    this.socket?.close(1000);
    this.socket = null;
    this.options.server.reset();
    this.setStatus(status);
  }

  /** Drops the socket and dials again at once (network back, app in front again). */
  reconnect(): void {
    if (!this.running) return;
    this.stop("connecting");
    this.start();
  }

  send(message: JsonRpcMessage): void {
    if (this.socket?.readyState === 1) this.socket.send(JSON.stringify(message));
  }

  /** Sends a camera picture; dropped, never queued, while the network still holds the one before. */
  sendPicture(bytes: Uint8Array<ArrayBuffer>): void {
    if (this.socket?.readyState === 1 && !this.socket.bufferedAmount) this.socket.send(bytes);
  }

  /** A ticket with at least a minute left, also used for media uploads. */
  async getTicket(): Promise<string> {
    if (this.ticket && this.ticket.expiresAt - Date.now() > 60_000) return this.ticket.value;
    this.ticketRequest ??= openSession(this.options.fetchImpl, this.options.identity, this.options.onMoved)
      .then((session) => {
        this.ticket = { value: session.ticket, expiresAt: Date.now() + session.expiresInSec * 1000 };
        return session.ticket;
      })
      .finally(() => {
        this.ticketRequest = null;
      });
    return this.ticketRequest;
  }

  /** Forgets a ticket the Gateway no longer accepts. */
  dropTicket(): void {
    this.ticket = null;
  }

  private setStatus(status: LinkStatus) {
    this.status = status;
    this.options.onStatus(status);
  }

  private schedule(generation: number, delayMs: number) {
    if (generation !== this.generation) return;
    this.timer = setTimeout(() => void this.connect(generation), delayMs);
  }

  /** Backs off, never sooner than the Gateway's `Retry-After`. */
  private retry(generation: number, retryAfterMs = 0) {
    this.setStatus("waiting");
    this.schedule(generation, Math.max(backoffMs(this.attempt++), retryAfterMs));
  }

  private async connect(generation: number): Promise<void> {
    if (generation !== this.generation) return;
    if (this.status !== "pending_approval") this.setStatus("connecting");
    let ticket: string;
    try {
      // The socket is only checked at connect time, so always dial with a fresh ticket.
      this.ticket = null;
      ticket = await this.getTicket();
    } catch (error) {
      if (generation !== this.generation) return;
      const code = error instanceof GatewayError ? error.code : "";
      if (code === "pending_approval") {
        this.setStatus("pending_approval");
        const delay = Math.min(APPROVAL_POLL_MAX_MS, APPROVAL_POLL_MS * 1.3 ** this.attempt++);
        return this.schedule(generation, delay);
      }
      if (code === "revoked" || code === "unknown_node") return this.stop(code);
      return this.retry(generation, error instanceof GatewayError ? error.retryAfterMs : 0);
    }
    if (generation !== this.generation) return;

    const url = `${this.options.identity.apiBase.replace(/^http/, "ws")}/v1/devices/connect`;
    const Socket = this.options.WebSocketImpl ?? WebSocket;
    const socket = new Socket(url, [SUBPROTOCOL, `adl.ticket.${ticket}`]);
    socket.binaryType = "arraybuffer";
    this.socket = socket;
    let openedAt = 0;
    const viaNode = !!this.options.identity.directBase;

    socket.onopen = () => {
      if (generation !== this.generation) return;
      openedAt = Date.now();
      if (viaNode) nodeWorked(this.options.identity);
      this.setStatus("online");
    };
    socket.onmessage = (event) => {
      if (generation === this.generation) this.receive(socket, event.data);
    };
    socket.onclose = (event) => {
      if (generation !== this.generation) return;
      this.socket = null;
      this.options.server.reset();
      if (openedAt && Date.now() - openedAt > STABLE_MS) this.attempt = 0;
      if (event.code === CLOSE_REVOKED) return this.stop("revoked");
      // Another copy of this Node took over: fighting back would ping-pong for ever.
      if (event.code === CLOSE_REPLACED) return this.stop("replaced");
      // Signed in there but no live connection: the next attempt goes direct.
      if (viaNode && !openedAt) nodeFailed(this.options.identity);
      if (event.code === CLOSE_BAD_TICKET) this.ticket = null;
      if (event.code === CLOSE_RATE_LIMITED || event.code === CLOSE_MAINTENANCE) this.attempt = Math.max(this.attempt, 5);
      this.retry(generation);
    };
  }

  private receive(socket: WebSocket, data: unknown) {
    if (typeof data !== "string") {
      // No audio stream can be open in this Node, so every binary frame is for an unknown stream.
      decodeFrame(new Uint8Array(data as ArrayBuffer));
      return;
    }
    if (data.length > MAX_TEXT_FRAME_BYTES || new TextEncoder().encode(data).length > MAX_TEXT_FRAME_BYTES) {
      socket.close(CLOSE_TOO_BIG);
      return;
    }
    let message: JsonRpcMessage;
    try {
      message = JSON.parse(data) as JsonRpcMessage;
    } catch {
      return;
    }
    void this.options.server.handle(message, (reply) => {
      if (this.socket === socket) this.send(reply);
    });
  }
}
