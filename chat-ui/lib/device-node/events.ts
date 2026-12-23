/**
 * Event buffer and `events/stream` subscriptions (ADL section 6).
 *
 * Every emitted event gets a sequence number that doubles as the cursor and is
 * kept in the store, so what happened while the phone was offline is replayed
 * when the Gateway subscribes again with its last cursor. Subscriptions live
 * only as long as the socket; the buffer outlives it.
 */

import { randomUUID } from "../uuid.ts";
import { SUBSCRIPTION_META, type JsonRpcId, type JsonRpcMessage } from "./protocol.ts";
import type { NodeStore, StoredEvent } from "./store.ts";

/** ADL asks for at least 100 undelivered events. */
export const EVENT_BUFFER_SIZE = 200;
export const HEARTBEAT_MS = 30_000;

export type StreamArgs = { target: string; minConfidence?: number; attach?: "snapshot" };

type Subscription = { id: JsonRpcId; name: string; args: StreamArgs; send: (message: JsonRpcMessage) => void };

export class EventHub {
  private events: StoredEvent[] = [];
  private nextSeq = 1;
  private subscriptions = new Map<JsonRpcId, Subscription>();
  private heartbeat: ReturnType<typeof setInterval> | null = null;
  private store: NodeStore;
  private loaded: Promise<void>;
  /** Targets whose last subscription asked for a snapshot; remembered across reconnects. */
  private snapshotTargets = new Set<string>();

  constructor(store: NodeStore) {
    this.store = store;
    this.loaded = store.loadEvents().then((events) => {
      this.events = events;
      this.nextSeq = (events.at(-1)?.seq ?? 0) + 1;
    });
  }

  wantsSnapshot(target: string): boolean {
    return this.snapshotTargets.has(target);
  }

  async emit(event: Omit<StoredEvent, "seq" | "timestamp" | "eventId">): Promise<void> {
    await this.loaded;
    const stored: StoredEvent = {
      ...event,
      seq: this.nextSeq++,
      eventId: randomUUID(),
      timestamp: new Date().toISOString(),
    };
    this.events.push(stored);
    await this.store.addEvent(stored);
    if (this.events.length > EVENT_BUFFER_SIZE) {
      const dropped = this.events.splice(0, this.events.length - EVENT_BUFFER_SIZE);
      await this.store.dropEventsThrough(dropped.at(-1)!.seq);
    }
    for (const sub of this.subscriptions.values()) this.deliver(sub, stored);
  }

  /**
   * Opens a stream: acknowledges with `active`, then replays what follows the
   * cursor. A null cursor means "from now on".
   */
  async subscribe(
    id: JsonRpcId,
    name: string,
    args: StreamArgs,
    cursor: string | null,
    maxAgeMs: number | undefined,
    send: (message: JsonRpcMessage) => void,
  ): Promise<void> {
    await this.loaded;
    const sub: Subscription = { id, name, args, send };
    if (args.attach === "snapshot") this.snapshotTargets.add(args.target);
    else this.snapshotTargets.delete(args.target);

    const latest = this.nextSeq - 1;
    const parsed = cursor === null ? NaN : Number(cursor);
    // A cursor from the future belongs to a previous pairing or a wiped buffer: start fresh.
    const from = Number.isInteger(parsed) && parsed >= 0 && parsed <= latest ? parsed : latest;
    const oldest = this.events[0]?.seq ?? this.nextSeq;
    const truncated = from < oldest - 1;
    const replay = this.events.filter(
      (e) => e.seq > from && (maxAgeMs === undefined || Date.now() - Date.parse(e.timestamp) <= maxAgeMs),
    );

    this.notify(sub, "notifications/events/active", { cursor: String(from), truncated, heartbeatMs: HEARTBEAT_MS });
    this.subscriptions.set(id, sub);
    for (const event of replay) this.deliver(sub, event);

    this.heartbeat ??= setInterval(() => {
      for (const s of this.subscriptions.values()) {
        this.notify(s, "notifications/events/heartbeat", { cursor: String(this.nextSeq - 1) });
      }
    }, HEARTBEAT_MS);
  }

  /** Ends one stream (`notifications/cancelled`). Returns false if it was not a stream. */
  unsubscribe(id: JsonRpcId): boolean {
    const removed = this.subscriptions.delete(id);
    this.stopHeartbeatIfIdle();
    return removed;
  }

  /** Called when the socket closes: the Gateway re-subscribes after reconnecting. */
  reset(): void {
    this.subscriptions.clear();
    this.stopHeartbeatIfIdle();
  }

  private stopHeartbeatIfIdle() {
    if (this.subscriptions.size === 0 && this.heartbeat) {
      clearInterval(this.heartbeat);
      this.heartbeat = null;
    }
  }

  private deliver(sub: Subscription, event: StoredEvent) {
    if (event.name !== sub.name || event.target !== sub.args.target) return;
    const confidence = event.data.confidence;
    if (sub.args.minConfidence !== undefined && typeof confidence === "number" && confidence < sub.args.minConfidence) {
      return;
    }
    this.notify(sub, "notifications/events/event", {
      eventId: event.eventId,
      name: event.name,
      timestamp: event.timestamp,
      cursor: String(event.seq),
      data: event.data,
    });
  }

  private notify(sub: Subscription, method: string, params: Record<string, unknown>) {
    sub.send({ jsonrpc: "2.0", method, params: { ...params, _meta: { [SUBSCRIPTION_META]: sub.id } } });
  }
}
