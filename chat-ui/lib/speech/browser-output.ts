/**
 * The sound of "Listen" in a browser: one `<audio>` element, reused for every
 * piece. An element is used instead of Web Audio because on iPhone it is heard
 * with the silent switch on.
 */

import type { SpeechOutput } from "./speaker.ts";

/** A tenth of a second of silence, as an 8 kHz mono WAV. */
function silence(): string {
  const samples = 800;
  const header = new DataView(new ArrayBuffer(44));
  const text = (at: number, value: string) => [...value].forEach((c, i) => header.setUint8(at + i, c.charCodeAt(0)));
  text(0, "RIFF");
  header.setUint32(4, 36 + samples, true);
  text(8, "WAVEfmt ");
  header.setUint32(16, 16, true);
  header.setUint16(20, 1, true); // PCM
  header.setUint16(22, 1, true); // mono
  header.setUint32(24, 8000, true); // samples per second
  header.setUint32(28, 8000, true); // bytes per second
  header.setUint16(32, 1, true);
  header.setUint16(34, 8, true); // 8 bit, where silence is 128
  text(36, "data");
  header.setUint32(40, samples, true);
  const bytes = [...new Uint8Array(header.buffer), ...new Array<number>(samples).fill(128)];
  return `data:audio/wav;base64,${btoa(String.fromCharCode(...bytes))}`;
}

export function browserOutput(): SpeechOutput {
  let element: HTMLAudioElement | null = null;
  const audio = () => (element ??= new Audio());
  return {
    unlock() {
      // Safari allows later, scripted playback only on an element that played during a tap.
      audio().src = silence();
      void audio().play().catch(() => {});
    },
    play(sound, signal) {
      return new Promise((resolve, reject) => {
        const player = audio();
        const url = URL.createObjectURL(sound);
        const finish = (error?: unknown) => {
          player.onended = player.onerror = null;
          signal.removeEventListener("abort", abort);
          URL.revokeObjectURL(url);
          if (!error) return resolve();
          player.pause();
          reject(error);
        };
        const abort = () => finish(signal.reason);
        if (signal.aborted) return abort();
        signal.addEventListener("abort", abort, { once: true });
        player.onended = () => finish();
        player.onerror = () => finish(new Error("cannot_play"));
        player.src = url;
        player.play().catch(finish);
      });
    },
  };
}
