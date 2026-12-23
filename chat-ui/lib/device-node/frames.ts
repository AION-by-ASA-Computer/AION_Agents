/**
 * Camera frames sent to AION Node, which runs the recognition models: the
 * messages that open and close them and the binary frame that carries a JPEG.
 * A vendor extension on the Node's WebSocket; every shape is here so that it is
 * easy to align with the relay.
 */

import { encodeFrame } from "./codec.ts";

export const FRAMES_OPEN = "com.aion-asa/frames.open";
export const FRAMES_CLOSE = "com.aion-asa/frames.close";

/** Binary frame type of a JPEG picture (1 and 2 are audio). */
export const FRAME_TYPE_JPEG = 3;
export const MAX_JPEG_FRAME_BYTES = 256 * 1024;

/** While nothing moves; up to `MAX_FPS` while something does. */
export const STILL_FPS = 1;
export const MAX_FPS = 5;
export const MAX_FRAME_WIDTH = 640;

export type FramesRequest = { target: string; fps: number; maxWidth: number };

/** What the relay asked for, kept within what this phone ever sends. */
export function framesRequest(params: Record<string, unknown>): FramesRequest {
  const within = (value: unknown, min: number, max: number) =>
    typeof value === "number" && Number.isFinite(value) ? Math.min(max, Math.max(min, value)) : max;
  return {
    target: String(params.target ?? ""),
    fps: within(params.fps, STILL_FPS, MAX_FPS),
    maxWidth: within(params.maxWidth, 64, MAX_FRAME_WIDTH),
  };
}

export function jpegFrame(jpeg: Uint8Array, sequence: number, timestampMs: number): Uint8Array<ArrayBuffer> {
  return encodeFrame(
    { type: FRAME_TYPE_JPEG, flags: 0, streamId: 0, sequence: sequence >>> 0, timestampMs: timestampMs >>> 0, payload: jpeg },
    MAX_JPEG_FRAME_BYTES,
  );
}
