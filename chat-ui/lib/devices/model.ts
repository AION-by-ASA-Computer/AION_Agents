/**
 * Pure rules of the "Devices" page: what may be granted on a device part, how
 * consent and port names work, and which i18n key describes a value. They
 * mirror the backend (`src/devices/`), which remains the authority.
 */

import type { ChildDevice, ConsentPolicy, DeviceEvent, DeviceNode, DevicePort } from "./api.ts";

/** Strictest last, like the backend. */
export const CONSENT_POLICIES: readonly ConsentPolicy[] = ["station", "session", "ask", "never"];

/** Standard tools that only answer or output; the rest read the world around a person. */
const NO_CONSENT = new Set([
  "device.status",
  "speaker.say",
  "speaker.play",
  "display.show",
  "sensor.read",
  "audio.flush",
  "audio.close",
  "actuator.set",
]);

/** Whether the consent rule matters: captures, and vendor tools of unknown effect. */
export function needsConsent(capabilities: string[]): boolean {
  return capabilities.some((c) => !NO_CONSENT.has(c));
}

/** Always allowed on an approved part, so it is not a choice. */
const ALWAYS_GRANTED = new Set(["device.status"]);
/** Reserved by the protocol: the backend refuses to grant it. */
const RESERVED = new Set(["actuator.set"]);

export function grantableCapabilities(child: ChildDevice): string[] {
  return child.declared_capabilities.filter((c) => !ALWAYS_GRANTED.has(c) && !RESERVED.has(c));
}

export type Grant = { capabilities: string[]; events: string[]; consent: ConsentPolicy };

/**
 * Starting point of the approval form. A part never approved starts with
 * nothing ticked (the person opts in to each thing); an approved one shows what
 * it has, limited to what the device still declares.
 */
export function initialGrant(child: ChildDevice): Grant {
  const approved = child.approval_state === "approved";
  return {
    capabilities: approved ? grantableCapabilities(child).filter((c) => child.granted_capabilities.includes(c)) : [],
    events: approved ? child.declared_events.filter((e) => child.granted_events.includes(e)) : [],
    consent: child.consent_policy ?? "ask",
  };
}

export function toggle(list: string[], value: string, on: boolean): string[] {
  const rest = list.filter((v) => v !== value);
  return on ? [...rest, value].sort() : rest;
}

/** A port can only tighten the policy of its device. */
export function portPolicyOptions(devicePolicy: ConsentPolicy): ConsentPolicy[] {
  return CONSENT_POLICIES.slice(CONSENT_POLICIES.indexOf(devicePolicy) + 1);
}

export function effectivePolicy(devicePolicy: ConsentPolicy, portPolicy: ConsentPolicy | null): ConsentPolicy {
  if (!portPolicy) return devicePolicy;
  return CONSENT_POLICIES.indexOf(portPolicy) > CONSENT_POLICIES.indexOf(devicePolicy) ? portPolicy : devicePolicy;
}

export const PORT_NAME_MAX = 64;

/** The form the backend stores (spaces collapsed, lower case), or null if invalid. */
export function normalizePortName(raw: string): string | null {
  const name = raw.trim().replace(/\s+/g, " ").toLowerCase();
  if (!name || name.length > PORT_NAME_MAX || name.includes("/") || /\p{C}/u.test(name)) return null;
  // "." and ".." would be resolved away from the request path.
  return name === "." || name === ".." ? null : name;
}

/** The number shown on the device: six digits, however the person spaced them. */
export function confirmationDigits(raw: string): string {
  return raw.replace(/\D/g, "").slice(0, 6);
}

export function secondsLeft(expiresAt: string, now: number): number {
  const ms = Date.parse(expiresAt) - now;
  return Number.isFinite(ms) && ms > 0 ? Math.ceil(ms / 1000) : 0;
}

export function formatCountdown(seconds: number): string {
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}

/** The node that appeared since the pairing code was shown, if any. */
export function newPendingNode(items: DeviceNode[], knownIds: ReadonlySet<string>): DeviceNode | null {
  return items.find((n) => n.approval_state === "pending" && !knownIds.has(n.id)) ?? null;
}

export type ConnectableChild = { child: ChildDevice; node: DeviceNode };

/** Parts that may be connected to an agent: approved, on an approved device. */
export function connectableChildren(nodes: DeviceNode[]): ConnectableChild[] {
  return nodes
    .filter((node) => node.approval_state === "approved")
    .flatMap((node) =>
      node.children.filter((c) => c.approval_state === "approved").map((child) => ({ child, node })),
    );
}

export function findPort(ports: DevicePort[], agent: string, name: string): DevicePort | undefined {
  return ports.find((p) => p.profile_slug === agent && p.port === name);
}

/** Online only when both the device's connection and the part itself are. */
export function childOnline(node: DeviceNode, child: ChildDevice): boolean {
  return node.online && child.state === "online";
}

/** Display name of the part an event came from. */
export function eventSource(nodes: DeviceNode[], event: DeviceEvent): { node: string; child: string } | null {
  for (const node of nodes) {
    const child = node.children.find((c) => c.id === event.device_id);
    if (child) return { node: node.name, child: child.name };
  }
  return null;
}

const CAPABILITY_KEYS: Record<string, string> = {
  "camera.snapshot": "camera_snapshot",
  "camera.clip": "camera_clip",
  "mic.record": "mic_record",
  "speaker.say": "speaker_say",
  "speaker.play": "speaker_play",
  "display.show": "display_show",
  "sensor.read": "sensor_read",
  "location.get": "location_get",
  "audio.open": "audio_open",
  "audio.flush": "audio_flush",
  "audio.close": "audio_close",
};

const EVENT_KEYS: Record<string, string> = {
  "vision.motion": "vision_motion",
  "vision.person_entered": "vision_person_entered",
  "vision.person_left": "vision_person_left",
  "input.pressed": "input_pressed",
};

/** i18n key of a standard capability; vendor names (null) are shown as they are. */
export function capabilityKey(name: string): string | null {
  return Object.hasOwn(CAPABILITY_KEYS, name) ? `devicesPage.capability.${CAPABILITY_KEYS[name]}` : null;
}

export function eventKey(name: string): string | null {
  return Object.hasOwn(EVENT_KEYS, name) ? `devicesPage.event.${EVENT_KEYS[name]}` : null;
}

const ERROR_CODES = new Set([
  "devices_disabled",
  "feature_not_allowed",
  "device_limit_reached",
  "public_url_not_configured",
  "wrong_confirmation_code",
  "not_pending",
  "too_many_attempts",
  "node_not_approved",
  "device_not_found",
  "device_not_approved",
  "agent_not_found",
  "invalid_port_name",
  "personal_devices_disabled",
  "port_not_found",
  "port_kind_mismatch",
  "port_not_for_users",
  "network_error",
]);

export function errorKey(code: string): string {
  return `devicesPage.error.${ERROR_CODES.has(code) ? code : "generic"}`;
}
