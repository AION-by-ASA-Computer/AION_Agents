/**
 * The `want=camera,microphone` hint of a pairing link: which switches the pairing
 * page turns on in advance. It comes from a URL, so it is untrusted: unknown
 * words are ignored and it grants nothing (the person still sees the switches and
 * the browser still asks for access).
 */

import type { ChildId } from "./protocol.ts";

/** "camera" means both: the agent may ask to look through either. */
const PARTS: Record<string, ChildId[]> = {
  camera: ["camera-back", "camera-front"],
  microphone: ["mic"],
  speaker: ["speaker"],
  display: ["display"],
};

export function wantedChildren(want: string): ChildId[] {
  const ids = want.split(",").flatMap((kind) => (Object.hasOwn(PARTS, kind.trim()) ? PARTS[kind.trim()] : []));
  return [...new Set(ids)];
}
