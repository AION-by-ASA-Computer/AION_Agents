/**
 * "This agent can use your phone": the pure rules of the one-step connection,
 * over the list of `GET /v1/me/devices/agents`. The Gateway enforces them; here
 * they only decide what to offer and which words to show.
 */

import type { DeviceAgent, DeviceAgents, DeviceKind, DeviceNode } from "./api.ts";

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
