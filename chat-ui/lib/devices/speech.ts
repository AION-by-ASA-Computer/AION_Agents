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
  /** `source` "device": the default voice is the device's own, and `name` is empty. */
  default: { name: string; source: "server" | "service" | "device" };
  /** The administrator's rule; whether the device can is in its capabilities. */
  deviceAllowed: boolean;
};

/** What can be chosen for this part: a microphone listens, a speaker talks. */
export const speechKind = (child: ChildDevice): SpeechKind | null =>
  child.class === "microphone" ? "stt" : child.class === "speaker" ? "tts" : null;

/** Value of the choice for the device's own engine; `""` stands for the default. */
export const OWN = "device";

/** The values the person can pick for this part. */
export function engineValues(child: ChildDevice, engines: SpeechEngines, kind = speechKind(child)): string[] {
  const able = child.declared_capabilities.includes(kind === "stt" ? "mic.transcribe" : "speaker.say");
  // A speaker whose default already is its own voice has no second entry for it.
  const redundant = kind === "tts" && engines.default.source === "device";
  const own = engines.deviceAllowed && able && !redundant;
  const values = ["", ...engines.items.map((e) => e.id), ...(own ? [OWN] : [])];
  // What is chosen stays listed, so the card never shows something else.
  const chosen = child.speech_engine;
  return chosen === OWN && !values.includes(OWN) ? [...values, OWN] : values;
}

/**
 * The engine "Try" asks the server for, or `null` when only the device itself
 * could try it: from a computer that would be the computer's engine, not the phone's.
 */
export const tryable = (value: string, engines: SpeechEngines) =>
  value === OWN || (value === "" && engines.default.source === "device") ? null : value || "default";

/**
 * Why the saved choice is not what is used: the engine was removed or withdrawn
 * ("gone"), the administrator forbids the device's own ("not_allowed"), or the
 * device can no longer do it ("unable"). `null` when the choice holds.
 */
export function engineWarning(child: ChildDevice, engines: SpeechEngines): "gone" | "not_allowed" | "unable" | null {
  const chosen = child.speech_engine;
  if (!chosen) return null;
  if (chosen !== OWN) return engines.items.some((e) => e.id === chosen) ? null : "gone";
  if (child.effective === null) return "unable";
  return child.effective && child.effective.source !== "device" ? "not_allowed" : null;
}
