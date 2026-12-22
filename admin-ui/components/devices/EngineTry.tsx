"use client";

/**
 * "Try" of a catalogue engine: hear a sentence (voice), or say one and read
 * what was understood (transcription). The recording is sent once and not kept.
 */

import { useEffect, useRef, useState } from "react";
import { Loader2, Mic, Square, Volume2 } from "lucide-react";
import { apiBase } from "@/lib/api";
import { apiFetch } from "@/lib/api/headers";
import { useT } from "@/lib/i18n/use-t";
import { outlineBtn } from "@/components/ui/classes";
import { errorText, k } from "@/components/devices/shared";
import type { EngineKind } from "@/components/devices/engines";

const m = `${k}.engine`;
/** A forgotten recording stops by itself. */
const MAX_RECORDING_MS = 15_000;

export function EngineTry({ id, kind }: { id: string; kind: EngineKind }) {
  const t = useT();
  const [state, setState] = useState<"idle" | "recording" | "busy">("idle");
  const [soundUrl, setSoundUrl] = useState("");
  const [heard, setHeard] = useState<string | null>(null);
  const [error, setError] = useState("");
  const recorder = useRef<MediaRecorder | null>(null);

  useEffect(() => () => URL.revokeObjectURL(soundUrl), [soundUrl]);
  // Closing the dialog must release the microphone without sending anything.
  useEffect(
    () => () => {
      const active = recorder.current;
      if (!active) return;
      active.onstop = null;
      active.stream.getTracks().forEach((track) => track.stop());
    },
    [],
  );

  const send = async (body: BodyInit) => {
    setState("busy");
    try {
      const res = await apiFetch(`${apiBase()}/admin/speech/engines/${encodeURIComponent(id)}/test`, { method: "POST", body });
      if (!res.ok) {
        const detail = (await res.json().catch(() => null))?.detail;
        setError(errorText(t, { code: detail?.code ?? "", message: detail?.message ?? t(`${m}.failed`) }));
      } else if (kind === "tts") {
        setSoundUrl(URL.createObjectURL(await res.blob()));
      } else {
        const out = (await res.json()) as { ok: boolean; text?: string; message?: string };
        if (out.ok) setHeard(out.text ?? "");
        else setError(`${t(`${m}.failed`)} ${out.message ?? ""}`);
      }
    } catch {
      setError(t(`${m}.failed`));
    }
    setState("idle");
  };

  const clear = () => {
    setError("");
    setHeard(null);
    setSoundUrl("");
  };

  const record = async () => {
    clear();
    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch {
      setError(t(`${m}.mic_denied`));
      return;
    }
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

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-3">
        {kind === "tts" ? (
          <button
            type="button"
            className={outlineBtn}
            disabled={state !== "idle"}
            onClick={() => {
              clear();
              void send("{}");
            }}
          >
            {state === "busy" ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden /> : <Volume2 className="h-4 w-4" aria-hidden />}
            {t(`${m}.try_voice`)}
          </button>
        ) : state === "recording" ? (
          <button type="button" className={outlineBtn} onClick={() => recorder.current?.stop()}>
            <Square className="h-4 w-4" aria-hidden />
            {t(`${m}.stop`)}
          </button>
        ) : (
          <button type="button" className={outlineBtn} disabled={state !== "idle"} onClick={() => void record()}>
            {state === "busy" ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden /> : <Mic className="h-4 w-4" aria-hidden />}
            {t(`${m}.record`)}
          </button>
        )}
        {soundUrl && <audio controls autoPlay src={soundUrl} />}
      </div>
      <div aria-live="polite" className="text-sm">
        {heard !== null && <p className="text-muted-foreground">{heard ? t(`${m}.heard`, { text: heard }) : t(`${m}.nothing_heard`)}</p>}
        {error && <p className="text-destructive">{error}</p>}
      </div>
    </div>
  );
}
