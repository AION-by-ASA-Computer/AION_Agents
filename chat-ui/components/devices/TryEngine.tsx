"use client";

/**
 * "Try" of a speech engine before relying on it: hear a sentence in the chosen
 * voice, or say one and read what was understood. The recording is made with
 * this computer's microphone, sent once to the engine and not kept.
 */

import { useEffect, useRef, useState } from "react";
import { Loader2, Mic, Square, Volume2 } from "lucide-react";

import { Note, outlineBtn } from "@/components/settings/ui";
import { DeviceApiError, type DevicesApi } from "@/lib/devices/api";
import type { SpeechKind } from "@/lib/devices/speech";
import { useT } from "@/lib/i18n/use-t";

/** A forgotten recording stops by itself. */
const MAX_RECORDING_MS = 15_000;

export function TryEngine({ api, kind, engine }: { api: DevicesApi; kind: SpeechKind; engine: string }) {
  const t = useT();
  const [state, setState] = useState<"idle" | "recording" | "busy">("idle");
  const [sound, setSound] = useState("");
  const [heard, setHeard] = useState<string | null>(null);
  const [error, setError] = useState<"failed" | "rate" | "mic" | null>(null);
  const recorder = useRef<MediaRecorder | null>(null);
  const mounted = useRef(true);

  useEffect(() => () => URL.revokeObjectURL(sound), [sound]);
  // Closing the dialog releases the microphone and sends nothing.
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      const active = recorder.current;
      if (!active) return;
      active.onstop = null;
      active.stream.getTracks().forEach((track) => track.stop());
    };
  }, []);

  const send = async (recording?: Blob) => {
    setState("busy");
    try {
      const out = await api.tryEngine(kind, engine, recording);
      if (!mounted.current) return;
      if ("sound" in out) setSound(URL.createObjectURL(out.sound));
      else setHeard(out.text);
    } catch (e) {
      setError(e instanceof DeviceApiError && e.status === 429 ? "rate" : "failed");
    }
    setState("idle");
  };

  const record = async () => {
    setState("busy");
    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch {
      setError("mic");
      setState("idle");
      return;
    }
    // Closed while the browser was asking for permission.
    if (!mounted.current) return stream.getTracks().forEach((track) => track.stop());
    const chunks: Blob[] = [];
    const next = new MediaRecorder(stream);
    next.ondataavailable = (e) => chunks.push(e.data);
    next.onstop = () => {
      stream.getTracks().forEach((track) => track.stop());
      recorder.current = null;
      void send(new Blob(chunks, { type: next.mimeType }));
    };
    recorder.current = next;
    next.start();
    setState("recording");
    setTimeout(() => next.state === "recording" && next.stop(), MAX_RECORDING_MS);
  };

  const start = () => {
    setError(null);
    setHeard(null);
    setSound("");
    void (kind === "stt" ? record() : send());
  };

  const Icon = state === "busy" ? Loader2 : state === "recording" ? Square : kind === "stt" ? Mic : Volume2;
  return (
    <div className="space-y-1.5">
      <div className="flex flex-wrap items-center gap-3">
        <button type="button" className={outlineBtn} disabled={state === "busy"} onClick={state === "recording" ? () => recorder.current?.stop() : start}>
          <Icon className={state === "busy" ? "size-4 animate-spin" : "size-4"} aria-hidden />
          {t(state === "recording" ? "devicesPage.speech.try_stop" : kind === "stt" ? "devicesPage.speech.try_stt" : "devicesPage.speech.try_tts")}
        </button>
        {sound ? <audio controls autoPlay src={sound} className="h-9 max-w-full" /> : null}
      </div>
      <div aria-live="polite">
        {heard !== null ? (
          <p className="text-sm text-muted-foreground">{heard ? t("devicesPage.speech.try_heard", { text: heard }) : t("devicesPage.speech.try_silence")}</p>
        ) : null}
        {error ? <Note tone="error">{t(`devicesPage.speech.try_${error}`)}</Note> : null}
      </div>
    </div>
  );
}
