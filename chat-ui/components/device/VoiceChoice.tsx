"use client";

/**
 * Which of the phone's voices reads aloud when the sound does not come from the
 * server. Shown only when the phone has several for the page's language.
 */

import { useMemo, useState, useSyncExternalStore } from "react";

import { authQuietBtnCls } from "@/components/auth/AuthShell";
import type { PhoneNode } from "@/lib/device-node/runtime";
import { pickVoice, voicesFor } from "@/lib/device-node/voice";
import { useT } from "@/lib/i18n/use-t";

/** Browsers load the voice list late and announce it with an event. */
function subscribe(changed: () => void): () => void {
  if (!("speechSynthesis" in window)) return () => {};
  speechSynthesis.addEventListener("voiceschanged", changed);
  return () => speechSynthesis.removeEventListener("voiceschanged", changed);
}

/** A string, so that React can compare one reading with the next. */
const installed = () =>
  "speechSynthesis" in window
    ? JSON.stringify(speechSynthesis.getVoices().map(({ voiceURI, name, lang }) => ({ voiceURI, name, lang })))
    : "[]";

export function VoiceChoice({ node, chosen }: { node: PhoneNode; chosen: string | undefined }) {
  const t = useT();
  const list = useSyncExternalStore(subscribe, installed, () => "[]");
  const language = typeof document === "undefined" ? "en" : document.documentElement.lang || "en";
  const voices = useMemo(() => voicesFor(JSON.parse(list) as { voiceURI: string; name: string; lang: string }[], language), [list, language]);
  const [trying, setTrying] = useState<AbortController | null>(null);
  if (voices.length < 2) return null;
  const value = pickVoice(voices, language, chosen)!.voiceURI;

  /** A tap, so Safari lets it speak. */
  const listen = () => {
    trying?.abort();
    const controller = new AbortController();
    setTrying(controller);
    node.unlockSpeech();
    void node.trySpeech(t("device.voice.sample"), controller.signal).catch(() => {});
  };

  return (
    <div className="mt-3 flex flex-col gap-2 border-t border-border/70 pt-3">
      <label className="flex flex-col gap-1 text-sm font-medium">
        {t("device.voice.label")}
        <select
          className="focus-ring min-h-12 rounded-xl border border-border/80 bg-background px-3 text-sm"
          value={value}
          onChange={(e) => node.setVoice(e.target.value)}
        >
          {voices.map((voice) => (
            <option key={voice.voiceURI} value={voice.voiceURI}>
              {voice.name} ({voice.lang})
            </option>
          ))}
        </select>
      </label>
      <button type="button" className={authQuietBtnCls} onClick={listen}>
        {t("device.voice.try")}
      </button>
      <p className="text-xs text-muted-foreground">
        {t("device.voice.hint")} {t("device.voice.silent")}
      </p>
    </div>
  );
}
