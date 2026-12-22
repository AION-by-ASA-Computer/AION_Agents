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

/** A pick meaning "both cameras: the agent decides". */
export const BOTH = "both";

/** The camera port that may be given both cameras: only an agent's single one can. */
export function bothPort(agent: DeviceAgent): string | null {
  const cameras = agent.ports.filter((p) => p.kind === "camera");
  return cameras.length === 1 ? cameras[0].name : null;
}

/** The camera that "both" connects: the one in use, else the back one of a device with two. */
function bothDevice(port: DevicePortNeed, all: Choice[]): Choice | undefined {
  const two = all.filter((c) => c.kind === "camera" && all.filter((o) => o.kind === "camera" && o.node_id === c.node_id).length > 1);
  return (
    two.find((c) => c.device_id === port.connected?.device_id) ?? two.sort((a, b) => Number(a.facing !== "back") - Number(b.facing !== "back") || rank(a) - rank(b))[0]
  );
}

/** True when some device has two cameras to give. */
export const canGiveBoth = (all: Choice[]) => !!bothDevice({ connected: null } as DevicePortNeed, all);

/** What a port shows as chosen now. */
export const currentPick = (port: DevicePortNeed) => (port.connected?.both ? BOTH : (port.connected?.device_id ?? ""));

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

/**
 * The `connect` calls, one per device node, for the picks that differ from what
 * is connected. `single` is the port that may hold both cameras: its calls say
 * whether it does.
 */
export function connectCalls(ports: DevicePortNeed[], picked: Record<string, string>, all: Choice[], single: string | null = null) {
  const calls = new Map<string, { ports: Record<string, string>; both?: string[] }>();
  for (const port of ports) {
    const pick = picked[port.name];
    if (!pick || pick === currentPick(port)) continue;
    const choice = pick === BOTH ? bothDevice(port, all) : all.find((c) => c.device_id === pick);
    if (!choice) continue;
    const call = calls.get(choice.node_id) ?? { ports: {} };
    call.ports[port.name] = choice.device_id;
    if (port.name === single) call.both = pick === BOTH ? [port.name] : [];
    calls.set(choice.node_id, call);
  }
  return [...calls].map(([node, call]) => ({ node, ...call }));
}
