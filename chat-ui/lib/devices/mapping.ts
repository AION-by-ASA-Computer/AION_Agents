/**
 * Which device each port of an agent uses: the choices the person has, the
 * proposal shown already filled in, and what to send when they confirm. Pure
 * rules over `GET /v1/me/devices` and `/agents`; the Gateway enforces them.
 */

import type { DeviceAgent, DeviceKind, DeviceNode, DevicePortNeed } from "./api.ts";

export type Facing = "front" | "back";

/** One part of a paired device that a port of its kind can use. */
export type Choice = {
  device_id: string;
  node_id: string;
  node_name: string;
  name: string;
  kind: DeviceKind;
  facing: Facing | null;
  /** `off`: switched off on the device while the device itself is there. */
  status: "ready" | "offline" | "off";
  /** Allowed before; `disabled` ones are only used when the person picks them. */
  approved: boolean;
  disabled: boolean;
};

const CAPABILITY: Partial<Record<DeviceKind, string[]>> = {
  camera: ["camera.snapshot"],
  microphone: ["mic.record"],
  speaker: ["speaker.say", "speaker.play"],
  display: ["display.show"],
  sensor: ["sensor.read", "location.get"],
};

/** A phone's cameras say which way they look by their key. */
const facingOf = (key: string): Facing | null => (key === "camera-front" ? "front" : key === "camera-back" ? "back" : null);

export function choices(nodes: DeviceNode[]): Choice[] {
  return nodes
    .filter((node) => node.approval_state === "approved")
    .flatMap((node) => {
      // A child that left the manifest is kept as offline: with others online it was switched off.
      const present = node.online && node.children.some((c) => c.state === "online");
      return node.children.flatMap((child): Choice[] => {
        const kind = child.class as DeviceKind;
        const able = CAPABILITY[kind]?.some((c) => child.declared_capabilities.includes(c));
        if (!able || child.approval_state === "revoked") return [];
        const gone = !node.online || child.state === "offline";
        return [
          {
            device_id: child.id,
            node_id: node.id,
            node_name: node.name,
            name: child.name,
            kind,
            facing: kind === "camera" ? facingOf(child.key) : null,
            status: gone ? (present ? "off" : "offline") : "ready",
            approved: child.approval_state === "approved",
            disabled: child.approval_state === "disabled",
          },
        ];
      });
    });
}

/** Devices that work now come first, then those already allowed. */
const rank = (c: Choice) => (c.status === "ready" ? 0 : 2) + (c.approved ? 0 : 1);

/**
 * A device for each port that has none. Never the same one twice: a port for
 * which none is left stays empty. Ports that say which camera they want are
 * served first; the port's name and description are never read.
 */
export function propose(ports: DevicePortNeed[], all: Choice[]): Record<string, string> {
  const used = new Set(ports.flatMap((p) => (p.connected ? [p.connected.device_id] : [])));
  const picked: Record<string, string> = {};
  const open = ports.filter((p) => !p.connected).sort((a, b) => Number(!a.facing) - Number(!b.facing));
  for (const port of open) {
    const free = all
      .filter((c) => c.kind === port.kind && !c.disabled && !used.has(c.device_id))
      .sort((a, b) => Number(a.facing !== port.facing) - Number(b.facing !== port.facing) || rank(a) - rank(b));
    if (!free.length) continue;
    picked[port.name] = free[0].device_id;
    used.add(free[0].device_id);
  }
  return picked;
}

/** True when some port has more than one device to choose from. */
export function hasChoice(ports: DevicePortNeed[], all: Choice[]): boolean {
  return ports.some((p) => !p.connected && all.filter((c) => c.kind === p.kind).length > 1);
}

/** Groups of port names that use one and the same device. */
export function sharedDevices(agent: DeviceAgent): string[][] {
  const byDevice = new Map<string, string[]>();
  for (const port of agent.ports) {
    if (port.connected) byDevice.set(port.connected.device_id, [...(byDevice.get(port.connected.device_id) ?? []), port.name]);
  }
  return [...byDevice.values()].filter((names) => names.length > 1);
}

/** The `connect` calls, one per device node, for the picks that differ from what is connected. */
export function connectCalls(ports: DevicePortNeed[], picked: Record<string, string>, all: Choice[]) {
  const calls = new Map<string, Record<string, string>>();
  for (const port of ports) {
    const id = picked[port.name];
    const choice = id && id !== port.connected?.device_id ? all.find((c) => c.device_id === id) : undefined;
    if (choice) calls.set(choice.node_id, { ...calls.get(choice.node_id), [port.name]: id });
  }
  return [...calls].map(([node, map]) => ({ node, ports: map }));
}
