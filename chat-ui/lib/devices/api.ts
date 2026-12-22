/**
 * Client for the signed-in user's own devices (`/v1/me/devices*`), used by the
 * "Devices" page (`components/devices/*`). Not related to `lib/device-node`,
 * which is the Node side and never carries the user's token.
 *
 * Base URL, headers and `fetch` are injected so that the module stays free of
 * path aliases and can run under `node --test`.
 */

import type { SpeechEngines, SpeechKind } from "./speech.ts";

export type ConsentPolicy = "station" | "session" | "ask" | "never";

export type ChildDevice = {
  id: string;
  key: string;
  name: string;
  label: string | null;
  location: string | null;
  class: string;
  state: "online" | "offline" | "error" | null;
  indicator: string | null;
  approval_state: "pending" | "approved" | "disabled" | "revoked";
  consent_policy: ConsentPolicy;
  declared_capabilities: string[];
  declared_events: string[];
  granted_capabilities: string[];
  granted_events: string[];
  /** Chosen speech engine: `null` = the default, `device` = its own, else an engine id. */
  speech_engine?: string | null;
  /** What is used now; `null` when nothing would work. Absent on older servers. */
  effective?: { source: "server" | "service" | "device"; name: string } | null;
};

/** One paired device (the "node") with the parts it offers. */
export type DeviceNode = {
  id: string;
  class: string | null;
  platform: string | null;
  approval_state: "pending" | "approved" | "revoked";
  online: boolean;
  created_at: string | null;
  last_seen_at: string | null;
  name: string;
  location: string | null;
  software?: { name?: string; version?: string };
  children: ChildDevice[];
};

export type DeviceList = { enabled: boolean; allowed: boolean; items: DeviceNode[] };

export type PairingCode = { code: string; pair_url: string; api_base: string; expires_at: string };

/** A named connection between an agent and a child device. */
export type DevicePort = {
  port: string;
  profile_slug: string;
  device_id: string;
  node_id: string;
  device_name: string;
  node_name: string;
  class: string;
  location: string | null;
  consent_policy: ConsentPolicy | null;
  personal: boolean;
};

export type DeviceEvent = {
  device_id: string;
  name: string;
  event_id: string;
  at: string;
  data: Record<string, unknown>;
};

export type DeviceKind = "camera" | "microphone" | "speaker" | "display" | "sensor";

/** A port an agent leaves for the person to connect, with what is connected now. */
export type DevicePortNeed = {
  name: string;
  kind: DeviceKind;
  required: boolean;
  description: string | null;
  consent_min: ConsentPolicy | null;
  /** Which camera the designer of the agent meant; only a hint for the proposal. */
  facing?: "front" | "back" | null;
  /** `both`: the agent may use this camera and the other one of the device, as it sees fit. */
  connected: { device_id: string; device_name: string; node_id: string; online: boolean; both?: boolean } | null;
};

/** An agent the person may use that has ports for their own devices. */
export type DeviceAgent = {
  slug: string;
  name: string;
  ready: boolean;
  /** Kinds whose server side requirements are missing. */
  unavailable: DeviceKind[];
  ports: DevicePortNeed[];
};

export type DeviceAgents = { personal_kinds: DeviceKind[]; items: DeviceAgent[] };

/** Refusal of the backend; `code` mirrors `detail.code`. */
export class DeviceApiError extends Error {
  status: number;
  code: string;

  constructor(status: number, code: string, message?: string) {
    super(message || code);
    this.name = "DeviceApiError";
    this.status = status;
    this.code = code;
  }
}

type Config = {
  base: string;
  headers: Record<string, string>;
  fetchImpl?: typeof fetch;
};

export function createDevicesApi({ base, headers, fetchImpl }: Config) {
  async function call<T>(method: string, path: string, body?: unknown): Promise<T> {
    let response: Response;
    try {
      response = await (fetchImpl ?? fetch)(`${base}/v1/me/devices${path}`, {
        method,
        headers: body === undefined ? headers : { ...headers, "Content-Type": "application/json" },
        body: body === undefined ? undefined : JSON.stringify(body),
        cache: "no-store",
      });
    } catch {
      throw new DeviceApiError(0, "network_error");
    }
    const payload = (await response.json().catch(() => null)) as unknown;
    if (!response.ok) {
      const detail = (payload as { detail?: unknown } | null)?.detail;
      // Domain refusals are {code, message}; validation errors (422) are a list.
      const info = detail && typeof detail === "object" && !Array.isArray(detail) ? detail : {};
      const { code, message } = info as { code?: string; message?: string };
      throw new DeviceApiError(response.status, code ?? `http_${response.status}`, message);
    }
    return payload as T;
  }

  const id = encodeURIComponent;
  const port = (agent: string, name: string) => `/ports/${id(agent)}/${id(name)}`;

  /** "Try" of an engine: the body is the raw recording, the answer text or sound. */
  async function tryEngine(kind: SpeechKind, engine: string, recording?: Blob): Promise<{ text: string } | { sound: Blob }> {
    let response: Response;
    try {
      response = await (fetchImpl ?? fetch)(`${base}/v1/me/devices/speech-engines/test?kind=${kind}&engine=${id(engine)}`, {
        method: "POST",
        headers: recording ? { ...headers, "Content-Type": recording.type || "application/octet-stream" } : headers,
        body: recording,
      });
    } catch {
      throw new DeviceApiError(0, "network_error");
    }
    if (response.ok && kind === "tts") return { sound: await response.blob() };
    const payload = (await response.json().catch(() => null)) as { ok?: boolean; text?: string; detail?: { code?: string } } | null;
    if (!response.ok || !payload?.ok) throw new DeviceApiError(response.status, payload?.detail?.code ?? "try_failed");
    return { text: payload.text ?? "" };
  }

  return {
    tryEngine,
    list: () => call<DeviceList>("GET", ""),
    createPairingCode: () => call<PairingCode>("POST", "/pairing-codes"),
    approveNode: (node: string, body: { confirmation_code: string; name?: string; location?: string }) =>
      call<DeviceNode>("POST", `/${id(node)}/approve`, body),
    rename: (node: string, body: { name?: string; location?: string }) =>
      call<DeviceNode>("PATCH", `/${id(node)}`, body),
    revoke: (node: string) => call<{ ok: boolean }>("POST", `/${id(node)}/revoke`),
    approveChild: (
      node: string,
      child: string,
      body: {
        capabilities: string[];
        events: string[];
        consent_policy: ConsentPolicy;
        name?: string;
        location?: string;
      },
    ) => call<ChildDevice>("POST", `/${id(node)}/children/${id(child)}/approve`, body),
    disableChild: (node: string, child: string) =>
      call<ChildDevice>("POST", `/${id(node)}/children/${id(child)}/disable`),
    speechEngines: (kind: SpeechKind) => call<SpeechEngines>("GET", `/speech-engines?kind=${kind}`),
    setSpeechEngine: (node: string, child: string, engine: string | null) =>
      call<ChildDevice>("PATCH", `/${id(node)}/children/${id(child)}`, { speech_engine: engine }),
    listPorts: () => call<{ items: DevicePort[] }>("GET", "/ports"),
    setPort: (agent: string, name: string, body: { device_id: string; consent_policy?: ConsentPolicy }) =>
      call<DevicePort>("PUT", port(agent, name), body),
    deletePort: (agent: string, name: string) => call<{ ok: boolean }>("DELETE", port(agent, name)),
    listAgents: () => call<DeviceAgents>("GET", "/agents"),
    /** Approves the parts an agent needs on an approved device and connects them, in one step. */
    /** `both`: ports to give both cameras; `[]` turns that off, omitted keeps it. */
    connect: (node: string, body: { agent: string; ports?: Record<string, string>; both?: string[] }) =>
      call<{ connected: string[]; missing: string[] }>("POST", `/${id(node)}/connect`, body),
    /** Ports of the person's own private agent. */
    setAgentPort: (agent: string, name: string, body: { kind: DeviceKind; description?: string }) =>
      call<unknown>("PUT", `/agents/${id(agent)}/ports/${id(name)}`, body),
    deleteAgentPort: (agent: string, name: string) =>
      call<unknown>("DELETE", `/agents/${id(agent)}/ports/${id(name)}`),
    listEvents: (limit = 20) => call<{ items: DeviceEvent[] }>("GET", `/events?limit=${limit}`),
  };
}

export type DevicesApi = ReturnType<typeof createDevicesApi>;
