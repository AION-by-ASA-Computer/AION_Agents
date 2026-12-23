/**
 * Types and small helpers of the Devices page and of the agent "Devices" tab.
 * Shapes mirror `node_view` / the port views of `src/devices/` in the backend.
 */

import { apiBase } from "@/lib/api";
import { apiFetch } from "@/lib/api/headers";
import { readError } from "@/components/service-accounts/shared";

/** i18n namespace of both screens. */
export const k = "admin_devices";

/** Consent policies of a device, loosest first (`CONSENT_POLICIES`). */
export const CONSENT_POLICIES = ["station", "session", "ask", "never"] as const;
export type ConsentPolicy = (typeof CONSENT_POLICIES)[number];

export type ApprovalState = "pending" | "approved" | "disabled" | "revoked";

/** One physical device behind a node. Names and labels are device-supplied text. */
export type Facing = "front" | "back";

export interface Child {
  id: string;
  key: string;
  name: string;
  label: string;
  location: string | null;
  class: string;
  bus: string;
  state: string;
  indicator: string;
  approval_state: ApprovalState;
  consent_policy: ConsentPolicy;
  /** Phone cameras: which way they look. */
  facing: Facing | null;
  declared_capabilities: string[];
  declared_events: string[];
  granted_capabilities: string[];
  granted_events: string[];
}

/** A node. Personal nodes come without name, location and children. */
export interface DeviceNode {
  id: string;
  class: string;
  platform: string | null;
  approval_state: ApprovalState;
  online: boolean;
  last_seen_at: string | null;
  private: boolean;
  owner: string | null;
  children_count: number;
  pending_children: number;
  name?: string;
  location?: string | null;
  children?: Child[];
}

/** What a port needs: the class of the device that serves it. */
export const PORT_KINDS = ["camera", "microphone", "speaker", "display", "sensor"] as const;
export type PortKind = (typeof PORT_KINDS)[number];

export type SpeechMode = "integrated" | "device" | "remote";

/** The speech engine of a port as the API returns it; the key is write-only. */
export interface PortSpeech {
  mode: SpeechMode;
  base_url: string;
  model: string;
  voice: string;
  speed: number | null;
  language: string;
  timeout: number;
  has_key: boolean;
}

/** What Settings → Audio has, for the "integrated" option. */
export type SpeechDefaults = Record<
  "microphone" | "speaker",
  {
    name: string;
    source: "server" | "service";
    available: boolean;
    /** Speaker only, with the integrated text to speech: the voices a port can name. */
    default_voice?: string;
    /** Native language of the model in Settings. */
    language?: string;
    voices?: { name: string; language: string; installed: boolean }[];
  }
>;

/** One port of an agent (`GET /admin/devices/ports/{agent}`). */
export interface Port {
  name: string;
  kind: PortKind;
  provided_by: "company" | "user";
  required: boolean;
  consent_min: ConsentPolicy | null;
  description: string;
  device: { id: string; name: string; node_id: string; node_name: string; location: string | null; online: boolean; own_engine: boolean } | null;
  /** Microphones and speakers; `null` for the other kinds. */
  speech: PortSpeech | null;
  users_connected: number;
  status: "ready" | "not_connected" | "offline" | "requirements_missing";
  /** Camera ports: the camera the designer means, if any. */
  facing: Facing | null;
}

/** One requirement (`GET /admin/devices/readiness`). */
export interface Check {
  id: "feature_enabled" | "public_url" | "public_url_reachable" | "vision_model" | "stt_engine" | "stt_model";
  capability: "all" | "camera" | "microphone";
  status: "ok" | "missing" | "warning" | "unknown";
  detail?: string;
  action?: {
    kind: "enable_feature" | "set_public_url" | "test_vision" | "choose_vision_model" | "download_stt_model" | "configure_stt" | "configure_tts" | "install_dependency";
    model?: string;
    size_bytes?: number;
    command?: string;
    allowed: boolean;
  };
}

/** `GET /admin/device-settings`. */
export interface Settings {
  enabled: boolean;
  public_api_url: string | null;
  vision_provider_slug: string | null;
  /** Company node that phones connect through; null = directly. */
  phone_node_id: string | null;
  media_retention_hours: number;
  events_retention_days: number;
  max_devices_per_user: number;
  personal_kinds: PortKind[];
  effective_public_api_url: string | null;
  force_disabled: boolean;
  max_connections: number;
}

/** Pairing code, shown once. */
export interface PairingCode {
  code: string;
  pair_url: string;
  expires_at: string;
}

/** A mutation that toasts or shows its error; `null` when it failed. */
export type Call = <T>(path: string, method?: string, body?: unknown, okKey?: string) => Promise<T | null>;

export const stateTone = { approved: "success", pending: "warning", disabled: "muted", revoked: "danger" } as const;

/** JSON call to the admin API; a failure carries the backend's error code. */
export async function adminCall<T>(path: string, method = "GET", body?: unknown): Promise<{ data: T } | { code: string; message: string }> {
  const res = await apiFetch(`${apiBase()}${path}`, {
    method,
    headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) return readError(res);
  return { data: (await res.json()) as T };
}

/** Translated error message, falling back to the server's text. */
export function errorText(t: (key: string) => string, err: { code: string; message: string }): string {
  const key = `${k}.errors.${err.code}`;
  const text = err.code ? t(key) : key;
  return text === key ? err.message : text;
}
