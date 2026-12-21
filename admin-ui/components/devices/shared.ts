/**
 * Types and small helpers of the Devices page and of the agent "Ports" tab.
 * Shapes mirror `node_view` / `Port.view` of `src/devices/` in the backend.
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
  confirmation_code?: string;
  children?: Child[];
}

/** A named connection between an agent and a device. */
export interface Port {
  port: string;
  device_id: string;
  node_id: string;
  device_name: string;
  node_name: string;
  class: string;
  location: string | null;
  consent_policy: ConsentPolicy | null;
}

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
