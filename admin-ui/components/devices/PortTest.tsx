"use client";

/**
 * "Test" of a connected company port: one real photo, 3-second recording,
 * sentence or reading (`POST /admin/devices/ports/{agent}/{name}/test`).
 * Captures need the admin token, so they are shown from a blob URL.
 */

import { useEffect, useState } from "react";
import { Loader2, Play } from "lucide-react";
import { apiBase } from "@/lib/api";
import { apiFetch } from "@/lib/api/headers";
import { useT } from "@/lib/i18n/use-t";
import { outlineBtn } from "@/components/ui/classes";
import { adminCall, errorText, k, type PortKind } from "@/components/devices/shared";

interface Result {
  ok: boolean;
  media_url?: string;
  transcript?: string;
  /** Camera: "picture_black". Speaker: why the server voice was not used. */
  warning?: string;
  voice?: "server" | "device";
  reading?: unknown;
  error?: { code: string; message: string };
}

export function PortTest({ base, kind }: { base: string; kind: PortKind }) {
  const t = useT();
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<Result | null>(null);
  const [mediaUrl, setMediaUrl] = useState("");
  const [error, setError] = useState("");

  useEffect(() => () => URL.revokeObjectURL(mediaUrl), [mediaUrl]);

  const run = async () => {
    setBusy(true);
    setResult(null);
    setError("");
    setMediaUrl("");
    const out = await adminCall<Result>(`${base}/test`, "POST");
    if (!("data" in out)) setError(errorText(t, out));
    else {
      setResult(out.data);
      if (out.data.error) setError(errorText(t, out.data.error));
      if (out.data.media_url) {
        const res = await apiFetch(`${apiBase()}${out.data.media_url}`);
        if (res.ok) setMediaUrl(URL.createObjectURL(await res.blob()));
      }
    }
    setBusy(false);
  };

  return (
    <div className="basis-full space-y-2">
      <button type="button" className={outlineBtn} disabled={busy} onClick={() => void run()}>
        {busy ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden /> : <Play className="h-4 w-4" aria-hidden />}
        {t(`${k}.ports.test`)}
      </button>
      <div aria-live="polite" className="space-y-2 text-sm">
        {error && <p className="text-destructive">{error}</p>}
        {result?.ok && <p className="text-success">{t(`${k}.ports.test_ok.${kind}`)}</p>}
        {result?.voice === "server" && <p className="text-muted-foreground">{t(`${k}.ports.server_voice`)}</p>}
        {result?.voice === "device" && result.warning && (
          <p className="text-warning">{t(`${k}.ports.voice_fallback`, { reason: t(`admin_settings.tts.errors.${result.warning}`) })}</p>
        )}
        {result?.warning === "picture_black" && <p className="text-warning">{t(`${k}.ports.picture_black`)}</p>}
        {/* eslint-disable-next-line @next/next/no-img-element -- blob URL */}
        {mediaUrl && kind === "camera" && <img src={mediaUrl} alt={t(`${k}.ports.test_picture`)} className="max-h-64 rounded-xl border border-border" />}
        {mediaUrl && kind === "microphone" && <audio controls src={mediaUrl} />}
        {result?.ok && kind === "microphone" && (
          <p className="text-muted-foreground">{result.transcript || t(`${k}.ports.no_transcript`)}</p>
        )}
        {result?.reading !== undefined && (
          <pre className="max-h-40 overflow-auto rounded-xl bg-secondary p-2 font-mono text-xs">{JSON.stringify(result.reading, null, 2)}</pre>
        )}
      </div>
    </div>
  );
}
