"use client";

/**
 * "Try" of the engine in the port form: hear a sentence (speaker), or say one
 * and read what was understood (microphone). The recording is sent once and
 * not kept.
 */

import { useEffect, useRef, useState } from "react";
import { Loader2, Mic, Square, Volume2 } from "lucide-react";
import { apiBase } from "@/lib/api";
import { apiFetch } from "@/lib/api/headers";
import { useT } from "@/lib/i18n/use-t";
import { outlineBtn } from "@/components/ui/classes";
import { errorText, k } from "@/components/devices/shared";

const m = `${k}.speech`;
/** A forgotten recording stops by itself. */
const MAX_RECORDING_MS = 15_000;

/** The recording as base64, the form the test request carries it in. */
function base64(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(",", 2)[1] ?? "");
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(blob);
  });
}

export function SpeechTry({ kind, path, body }: { kind: "microphone" | "speaker"; path: string; body: Record<string, unknown> }) {
  const t = useT();
  const [state, setState] = useState<"idle" | "recording" | "busy">("idle");
  const [soundUrl, setSoundUrl] = useState("");
  const [heard, setHeard] = useState<string | null>(null);
  const [error, setError] = useState("");
  const recorder = useRef<MediaRecorder | null>(null);
  // The form may change while recording: send what is in it when it stops.
  const latest = useRef(body);
  useEffect(() => {
    latest.current = body;
  });

  useEffect(() => () => URL.revokeObjectURL(soundUrl), [soundUrl]);
  // Closing the form must release the microphone without sending anything.
  useEffect(
    () => () => {
      const active = recorder.current;
      if (!active) return;
      active.onstop = null;
      active.stream.getTracks().forEach((track) => track.stop());
    },
    [],
  );

  const send = async (audio?: Blob) => {
    setState("busy");
    try {
      const res = await apiFetch(`${apiBase()}${path}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...latest.current, ...(audio ? { audio: await base64(audio) } : {}) }),
      });
      if (!res.ok) {
        const detail = (await res.json().catch(() => null))?.detail;
        setError(errorText(t, { code: detail?.code ?? "", message: detail?.message ?? t(`${m}.failed`) }));
      } else if (kind === "speaker") {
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

  const busyIcon = <Loader2 className="h-4 w-4 animate-spin" aria-hidden />;
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-3">
        {kind === "speaker" ? (
          <button
            type="button"
            className={outlineBtn}
            disabled={state !== "idle"}
            onClick={() => {
              clear();
              void send();
            }}
          >
            {state === "busy" ? busyIcon : <Volume2 className="h-4 w-4" aria-hidden />}
            {t(`${m}.try_voice`)}
          </button>
        ) : state === "recording" ? (
          <button type="button" className={outlineBtn} onClick={() => recorder.current?.stop()}>
            <Square className="h-4 w-4" aria-hidden />
            {t(`${m}.stop`)}
          </button>
        ) : (
          <button type="button" className={outlineBtn} disabled={state !== "idle"} onClick={() => void record()}>
            {state === "busy" ? busyIcon : <Mic className="h-4 w-4" aria-hidden />}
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
