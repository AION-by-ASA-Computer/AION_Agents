/**
 * Constants and shapes of AION Device Link (ADL) 1.0, the protocol this phone
 * "Node" speaks with the backend. The Node is an MCP server and the backend its
 * client; every other file in `lib/device-node/` builds on these types.
 */

export const ADL_VERSION = "1.0";
export const MCP_VERSION = "2026-07-28";
export const SUBPROTOCOL = "adl.v1";
export const EVENTS_EXTENSION = "io.modelcontextprotocol/events";
export const DEVICE_EXTENSION = "com.aion-asa/device";
export const CONSENT_META = "com.aion-asa/consent";
export const SUBSCRIPTION_META = "io.modelcontextprotocol/subscriptionId";

/** Text frames above this close the socket with 1009. */
export const MAX_TEXT_FRAME_BYTES = 256 * 1024;

export const CHILD_IDS = ["camera-back", "camera-front", "mic", "speaker", "display"] as const;
export type ChildId = (typeof CHILD_IDS)[number];
export type CameraId = "camera-back" | "camera-front";
export type ChildState = "online" | "offline" | "error";

export type ManifestChild = {
  id: ChildId;
  class: "camera" | "microphone" | "speaker" | "display";
  label: string;
  bus: "builtin";
  stableId: "builtin";
  state: ChildState;
  capabilities: Record<string, Record<string, unknown>>;
  events: string[];
  indicator: "screen" | "none";
  /** Cameras only: `front` looks at the person holding the phone. */
  facing?: "front" | "back";
  /** Whoever is at the device allows captures without a question, until it is withdrawn. */
  unattended?: true;
};

export type Manifest = {
  adlVersion: string;
  revision: number;
  class: "phone";
  platform: string;
  software: { name: string; version: string };
  limits: { maxConcurrentCalls: number };
  children: ManifestChild[];
};

export type AdlCode =
  | "permission_denied"
  | "user_declined"
  | "capability_busy"
  | "not_in_foreground"
  | "privacy_mode"
  | "low_battery"
  | "media_upload_failed"
  | "timeout"
  | "unknown_target"
  | "offline";

/** A failure that is reported to the Gateway as a JSON-RPC error with `data.adlCode`. */
export class AdlError extends Error {
  readonly adlCode: AdlCode;
  constructor(adlCode: AdlCode, message?: string) {
    super(message ?? adlCode);
    this.name = "AdlError";
    this.adlCode = adlCode;
  }
}

export const RPC_INVALID_PARAMS = -32602;
export const RPC_METHOD_NOT_FOUND = -32601;
export const RPC_NOT_FOUND = -32023;
export const RPC_FORBIDDEN = -32024;
export const RPC_INTERNAL = -32603;

/** JSON-RPC numeric code of an ADL error (ADL section 8). */
export function rpcCodeFor(code: AdlCode): number {
  if (code === "unknown_target") return RPC_NOT_FOUND;
  if (code === "permission_denied" || code === "user_declined" || code === "privacy_mode") return RPC_FORBIDDEN;
  return RPC_INTERNAL;
}

export type JsonRpcId = string | number;
export type JsonRpcMessage = {
  jsonrpc: "2.0";
  id?: JsonRpcId;
  method?: string;
  params?: Record<string, unknown>;
  result?: unknown;
  error?: { code: number; message: string; data?: unknown };
};

export type EventMedia = { mediaId: string; mime: string; role: "snapshot" };
