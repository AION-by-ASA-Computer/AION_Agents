/**
 * Who turns speech into text for a microphone, and text into speech for a
 * speaker: the server's default, another engine the administrator offers, or
 * the device itself. Pure rules; the Gateway enforces them.
 */

import type { ChildDevice } from "./api.ts";

export type SpeechKind = "stt" | "tts";

/** `GET /v1/me/devices/speech-engines`: names only, never addresses or keys. */
export type SpeechEngines = {
  items: { id: string; name: string }[];
  default: { name: string; source: "server" | "service" | "device" };
  /** The administrator's rule; whether the device can is in its capabilities. */
  deviceAllowed: boolean;
};

export const speechKind = (child: ChildDevice): SpeechKind | null =>
  child.class === "microphone" ? "stt" : child.class === "speaker" ? "tts" : null;

/** Value of the choice for the device's own engine; `""` stands for the default. */
export const OWN = "device";

/** The values the person can pick for this part. */
export function engineValues(child: ChildDevice, engines: SpeechEngines): string[] {
  const kind = speechKind(child);
  const able = child.declared_capabilities.includes(kind === "stt" ? "mic.transcribe" : "speaker.say");
  // A speaker whose default already is its own voice has no second entry for it.
  const redundant = kind === "tts" && engines.default.source === "device";
  const own = engines.deviceAllowed && able && !redundant;
  const values = ["", ...engines.items.map((e) => e.id), ...(own ? [OWN] : [])];
  // What is chosen stays listed, so the card never shows something else.
  const chosen = child.speech_engine;
  return chosen === OWN && !values.includes(OWN) ? [...values, OWN] : values;
}
