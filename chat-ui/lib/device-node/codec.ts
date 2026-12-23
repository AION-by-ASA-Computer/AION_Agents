/**
 * Byte-level helpers of ADL: base64url / hex, the exact bytes a Node signs to
 * open a session (section 2.3) and the 16-byte binary media frame (section 7).
 * Pure functions, checked against the protocol test vectors.
 */

export function base64url(bytes: Uint8Array): string {
  let s = "";
  for (const b of bytes) s += String.fromCharCode(b);
  return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

export function toHex(bytes: Uint8Array): string {
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

export function fromHex(hex: string): Uint8Array<ArrayBuffer> {
  const out = new Uint8Array(hex.length / 2);
  for (let i = 0; i < out.length; i++) out[i] = parseInt(hex.slice(i * 2, i * 2 + 2), 16);
  return out;
}

export async function sha256Hex(data: ArrayBuffer): Promise<string> {
  return toHex(new Uint8Array(await crypto.subtle.digest("SHA-256", data)));
}

/**
 * Lowercase authority of the API base, with the port only when it is not the
 * scheme default (`URL.host` already drops default ports).
 */
export function signingHost(apiBase: string): string {
  return new URL(apiBase).host.toLowerCase();
}

/** Bytes signed to obtain a ticket: no trailing newline. */
export function signingInput(nodeId: string, host: string, nonce: string): Uint8Array<ArrayBuffer> {
  return new TextEncoder().encode(`adl.v1\n${nodeId}\n${host}\n${nonce}`);
}

export const FRAME_HEADER_BYTES = 16;
export const MAX_FRAME_BYTES = 64 * 1024;

export type BinaryFrame = {
  /** 1 = Opus packet, 2 = PCM16LE mono. */
  type: number;
  /** Bit 0 end of stream, bit 1 discontinuity. */
  flags: number;
  streamId: number;
  sequence: number;
  timestampMs: number;
  payload: Uint8Array;
};

/** `maxBytes` is higher only for the camera pictures sent to AION Node. */
export function encodeFrame(frame: BinaryFrame, maxBytes = MAX_FRAME_BYTES): Uint8Array<ArrayBuffer> {
  if (frame.payload.length + FRAME_HEADER_BYTES > maxBytes) throw new RangeError("frame too large");
  const out = new Uint8Array(FRAME_HEADER_BYTES + frame.payload.length);
  const view = new DataView(out.buffer);
  view.setUint8(0, 1);
  view.setUint8(1, frame.type);
  view.setUint16(2, frame.flags);
  view.setUint32(4, frame.streamId);
  view.setUint32(8, frame.sequence);
  view.setUint32(12, frame.timestampMs);
  out.set(frame.payload, FRAME_HEADER_BYTES);
  return out;
}

/** Returns `null` for frames that must be dropped (short or unknown version). */
export function decodeFrame(bytes: Uint8Array): BinaryFrame | null {
  if (bytes.length < FRAME_HEADER_BYTES || bytes[0] !== 1) return null;
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  return {
    type: view.getUint8(1),
    flags: view.getUint16(2),
    streamId: view.getUint32(4),
    sequence: view.getUint32(8),
    timestampMs: view.getUint32(12),
    payload: bytes.slice(FRAME_HEADER_BYTES),
  };
}
