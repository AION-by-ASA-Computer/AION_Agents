"use client";

/**
 * Speech engine of a microphone or speaker port, part of the port form: the
 * one of Settings → Audio, the device's own, or a remote service whose fields
 * open right here. "Try" runs the values in the form, saved or not
 * (`POST /admin/devices/ports/{agent}/speech-test`).
 */

import { useState } from "react";
import Link from "next/link";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";
import { apiBase } from "@/lib/api";
import { groupVoices, languageName, voiceName } from "@/lib/voices";
import { apiFetch } from "@/lib/api/headers";
import { filterModelsForKind, modelIdsFromProbe, runModelProbe } from "@/lib/llm-probe";
import { inputCls, outlineBtn } from "@/components/ui/classes";
import { k, type PortSpeech, type SpeechDefaults, type SpeechMode } from "@/components/devices/shared";
import { SpeechTry } from "@/components/devices/SpeechTry";

const m = `${k}.speech`;

export interface SpeechForm {
  mode: SpeechMode;
  base_url: string;
  model: string;
  voice: string;
  /** Voice of the integrated text to speech; "" follows Settings. */
  local_voice: string;
  speed: string;
  language: string;
  timeout: string;
  /** A key typed now; `null` keeps the saved one, "" removes it. */
  api_key: string | null;
  has_key: boolean;
}

export function speechForm(kind: string, saved: PortSpeech | null): SpeechForm {
  return {
    // The backend's defaults: the server transcribes, the device speaks.
    mode: saved?.mode ?? (kind === "speaker" ? "device" : "integrated"),
    base_url: saved?.base_url ?? "",
    model: saved?.model ?? "",
    voice: saved?.mode === "integrated" ? "" : (saved?.voice ?? ""),
    local_voice: saved?.mode === "integrated" ? (saved.voice ?? "") : "",
    speed: saved?.speed == null ? "" : String(saved.speed),
    language: saved?.language ?? "",
    timeout: String(saved?.timeout ?? 30),
    api_key: null,
    has_key: saved?.has_key ?? false,
  };
}

/** The write shape of the API. */
export function speechBody(form: SpeechForm) {
  if (form.mode === "integrated") return { mode: form.mode, voice: form.local_voice };
  if (form.mode !== "remote") return { mode: form.mode };
  return {
    mode: form.mode,
    base_url: form.base_url.trim(),
    model: form.model.trim(),
    voice: form.voice.trim(),
    speed: form.speed.trim() ? Number(form.speed.replace(",", ".")) : null,
    language: form.language.trim(),
    timeout: Number(form.timeout) || 30,
    api_key: form.api_key,
  };
}

export function SpeechFields({
  kind,
  value,
  onChange,
  canOwn,
  userProvided,
  defaults,
  testPath,
  port,
}: {
  kind: "microphone" | "speaker";
  value: SpeechForm;
  onChange: (next: SpeechForm) => void;
  /** False when the connected company device cannot do it itself. */
  canOwn: boolean;
  userProvided: boolean;
  defaults?: SpeechDefaults["speaker"];
  testPath: string;
  /** The saved port, whose key "Try" may use. */
  port?: string;
}) {
  const t = useT();
  const [models, setModels] = useState<string[]>([]);
  const [found, setFound] = useState<number | null>(null);
  const [error, setError] = useState("");
  const set = (patch: Partial<SpeechForm>) => onChange({ ...value, ...patch });
  const voices = defaults?.voices ?? [];
  const groups = groupVoices(voices, defaults?.language ?? "");
  const missing = value.local_voice !== "" && !voices.some((v) => v.name === value.local_voice);
  const voiceOption = (v: (typeof voices)[number]) => (
    <option key={v.name} value={v.name}>
      {v.language === defaults?.language ? voiceName(v.name) : `${voiceName(v.name)} · ${languageName(t, v.language)}`}
    </option>
  );
  // A speaker speaks by itself unless told otherwise; a microphone is transcribed.
  const order: SpeechMode[] = kind === "speaker" ? ["device", "integrated", "remote"] : ["integrated", "device", "remote"];
  const options = order.filter((mode) => mode !== "device" || canOwn);

  /** Ask the server for its models; the name can always be typed instead. */
  const probe = async () => {
    setError("");
    setFound(null);
    try {
      const out = await runModelProbe(apiFetch, apiBase(), {
        provider: "vllm",
        api_base_url: value.base_url.trim().replace(/\/audio\/(speech|transcriptions)\/?$/, ""),
        api_key: value.api_key || null,
      });
      const ids = filterModelsForKind(modelIdsFromProbe(out), kind === "speaker" ? "tts" : "stt");
      setModels(ids);
      setFound(ids.length);
    } catch (err) {
      setError(err instanceof Error ? err.message : t(`${m}.failed`));
    }
  };

  const text = (field: "base_url" | "model" | "voice" | "speed" | "language" | "timeout", label: string, extra?: { placeholder?: string; list?: string }) => (
    <label className="block text-sm font-medium">
      {label}
      <input className={cn(inputCls, "mt-1.5")} value={value[field]} onChange={(e) => set({ [field]: e.target.value })} autoComplete="off" spellCheck={false} {...extra} />
    </label>
  );

  const hint = (mode: SpeechMode) => {
    if (mode === "integrated") {
      return (
        <>
          {defaults?.available ? t(`${m}.integrated_named`, { name: defaults.name }) : t(`${m}.not_configured`)}{" "}
          {defaults && !defaults.available && (
            <Link href="/settings#stt" className="underline">
              {t(`${m}.open_settings`)}
            </Link>
          )}
        </>
      );
    }
    if (mode === "remote") return t(`${m}.remote_hint_${kind}`);
    return (
      <>
        {t(`${m}.device_hint_${kind}`)}
        {userProvided && ` ${t(`${m}.if_supported`)}`}
      </>
    );
  };

  return (
    <fieldset className="space-y-2">
      <legend className="text-sm font-medium">{t(`${m}.title_${kind}`)}</legend>
      {options.map((mode) => (
        <label key={mode} className={cn("flex cursor-pointer gap-2 rounded-xl border px-3 py-2", value.mode === mode ? "border-foreground" : "border-border")}>
          <input
            type="radio"
            name={`speech-${kind}`}
            checked={value.mode === mode}
            disabled={mode === "integrated" && defaults?.available === false}
            onChange={() => set({ mode })}
          />
          <span>
            <span className="block text-sm font-medium">{t(`${m}.${mode}_${kind}`)}</span>
            <span className="block text-xs text-muted-foreground">{hint(mode)}</span>
          </span>
        </label>
      ))}

      {kind === "speaker" && value.mode === "integrated" && defaults?.voices && (
        <label className="block text-sm font-medium">
          {t(`${m}.voice`)}
          <select className={cn(inputCls, "mt-1.5")} value={value.local_voice} onChange={(e) => set({ local_voice: e.target.value })}>
            <option value="">{t(`${m}.voice_settings`, { voice: voiceName(defaults.default_voice ?? "") })}</option>
            {missing && <option value={value.local_voice}>{voiceName(value.local_voice)}</option>}
            <optgroup label={t("admin_settings.tts.voices_of", { language: languageName(t, defaults.language ?? "") })}>{groups.own.map(voiceOption)}</optgroup>
            <optgroup label={t("admin_settings.tts.voices_foreign")}>{groups.foreign.map(voiceOption)}</optgroup>
          </select>
          {missing && <span className="mt-1 block text-xs font-normal text-warning">{t("admin_devices.errors.speech_voice_not_installed")}</span>}
          {value.local_voice.startsWith("aion_") && !missing && <span className="mt-1 block text-xs font-normal">{t(`admin_settings.tts.voices.${value.local_voice}`)}</span>}
          <span className="mt-1 block text-xs font-normal text-muted-foreground">{t(`${m}.voice_hint`)}</span>
        </label>
      )}

      {value.mode === "remote" && (
        <div className="space-y-3 rounded-xl border border-border p-3">
          {text("base_url", t(`${m}.url`), { placeholder: "http://speech.local:8000/v1" })}
          <label className="block text-sm font-medium">
            {t(`${m}.key`)}
            <input
              type="password"
              className={cn(inputCls, "mt-1.5")}
              value={value.api_key ?? ""}
              placeholder={value.has_key && value.api_key === null ? "••••••••" : ""}
              onChange={(e) => set({ api_key: e.target.value || null })}
              autoComplete="new-password"
            />
            <span className="mt-1 block text-xs font-normal text-muted-foreground">{t(value.has_key ? `${m}.key_saved` : `${m}.key_optional`)}</span>
          </label>
          {value.has_key && value.api_key !== "" && (
            <button type="button" className={outlineBtn} onClick={() => set({ api_key: "" })}>
              {t(`${m}.remove_key`)}
            </button>
          )}
          <div className="flex flex-wrap items-center gap-3">
            <button type="button" className={outlineBtn} disabled={!value.base_url.trim()} onClick={() => void probe()}>
              {t(`${m}.probe`)}
            </button>
            {found !== null && <span className="text-sm text-muted-foreground">{t(`${m}.probe_ok`, { count: found })}</span>}
          </div>
          {error && <p className="text-sm text-destructive">{error}</p>}
          <div className="grid gap-3 sm:grid-cols-2">
            {text("model", t(`${m}.model`), { list: `speech-models-${kind}` })}
            {kind === "speaker" && text("voice", t(`${m}.voice`))}
            {kind === "speaker" && text("speed", t(`${m}.speed`), { placeholder: "1.0" })}
            {text("language", t(`${m}.language`), { placeholder: "it" })}
            {text("timeout", t(`${m}.timeout`))}
          </div>
          <datalist id={`speech-models-${kind}`}>
            {models.map((id) => (
              <option key={id} value={id} />
            ))}
          </datalist>
        </div>
      )}

      {((value.mode === "integrated" && defaults?.available) || (value.mode === "remote" && value.base_url.trim())) && (
        <SpeechTry key={`${value.mode}-${value.local_voice}`} kind={kind} path={testPath} body={{ kind, port, speech: speechBody(value) }} />
      )}
    </fieldset>
  );
}
