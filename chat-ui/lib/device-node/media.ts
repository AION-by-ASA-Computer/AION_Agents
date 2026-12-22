/**
 * What the Node needs from the hardware, as an interface: the browser
 * implementation is `browser-media.ts`, tests plug in fakes.
 */

import type { ListenOptions } from "./recognition.ts";

export type Facing = "environment" | "user";

/** `black`: nothing could be made out even after waiting (covered lens, dark room). */
export type Snapshot = { blob: Blob; width: number; height: number; black?: boolean };

export interface CameraHandle {
  /** `MediaStream` in the browser, used for the live preview. */
  readonly stream: unknown;
  snapshot(maxWidth: number): Promise<Snapshot>;
  /** Waits until exposure has settled; needed once before a series of `still`. */
  ready(): Promise<void>;
  /** The picture as it is now, at once, at most `maxSide` pixels on its long side. */
  still(maxSide: number): Promise<Snapshot>;
  /** Small frame handed to the detection worker (raw pixels never leave the phone). */
  frame(width: number): Promise<ImageBitmap>;
  /** Called once if the track ends, is muted or stops delivering frames. */
  onLost(callback: () => void): void;
  stop(): void;
}

export type PermissionKind = "camera" | "microphone";

export interface MediaBackend {
  /** `playback`: the phone can also play a sound made by the server. */
  support(): { camera: boolean; microphone: boolean; speaker: boolean; playback?: boolean };
  /** Asks the browser for access and releases the device again. */
  requestPermission(kind: PermissionKind, facing?: Facing): Promise<void>;
  permissionState(kind: PermissionKind): Promise<"granted" | "denied" | "prompt" | "unknown">;
  openCamera(facing: Facing): Promise<CameraHandle>;
  /**
   * Records for at most `seconds` and returns a WAV file, held in memory only.
   * Aborting `stop` ends it early and keeps the audio; aborting `signal` drops it.
   */
  record(seconds: number, signal: AbortSignal, stop?: AbortSignal): Promise<Blob>;
  say(text: string, language: string | undefined, signal: AbortSignal, voice?: string): Promise<void>;
  /** Plays a WAV or MP3 held in memory; resolves when it has been heard. */
  play(sound: Blob, signal: AbortSignal): Promise<void>;
  /** The browser's speech recognition; missing when the browser has none. */
  listen?(options: ListenOptions): Promise<string>;
  /** Must run inside a tap: iOS only lets speech start from a gesture. */
  unlockSpeech(): void;
}

export type DetectorStatus = "loading" | "running" | "failed";

export interface Detector {
  stop(): void;
}

export type DetectorFactory = (
  camera: CameraHandle,
  callbacks: {
    onEvent: (name: string, data: Record<string, unknown>) => void;
    onStatus: (status: DetectorStatus) => void;
    onPresence: (person: boolean, motion: boolean) => void;
  },
) => Detector;
