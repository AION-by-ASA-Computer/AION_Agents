/**
 * Browser implementation of `MediaBackend`: camera, microphone, speech and sound.
 * Frames and audio stay in memory; nothing is written to disk and only a
 * requested snapshot or recording is ever uploaded.
 */

import { bounded } from "./bounded.ts";
import { awaitExposure, frameStats, isBlack } from "./exposure.ts";
import type { CameraHandle, Facing, MediaBackend, PermissionKind } from "./media.ts";
import { pickVoice } from "./voice.ts";
import { encodeWav } from "./wav.ts";
import { listen, type ListenOptions, type Recognition } from "./recognition.ts";

const AUDIO_RATE = 16_000;
/** A preview that has not advanced for this long is considered blind. */
const FROZEN_AFTER_MS = 6_000;
const FRAME_CHECK_MS = 2_000;
/** Size of the copy the darkness check reads. */
const PROBE_SIZE = 32;
/** `requestVideoFrameCallback` may never fire (hidden page, older browser). */
const FRAME_WAIT_MS = 150;

/** Resolves at the next presented frame, or after a short while without one. */
function nextFrame(video: HTMLVideoElement): Promise<void> {
  return new Promise((resolve) => {
    const timer = setTimeout(resolve, FRAME_WAIT_MS);
    video.requestVideoFrameCallback?.(() => {
      clearTimeout(timer);
      resolve();
    });
  });
}

function videoConstraints(facing: Facing): MediaStreamConstraints {
  return { video: { facingMode: { ideal: facing }, width: { ideal: 1280 }, height: { ideal: 720 } }, audio: false };
}

const stopTracks = (stream: MediaStream) => stream.getTracks().forEach((track) => track.stop());

/** Opens the camera and refuses a silent fallback to the opposite one. */
async function cameraStream(facing: Facing): Promise<MediaStream> {
  const stream = await navigator.mediaDevices.getUserMedia(videoConstraints(facing));
  const actual = stream.getVideoTracks()[0]?.getSettings().facingMode;
  if (actual && (actual === "user" || actual === "environment") && actual !== facing) {
    stopTracks(stream);
    throw new DOMException("requested camera not available", "NotFoundError");
  }
  return stream;
}

async function openCamera(facing: Facing): Promise<CameraHandle> {
  const stream = await cameraStream(facing);
  const track = stream.getVideoTracks()[0];
  // iOS only decodes a video element that is in the document.
  const video = document.createElement("video");
  video.muted = true;
  video.playsInline = true;
  video.srcObject = stream;
  video.setAttribute("aria-hidden", "true");
  video.style.cssText = "position:fixed;width:1px;height:1px;opacity:0;pointer-events:none;left:0;top:0";
  document.body.appendChild(video);

  const release = () => {
    stopTracks(stream);
    video.srcObject = null;
    video.remove();
  };
  try {
    // `play` can stay pending for ever on a page that is not in front.
    await bounded(video.play(), FROZEN_AFTER_MS);
    if (!video.videoWidth) {
      await new Promise<void>((resolve, reject) => {
        const timer = setTimeout(() => reject(new DOMException("no frames", "NotReadableError")), FROZEN_AFTER_MS);
        video.onloadeddata = () => {
          clearTimeout(timer);
          resolve();
        };
      });
    }
  } catch (error) {
    release();
    throw error;
  }

  // The first decoded frame can be a still one: exposure is counted from a moving picture.
  const first = video.currentTime;
  for (let i = 0; i < 20 && video.currentTime === first; i++) await nextFrame(video);
  const openedAt = Date.now();

  let lost: (() => void) | null = null;
  let stopped = false;
  let lastTime = video.currentTime;
  let lastAdvance = Date.now();
  const fail = () => {
    if (stopped) return;
    stopped = true;
    clearInterval(watchdog);
    release();
    lost?.();
  };
  const watchdog = setInterval(() => {
    if (video.currentTime !== lastTime) {
      lastTime = video.currentTime;
      lastAdvance = Date.now();
    } else if (Date.now() - lastAdvance > FROZEN_AFTER_MS) {
      fail();
    }
  }, FRAME_CHECK_MS);
  track.addEventListener("ended", fail);
  track.addEventListener("mute", fail);

  const draw = (maxWidth: number) => {
    const scale = Math.min(1, maxWidth / video.videoWidth);
    const canvas = document.createElement("canvas");
    canvas.width = Math.round(video.videoWidth * scale);
    canvas.height = Math.round(video.videoHeight * scale);
    canvas.getContext("2d")!.drawImage(video, 0, 0, canvas.width, canvas.height);
    return canvas;
  };

  // Small canvas of the motion comparison.
  const motion = document.createElement("canvas");
  motion.width = 64;
  motion.height = 48;
  const probe = document.createElement("canvas");
  probe.width = probe.height = PROBE_SIZE;
  const measure = () => {
    if (stopped) throw new DOMException("camera stopped", "InvalidStateError");
    const context = probe.getContext("2d", { willReadFrequently: true })!;
    context.drawImage(video, 0, 0, PROBE_SIZE, PROBE_SIZE);
    return frameStats(context.getImageData(0, 0, PROBE_SIZE, PROBE_SIZE).data);
  };

  const encode = async (maxWidth: number, black: boolean) => {
    const canvas = draw(maxWidth);
    const blob = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.85));
    if (!blob) throw new DOMException("cannot encode", "EncodingError");
    return { blob, width: canvas.width, height: canvas.height, black };
  };
  const settled = () => awaitExposure({ measure, nextFrame: () => nextFrame(video), openedAt });

  return {
    stream,
    snapshot: async (maxWidth) => encode(maxWidth, (await settled()).black),
    ready: async () => void (await settled()),
    async still(maxSide) {
      // `measure` also refuses a camera that has been stopped or lost.
      const black = isBlack(measure());
      const long = Math.max(video.videoWidth, video.videoHeight);
      return encode(Math.min(video.videoWidth, Math.round((video.videoWidth * maxSide) / long)), black);
    },
    async pixels() {
      if (stopped) throw new DOMException("camera stopped", "InvalidStateError");
      const context = motion.getContext("2d", { willReadFrequently: true })!;
      context.drawImage(video, 0, 0, motion.width, motion.height);
      return context.getImageData(0, 0, motion.width, motion.height).data;
    },
    onLost: (callback) => {
      lost = callback;
    },
    stop() {
      if (stopped) return;
      stopped = true;
      clearInterval(watchdog);
      release();
    },
  };
}

/**
 * iOS Safari moves sound to the earpiece while the microphone is in use, and
 * mutes a page's sound when the phone is on silent; naming the session avoids
 * both ("playback" is the loudspeaker, silent switch ignored). Ignored elsewhere.
 */
function audioSession(type: "play-and-record" | "playback" | "auto") {
  const session = (navigator as Navigator & { audioSession?: { type: string } }).audioSession;
  if (session) session.type = type;
}

async function record(seconds: number, signal: AbortSignal, stop?: AbortSignal): Promise<Blob> {
  audioSession("play-and-record");
  let stream: MediaStream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: true, video: false });
  } catch (error) {
    audioSession("auto");
    throw error;
  }
  try {
    signal.throwIfAborted();
    const recorder = new MediaRecorder(stream);
    const chunks: Blob[] = [];
    recorder.ondataavailable = (event) => chunks.push(event.data);
    await new Promise<void>((resolve, reject) => {
      const end = () => {
        if (recorder.state !== "inactive") recorder.stop();
      };
      const timer = setTimeout(end, seconds * 1000);
      const abort = () => {
        clearTimeout(timer);
        recorder.onstop = null;
        if (recorder.state !== "inactive") recorder.stop();
        reject(signal.reason);
      };
      signal.addEventListener("abort", abort, { once: true });
      recorder.onstop = () => {
        clearTimeout(timer);
        signal.removeEventListener("abort", abort);
        stop?.removeEventListener("abort", end);
        resolve();
      };
      recorder.onerror = () => reject(new DOMException("recording failed", "UnknownError"));
      recorder.start();
      // The person may have let go while the browser was still asking for access.
      if (stop?.aborted) end();
      else stop?.addEventListener("abort", end, { once: true });
    });
    // Whatever the recorder produced (WebM, MP4…) is decoded, resampled and rewritten as mono WAV.
    const encoded = await new Blob(chunks).arrayBuffer();
    // Stopped before the recorder produced anything: nothing to decode.
    if (!encoded.byteLength) return new Blob([encodeWav(new Float32Array(0), AUDIO_RATE)], { type: "audio/wav" });
    const decoded = await new OfflineAudioContext(1, 1, AUDIO_RATE).decodeAudioData(encoded);
    const mono = new Float32Array(decoded.length);
    for (let channel = 0; channel < decoded.numberOfChannels; channel++) {
      const data = decoded.getChannelData(channel);
      for (let i = 0; i < data.length; i++) mono[i] += data[i] / decoded.numberOfChannels;
    }
    return new Blob([encodeWav(mono, decoded.sampleRate)], { type: "audio/wav" });
  } finally {
    stopTracks(stream);
    audioSession("auto");
  }
}

/** One context for the page: iOS only lets it start from a tap, then it can play at any time. */
let context: AudioContext | null = null;
const audioContext = () => (context ??= new AudioContext());

/** Time allowed on top of a sound's own length before giving it up. */
const PLAY_GRACE_MS = 5_000;

async function play(sound: Blob, signal: AbortSignal): Promise<void> {
  signal.throwIfAborted();
  audioSession("playback");
  try {
    const ctx = audioContext();
    // Without an earlier tap `resume` stays pending for ever.
    if (ctx.state !== "running") await bounded(ctx.resume(), 1_000, signal);
    if (ctx.state !== "running") throw new DOMException("sound is locked", "NotAllowedError");
    const buffer = await ctx.decodeAudioData(await sound.arrayBuffer());
    signal.throwIfAborted();
    await new Promise<void>((resolve, reject) => {
      const source = ctx.createBufferSource();
      source.buffer = buffer;
      source.connect(ctx.destination);
      const finish = (error?: unknown) => {
        clearTimeout(timer);
        signal.removeEventListener("abort", abort);
        source.onended = null;
        source.disconnect();
        if (error) reject(error);
        else resolve();
      };
      const abort = () => {
        source.stop();
        finish(signal.reason);
      };
      const timer = setTimeout(
        () => {
          source.stop();
          finish(new DOMException("sound timed out", "TimeoutError"));
        },
        buffer.duration * 1000 + PLAY_GRACE_MS,
      );
      source.onended = () => finish();
      signal.addEventListener("abort", abort, { once: true });
      source.start();
    });
  } finally {
    audioSession("auto");
  }
}

function say(text: string, language: string | undefined, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    const utterance = new SpeechSynthesisUtterance(text);
    utterance.lang = language || document.documentElement.lang || "en";
    const installed = pickVoice(speechSynthesis.getVoices(), utterance.lang);
    if (installed) {
      utterance.voice = installed;
      utterance.lang = installed.lang;
    }
    audioSession("playback");
    const finish = (error?: unknown) => {
      clearTimeout(timer);
      signal.removeEventListener("abort", abort);
      audioSession("auto");
      if (error) reject(error);
      else resolve();
    };
    const abort = () => {
      speechSynthesis.cancel();
      finish(signal.reason);
    };
    // Some mobile browsers never fire `end`; do not leave the call hanging.
    const timer = setTimeout(() => {
      speechSynthesis.cancel();
      finish(new DOMException("speech timed out", "TimeoutError"));
    }, 10_000 + text.length * 150);
    utterance.onend = () => finish();
    utterance.onerror = () => finish(new DOMException("speech failed", "UnknownError"));
    signal.addEventListener("abort", abort, { once: true });
    // Safari can leave the queue paused after the page was in the background.
    speechSynthesis.resume();
    speechSynthesis.speak(utterance);
  });
}

function recognitionConstructor(): (new () => Recognition) | undefined {
  if (typeof window === "undefined") return undefined;
  const scope = window as unknown as Record<string, (new () => Recognition) | undefined>;
  return scope.SpeechRecognition ?? scope.webkitSpeechRecognition;
}

/** `listen` over the browser's own recognition, with the same session naming as `record`. */
async function recognise(options: ListenOptions): Promise<string> {
  const Constructor = recognitionConstructor()!;
  audioSession("play-and-record");
  try {
    return await listen(() => new Constructor(), {
      ...options,
      language: options.language || document.documentElement.lang || undefined,
    });
  } finally {
    audioSession("auto");
  }
}

export const browserMedia: MediaBackend = {
  get listen() {
    return recognitionConstructor() ? recognise : undefined;
  },
  support() {
    const capture = typeof navigator !== "undefined" && !!navigator.mediaDevices?.getUserMedia;
    return {
      camera: capture,
      microphone: capture && typeof MediaRecorder !== "undefined" && typeof OfflineAudioContext !== "undefined",
      speaker: typeof window !== "undefined" && "speechSynthesis" in window,
      playback: typeof AudioContext !== "undefined",
    };
  },
  async requestPermission(kind: PermissionKind, facing?: Facing) {
    const stream =
      kind === "camera"
        ? await cameraStream(facing ?? "environment")
        : await navigator.mediaDevices.getUserMedia({ audio: true, video: false });
    stopTracks(stream);
  },
  async permissionState(kind) {
    try {
      const status = await navigator.permissions.query({ name: kind as PermissionName });
      return status.state;
    } catch {
      return "unknown";
    }
  },
  openCamera,
  record,
  say,
  play,
  unlockSpeech() {
    if (typeof AudioContext !== "undefined") {
      // A silent sample started inside the tap is what unlocks sound on iOS.
      const ctx = audioContext();
      void ctx.resume().catch(() => {});
      const source = ctx.createBufferSource();
      source.buffer = ctx.createBuffer(1, 1, ctx.sampleRate);
      source.connect(ctx.destination);
      source.start();
    }
    // Safari ignores an empty utterance, so a silent space is spoken.
    if (!("speechSynthesis" in window) || speechSynthesis.speaking) return;
    const silent = new SpeechSynthesisUtterance(" ");
    silent.volume = 0;
    speechSynthesis.speak(silent);
  },
};
