/**
 * Persistence of the phone Node: its identity (key pair + node id), the person's
 * choices and the buffer of undelivered events.
 *
 * IndexedDB is used because it can hold a non-extractable `CryptoKey`: the
 * private key never exists as bytes that a script could read or copy. The
 * in-memory variant backs the tests. Nothing here is related to the chat login.
 */

import type { CameraId, ChildId } from "./protocol.ts";

export type Identity = {
  privateKey: CryptoKey;
  nodeId: string;
  /** Where every call of this phone goes: AION itself, or AION Node on the same origin. */
  apiBase: string;
  /** Set while `apiBase` is AION Node: the direct address to go back to. */
  directBase?: string;
  nodeName: string;
  confirmationCode: string;
};

export type Settings = {
  enabled: Partial<Record<ChildId, boolean>>;
  mode: "personal" | "station";
  stationCamera: CameraId;
  /** Station mode: take pictures without asking (every camera). Unset = yes. */
  unattendedCamera?: boolean;
  /** Station mode: listen without asking. Unset = no. */
  unattendedMic?: boolean;
  /** The person has been told that station mode does not ask; nothing is skipped before. */
  stationNotice?: boolean;
  /** Privacy pause survives reloads: only the person can lift it. */
  paused: boolean;
  /** The browser's speech recognition was seen to start here; unset = not tried yet. */
  recognition?: boolean;
  /** The person stopped the video to AION Node; choosing Station again lifts it. */
  videoStopped?: boolean;
  /** Manifest revision, kept so it never goes backwards. */
  revision: number;
};

export const DEFAULT_SETTINGS: Settings = {
  enabled: {},
  mode: "personal",
  stationCamera: "camera-back",
  paused: false,
  revision: 1,
};

export type StoredEvent = {
  seq: number;
  eventId: string;
  name: string;
  target: string;
  timestamp: string;
  data: Record<string, unknown>;
};

export interface NodeStore {
  getIdentity(): Promise<Identity | null>;
  setIdentity(identity: Identity | null): Promise<void>;
  getSettings(): Promise<Settings>;
  setSettings(settings: Settings): Promise<void>;
  /** All buffered events, oldest first. */
  loadEvents(): Promise<StoredEvent[]>;
  addEvent(event: StoredEvent): Promise<void>;
  /** Drops events with `seq` lower than or equal to the given one. */
  dropEventsThrough(seq: number): Promise<void>;
  clear(): Promise<void>;
}

export class MemoryNodeStore implements NodeStore {
  private identity: Identity | null = null;
  private settings: Settings = DEFAULT_SETTINGS;
  private events: StoredEvent[] = [];

  async getIdentity() {
    return this.identity;
  }
  async setIdentity(identity: Identity | null) {
    this.identity = identity;
  }
  async getSettings() {
    return this.settings;
  }
  async setSettings(settings: Settings) {
    this.settings = settings;
  }
  async loadEvents() {
    return [...this.events];
  }
  async addEvent(event: StoredEvent) {
    this.events.push(event);
  }
  async dropEventsThrough(seq: number) {
    this.events = this.events.filter((e) => e.seq > seq);
  }
  async clear() {
    this.identity = null;
    this.settings = DEFAULT_SETTINGS;
    this.events = [];
  }
}

const DB_NAME = "aion-device-node";

function done<T>(request: IDBRequest<T>): Promise<T> {
  return new Promise((resolve, reject) => {
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}

export class IdbNodeStore implements NodeStore {
  private db: Promise<IDBDatabase> | null = null;

  private open(): Promise<IDBDatabase> {
    if (!this.db) {
      const request = indexedDB.open(DB_NAME, 1);
      request.onupgradeneeded = () => {
        request.result.createObjectStore("kv");
        request.result.createObjectStore("events", { keyPath: "seq" });
      };
      this.db = done(request);
    }
    return this.db;
  }

  /** Runs one request and waits for its transaction, so writes are durable on resolve. */
  private async run<T>(
    storeName: "kv" | "events",
    mode: IDBTransactionMode,
    action: (store: IDBObjectStore) => IDBRequest<T>,
  ): Promise<T> {
    const db = await this.open();
    const tx = db.transaction(storeName, mode);
    const committed = new Promise<void>((resolve, reject) => {
      tx.oncomplete = () => resolve();
      tx.onerror = tx.onabort = () => reject(tx.error);
    });
    const result = await done(action(tx.objectStore(storeName)));
    await committed;
    return result;
  }

  async getIdentity() {
    return ((await this.run("kv", "readonly", (s) => s.get("identity"))) as Identity | undefined) ?? null;
  }
  async setIdentity(identity: Identity | null) {
    if (identity) await this.run("kv", "readwrite", (s) => s.put(identity, "identity"));
    else await this.run("kv", "readwrite", (s) => s.delete("identity"));
  }
  async getSettings() {
    const stored = (await this.run("kv", "readonly", (s) => s.get("settings"))) as Partial<Settings> | undefined;
    return { ...DEFAULT_SETTINGS, ...stored };
  }
  async setSettings(settings: Settings) {
    await this.run("kv", "readwrite", (s) => s.put(settings, "settings"));
  }
  async loadEvents() {
    // getAll on the key path returns entries in ascending seq order.
    return (await this.run("events", "readonly", (s) => s.getAll())) as StoredEvent[];
  }
  async addEvent(event: StoredEvent) {
    await this.run("events", "readwrite", (s) => s.put(event));
  }
  async dropEventsThrough(seq: number) {
    await this.run("events", "readwrite", (s) => s.delete(IDBKeyRange.upperBound(seq)));
  }
  async clear() {
    await this.run("kv", "readwrite", (s) => s.clear());
    await this.run("events", "readwrite", (s) => s.clear());
  }
}
