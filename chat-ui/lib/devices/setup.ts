/**
 * "This agent can use your phone": the pure rules of the one-step connection,
 * over the list of `GET /v1/me/devices/agents`. The Gateway enforces them; here
 * they only decide what to offer and which words to show.
 */

import type { ChildDevice, DeviceAgent, DeviceAgents, DeviceKind, DeviceNode } from "./api.ts";

/** Kinds a phone can offer, in the order they are named to the person. */
export const PHONE_KINDS: readonly DeviceKind[] = ["camera", "microphone", "speaker", "display"];

export type AgentPhone = {
  agent: DeviceAgent;
  /** Kinds still to connect, that the person may connect and that work today. */
  wanted: DeviceKind[];
  /** Kinds this agent wants that the server cannot serve yet. */
  unavailable: DeviceKind[];
  /** Names of the ports already connected. */
  connected: string[];
};

export function agentPhone(agent: DeviceAgent, personalKinds: readonly string[]): AgentPhone {
  const usable = agent.ports.filter((p) => PHONE_KINDS.includes(p.kind) && personalKinds.includes(p.kind));
  const kinds = (list: DeviceKind[]) => PHONE_KINDS.filter((k) => list.includes(k));
  return {
    agent,
    wanted: kinds(usable.filter((p) => !p.connected && !agent.unavailable.includes(p.kind)).map((p) => p.kind)),
    unavailable: kinds(usable.filter((p) => agent.unavailable.includes(p.kind)).map((p) => p.kind)),
    connected: agent.ports.filter((p) => p.connected).map((p) => p.name),
  };
}

/** The agents worth a place on the page: something to connect, to explain or already connected. */
export function phoneAgents(list: DeviceAgents): AgentPhone[] {
  return list.items
    .map((agent) => agentPhone(agent, list.personal_kinds))
    .filter((a) => a.wanted.length || a.unavailable.length || a.connected.length);
}

/** The i18n key that explains a kind that is not available, in everyday words. */
export function unavailableKey(kind: DeviceKind): string {
  const known = kind === "camera" || kind === "microphone" || kind === "speaker" || kind === "display";
  return `devicesPage.setup.unavailable.${known ? kind : "other"}`;
}

/** Adds the `want` hint to the fragment of the pairing link; the server never sees it. */
export function pairLinkWithWant(link: string, kinds: readonly DeviceKind[]): string {
  if (!kinds.length) return link;
  const [base, fragment = ""] = link.split("#", 2);
  const params = fragment ? `${fragment}&` : "";
  return `${base}#${params}want=${kinds.join(",")}`;
}

/**
 * Devices of the person that can be connected without pairing again, those that
 * already offer a wanted part first. A phone is listed even without one: the part
 * is just switched off on it, and pairing it again would drop its connections.
 */
export function usableNodes(nodes: DeviceNode[], wanted: readonly DeviceKind[]): DeviceNode[] {
  const offers = (node: DeviceNode) =>
    node.children.some((c) => (wanted as readonly string[]).includes(c.class) && c.approval_state !== "revoked");
  return nodes
    .filter((node) => node.approval_state === "approved" && (node.class === "phone" || offers(node)))
    .sort((a, b) => Number(offers(b)) - Number(offers(a)));
}

/**
 * Kinds behind the port names that `connect` could not fill and the person can
 * still fix on the phone. An unavailable kind was never asked for, so it is left
 * to its own notice.
 */
export function missingKinds(agent: DeviceAgent, missing: readonly string[]): DeviceKind[] {
  const kinds = agent.ports.filter((p) => missing.includes(p.name)).map((p) => p.kind);
  return PHONE_KINDS.filter((k) => kinds.includes(k) && !agent.unavailable.includes(k));
}

export type Facing = "front" | "back";

/** `off`: switched off on the phone while the phone is there. `add`: there, but not yet allowed. */
export type CameraStatus = "ready" | "offline" | "off" | "add";

export type PhoneCameras = {
  node: string;
  cameras: { child: ChildDevice; facing: Facing; status: CameraStatus }[];
  /** Cameras the phone does not offer at all: they are switched on on the phone. */
  absent: Facing[];
};

/** The two cameras of the phone behind an agent's connected camera port; null for any other device. */
export function phoneCameras(agent: DeviceAgent, nodes: DeviceNode[]): PhoneCameras | null {
  const connected = agent.ports.find((p) => p.kind === "camera" && p.connected)?.connected;
  const node = connected && nodes.find((n) => n.id === connected.node_id);
  if (!node || node.class !== "phone") return null;
  // A child that left the manifest is kept as offline: with other parts online it was switched off.
  const present = node.online && node.children.some((c) => c.state === "online");
  const cameras: PhoneCameras["cameras"] = [];
  const absent: Facing[] = [];
  for (const facing of ["back", "front"] as const) {
    const child = node.children.find((c) => c.class === "camera" && c.key === `camera-${facing}`);
    if (!child) {
      absent.push(facing);
      continue;
    }
    if (child.approval_state === "revoked") continue;
    const allowed = child.approval_state === "approved" && child.granted_capabilities.includes("camera.snapshot");
    const gone = child.state === "offline" || !node.online;
    const status = gone ? (present ? "off" : "offline") : allowed ? "ready" : "add";
    cameras.push({ child, facing, status });
  }
  return { node: node.id, cameras, absent };
}

const WATCH = "camera.burst";

/** A camera that can also watch for a few seconds and was not allowed to yet. */
export function canAllowWatching(child: ChildDevice): boolean {
  return child.declared_capabilities.includes(WATCH) && !child.granted_capabilities.includes(WATCH);
}

/**
 * The approval that lets the person's own agents use a camera: photos and, when
 * the phone offers it, watching. It keeps what was granted and the consent
 * policy; a camera new to it is asked for each time.
 */
export function cameraGrant(child: ChildDevice) {
  const offered = ["camera.snapshot", WATCH].filter((c) => child.declared_capabilities.includes(c));
  const approved = child.approval_state === "approved";
  return {
    capabilities: [...new Set([...(approved ? child.granted_capabilities : []), ...offered])],
    events: approved ? child.granted_events : [],
    consent_policy: approved ? child.consent_policy : ("ask" as const),
  };
}
