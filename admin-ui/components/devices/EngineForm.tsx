"use client";

/**
 * Add or change a catalogue engine. The same dialog from Settings → Audio and
 * from the device dialogs, so there is one catalogue and one form.
 */

import { useState } from "react";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";
import { apiBase } from "@/lib/api";
import { apiFetch } from "@/lib/api/headers";
import { modelIdsFromProbe, runModelProbe } from "@/lib/llm-probe";
import { Dialog } from "@/components/profiles/Dialog";
import { ghostBtn, inputCls, outlineBtn, solidBtn } from "@/components/ui/classes";
import { adminCall, errorText, k } from "@/components/devices/shared";
import type { Engine, EngineKind } from "@/components/devices/engines";

const m = `${k}.engine`;

export function EngineForm({
  kind,
  engine,
  onClose,
  onSaved,
}: {
  kind: EngineKind;
  /** Absent when adding one. */
  engine?: Engine;
  onClose: () => void;
  onSaved: (saved: Engine) => void;
}) {
  const t = useT();
  const [form, setForm] = useState({
    name: engine?.name ?? "",
    base_url: engine?.base_url ?? "",
    model: engine?.model ?? "",
    voice: engine?.voice ?? "",
    speed: engine?.speed == null ? "" : String(engine.speed),
    language: engine?.language ?? "",
    timeout: String(engine?.timeout ?? 30),
    available_to_users: engine?.available_to_users ?? false,
    enabled: engine?.enabled ?? true,
  });
  // null keeps the saved key, "" removes it.
  const [key, setKey] = useState<string | null>(null);
  const [models, setModels] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [found, setFound] = useState<number | null>(null);
  const set = (patch: Partial<typeof form>) => setForm((f) => ({ ...f, ...patch }));

  /** Ask the server for its models; the name can always be typed instead. */
  const probe = async () => {
    setError("");
    setFound(null);
    try {
      const out = await runModelProbe(apiFetch, apiBase(), {
        provider: "vllm",
        api_base_url: form.base_url.trim().replace(/\/audio\/(speech|transcriptions)\/?$/, ""),
        api_key: key || null,
      });
      const ids = modelIdsFromProbe(out);
      setModels(ids);
      setFound(ids.length);
    } catch (err) {
      setError(err instanceof Error ? err.message : t(`${m}.failed`));
    }
  };

  const save = async () => {
    setBusy(true);
    setError("");
    const out = await adminCall<Engine>(`/admin/speech/engines${engine ? `/${encodeURIComponent(engine.id)}` : ""}`, engine ? "PUT" : "POST", {
      ...form,
      kind,
      base_url: form.base_url.trim(),
      speed: form.speed.trim() ? Number(form.speed.replace(",", ".")) : null,
      timeout: Number(form.timeout) || 30,
      api_key: key,
    });
    setBusy(false);
    if ("data" in out) onSaved(out.data);
    else setError(errorText(t, out));
  };

  const text = (field: "name" | "base_url" | "model" | "voice" | "speed" | "language" | "timeout", label: string, extra?: { placeholder?: string; list?: string; required?: boolean }) => (
    <label className="block text-sm font-medium">
      {label}
      <input className={cn(inputCls, "mt-1.5")} value={form[field]} onChange={(e) => set({ [field]: e.target.value })} autoComplete="off" spellCheck={false} {...extra} />
    </label>
  );

  return (
    <Dialog title={t(`${m}.${engine ? "edit" : "new"}_${kind}`)} closeLabel={t(`${k}.close`)} onClose={onClose}>
      <form
        className="space-y-4"
        onSubmit={(e) => {
          e.preventDefault();
          void save();
        }}
      >
        {text("name", t(`${m}.name`), { required: true })}
        {text("base_url", t(`${m}.url`), { placeholder: "http://speech.local:8000/v1", required: true })}
        <label className="block text-sm font-medium">
          {t(`${m}.key`)}
          <input type="password" className={cn(inputCls, "mt-1.5")} value={key ?? ""} placeholder={engine?.has_key && key === null ? "••••••••" : ""} onChange={(e) => setKey(e.target.value || null)} autoComplete="new-password" />
          <span className="mt-1 block text-xs font-normal text-muted-foreground">{t(engine?.has_key ? `${m}.key_saved` : `${m}.key_optional`)}</span>
        </label>
        {engine?.has_key && key !== "" && (
          <button type="button" className={outlineBtn} onClick={() => setKey("")}>
            {t(`${m}.remove_key`)}
          </button>
        )}
        <div className="flex flex-wrap items-center gap-3">
          <button type="button" className={outlineBtn} disabled={!form.base_url.trim()} onClick={() => void probe()}>
            {t(`${m}.probe`)}
          </button>
          {found !== null && <span className="text-sm text-muted-foreground">{t(`${m}.probe_ok`, { count: found })}</span>}
        </div>
        <div className="grid gap-4 sm:grid-cols-2">
          {text("model", t(`${m}.model`), { list: "speech-engine-models" })}
          {kind === "tts" && text("voice", t(`${m}.voice`))}
          {kind === "tts" && text("speed", t(`${m}.speed`), { placeholder: "1.0" })}
          {text("language", t(`${m}.language`), { placeholder: "it" })}
          {text("timeout", t(`${m}.timeout`))}
        </div>
        <datalist id="speech-engine-models">
          {models.map((id) => (
            <option key={id} value={id} />
          ))}
        </datalist>
        <label className="flex items-start gap-2 text-sm">
          <input type="checkbox" className="mt-1" checked={form.available_to_users} onChange={(e) => set({ available_to_users: e.target.checked })} />
          <span>
            {t(`${m}.users`)}
            <span className="block text-xs text-muted-foreground">{t(`${m}.users_hint`)}</span>
          </span>
        </label>
        {engine && (
          <label className="flex items-center gap-2 text-sm">
            <input type="checkbox" checked={form.enabled} onChange={(e) => set({ enabled: e.target.checked })} />
            {t(`${m}.enabled`)}
          </label>
        )}
        {error && <p className="text-sm text-destructive">{error}</p>}
        <div className="flex justify-end gap-2 pt-1">
          <button type="button" className={ghostBtn} onClick={onClose}>
            {t(`${k}.cancel`)}
          </button>
          <button type="submit" className={solidBtn} disabled={busy}>
            {t(`${m}.save`)}
          </button>
        </div>
      </form>
    </Dialog>
  );
}
