"use client";

/**
 * Settings → Audio, second half: which voice reads answers aloud on devices.
 *
 * "off" (default) leaves it to the phone or speaker; "local" is the integrated
 * voice on this server, one model per language downloaded from here (size and
 * licence shown first); "remote" uses an OpenAI-compatible
 * `POST {base}/audio/speech` on a server the company chooses. The integrated and
 * the remote voice also give chat messages their "Listen" button.
 * Unlike the rest of the page it saves itself (`/admin/tts/settings`), because
 * the key is write-only: it is never read back, only replaced or removed.
 */

import { useCallback, useEffect, useState } from "react";
import { Download, Loader2, Save, Volume2 } from "lucide-react";
import { filterModelsForKind, modelIdsFromProbe, runModelProbe } from "@/lib/llm-probe";
import { apiFetch } from "@/lib/api/headers";
import { apiBase } from "@/lib/api";
import { groupVoices, languageName as nameOfLanguage, voiceName } from "@/lib/voices";
import { inputCls, outlineBtn, solidBtn } from "@/components/ui/classes";
import { ChoiceList, Field, FieldGrid, Group, ModelField, Note, ProbeBar, SecretInput, SectionHead, TextInput, useSettingsReadOnly } from "./ui";
import { useProbe } from "./useProbe";
import { K, type Notify, type T } from "./types";

const m = `${K}.tts`;

// Poll interval while a model download runs in the backend.
const POLL_MS = 2500;

type Mode = "off" | "local" | "remote";
type LocalModel = {
  name: string;
  language: string;
  tier: "fast" | "quality";
  voice: string;
  installed: boolean;
  size_bytes: number;
  voices_installed: string[];
  /** Installed, or downloadable when tried or saved. */
  voices_offered: string[];
  /** Seconds of sound per second of work; null until the model has spoken. */
  speed: number | null;
};
type LocalVoice = {
  name: string;
  language: string;
  license: string;
  source: string;
  gender: "" | "f" | "m";
  synthetic: boolean;
  size_fast: number | null;
  size_quality: number | null;
};
type LocalStatus = {
  library_available: boolean;
  license: string;
  attribution: string;
  source_url: string;
  models: LocalModel[];
  voices: LocalVoice[];
  download: { model: string | null; state: "idle" | "running" | "done" | "error"; error: string | null; progress: number | null };
};
type Saved = {
  mode: Mode;
  local_model: string;
  local_voice: string;
  base_url: string;
  has_key: boolean;
  model: string;
  voice: string;
  speed: number | null;
  language: string;
  instructions: string;
  timeout: number;
};
/** Numbers are edited as text; `api_key` null means "keep the saved one". */
type Form = {
  mode: Mode;
  local_model: string;
  local_voice: string;
  base_url: string;
  api_key: string | null;
  model: string;
  voice: string;
  speed: string;
  language: string;
  instructions: string;
  timeout: string;
};

const toForm = (s: Saved): Form => ({
  mode: s.mode,
  local_model: s.local_model,
  local_voice: s.local_voice,
  base_url: s.base_url,
  api_key: null,
  model: s.model,
  voice: s.voice,
  speed: s.speed == null ? "" : String(s.speed),
  language: s.language,
  instructions: s.instructions,
  timeout: String(s.timeout),
});

const toBody = (f: Form) => ({
  ...f,
  base_url: f.base_url.trim(),
  speed: f.speed.trim() ? Number(f.speed.replace(",", ".")) : null,
  timeout: Number(f.timeout) || 30,
});

export function TtsSection({ t, notify }: { t: T; notify: Notify }) {
  const readOnly = useSettingsReadOnly();
  const probe = useProbe();
  const [saved, setSaved] = useState<Saved | null>(null);
  const [form, setForm] = useState<Form | null>(null);
  const [voices, setVoices] = useState<string[]>([]);
  const [busy, setBusy] = useState<"" | "save" | "try">("");
  const [soundUrl, setSoundUrl] = useState("");
  const [problem, setProblem] = useState("");
  const [local, setLocal] = useState<LocalStatus | null>(null);

  const loadModels = useCallback(async () => {
    const res = await apiFetch(`${apiBase()}/admin/tts/local-models`).catch(() => null);
    if (res?.ok) setLocal(await res.json());
  }, []);
  const showModels = form?.mode === "local";
  const downloading = local?.download.state === "running";

  // Fetched only when shown, then polled while a download runs.
  useEffect(() => {
    if (!showModels) return;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- fetch on show
    void loadModels();
    if (!downloading) return;
    const id = setInterval(() => void loadModels(), POLL_MS);
    return () => clearInterval(id);
  }, [showModels, downloading, loadModels]);

  const accept = useCallback((s: Saved) => {
    setSaved(s);
    setForm(toForm(s));
  }, []);

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      const res = await apiFetch(`${apiBase()}/admin/tts/settings`);
      if (res.ok && !cancelled) accept(await res.json());
    })().catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [accept]);

  useEffect(() => () => URL.revokeObjectURL(soundUrl), [soundUrl]);

  if (!saved || !form) return null;

  const change = (patch: Partial<Form>) => {
    setForm({ ...form, ...patch });
    setProblem("");
  };
  const dirty = JSON.stringify(form) !== JSON.stringify(toForm(saved));
  const post = (path: string, method: string, body: unknown) =>
    apiFetch(`${apiBase()}/admin/tts/${path}`, { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

  /** The server's answer in plain words, with its own message when it gave one. */
  const explain = async (res: Response) => {
    const detail = (await res.json().catch(() => null))?.detail;
    const code = typeof detail?.code === "string" ? detail.code : "";
    const known = ["library_missing", "model_missing", "voice_download_failed", "voice_missing", "busy", "failed", "no_voice_engine", "unauthorized", "rejected", "timeout", "unreachable", "bad_audio", "too_large", "too_long", "address_required"];
    const text = known.includes(code) ? t(`${m}.errors.${code}`) : t(`${m}.errors.other`);
    return detail?.message ? `${text} (${detail.message})` : text;
  };

  const validUrl = () => /^https?:\/\/\S+$/.test(form.base_url.trim());

  /** Test address and key: list the models and, where the server can, its voices. */
  const runProbe = async () => {
    if (!validUrl()) return setProblem(t(`${m}.errors.address_required`));
    probe.setProbing(true);
    probe.setLatency(null);
    setProblem("");
    try {
      const found = await post("voices", "POST", toBody(form));
      setVoices(found.ok ? (await found.json()).voices : []);
      const result = await runModelProbe(apiFetch, apiBase(), {
        provider: "vllm",
        api_base_url: form.base_url.trim().replace(/\/audio\/speech\/?$/, ""),
        api_key: form.api_key || null,
      });
      const ids = filterModelsForKind(modelIdsFromProbe(result), "tts");
      probe.setIds(ids);
      probe.setTested(true);
      probe.setManual(ids.length === 0);
      probe.setLatency(result.latency_ms);
      if (ids.length > 0 && !ids.includes(form.model)) change({ model: ids[0] });
    } catch (err) {
      probe.reset();
      setProblem(err instanceof Error ? err.message : t(`${m}.errors.other`));
    } finally {
      probe.setProbing(false);
    }
  };

  const tryVoice = async () => {
    if (form.mode === "remote" && !validUrl()) return setProblem(t(`${m}.errors.address_required`));
    setBusy("try");
    setProblem("");
    setSoundUrl("");
    try {
      const res = await post("test", "POST", { ...toBody(form), text: t(`${m}.sample`) });
      if (res.ok) setSoundUrl(URL.createObjectURL(await res.blob()));
      else setProblem(await explain(res));
      // Trying fetches the voice and measures the speed: show both.
      if (form.mode === "local") await loadModels();
    } catch {
      setProblem(t(`${m}.errors.other`));
    } finally {
      setBusy("");
    }
  };

  const save = async () => {
    if (form.mode === "remote" && !validUrl()) return setProblem(t(`${m}.errors.address_required`));
    setBusy("save");
    setProblem("");
    try {
      const res = await post("settings", "PUT", toBody(form));
      if (!res.ok) return setProblem(await explain(res));
      accept(await res.json());
      notify(t(`${m}.saved`), "success");
    } catch {
      setProblem(t(`${m}.errors.other`));
    } finally {
      setBusy("");
    }
  };

  const removing = form.api_key === "";

  const startDownload = async () => {
    const res = await post(`local-models/${encodeURIComponent(form.local_model)}/download`, "POST", {}).catch(() => null);
    if (res?.ok) setLocal(await res.json());
    else notify(t(res?.status === 409 ? `${m}.download_busy` : `${m}.download_failed`), "error");
  };

  const chosen = local?.models.find((x) => x.name === form.local_model);
  const downloadingThis = downloading && local?.download.model === form.local_model;
  const megabytes = (bytes: number) => Math.round(bytes / 1_000_000);
  const languageName = (code: string) => nameOfLanguage(t, code);
  const offered = local?.voices.filter((v) => chosen?.voices_offered.includes(v.name)) ?? [];
  const groups = groupVoices(offered, chosen?.language ?? "");
  // A saved voice whose file is gone stays visible, so that it can be changed.
  const missing = form.local_voice !== "" && !!chosen && !chosen.voices_offered.includes(form.local_voice);
  const voiceOption = (v: LocalVoice) => (
    <option key={v.name} value={v.name}>
      {[voiceName(v.name), v.gender && t(`${m}.gender.${v.gender}`), v.language !== chosen?.language && languageName(v.language)].filter(Boolean).join(" · ")}
    </option>
  );
  const voice = local?.voices.find((v) => v.name === (form.local_voice || chosen?.voice));

  const trial = !readOnly && (
    <div className="flex flex-wrap items-center gap-3 md:col-span-2">
      <button type="button" className={outlineBtn} disabled={busy !== ""} onClick={() => void tryVoice()}>
        {busy === "try" ? <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden /> : <Volume2 className="h-3.5 w-3.5" aria-hidden />}
        {t(`${m}.try`)}
      </button>
      {soundUrl && <audio controls autoPlay src={soundUrl} />}
    </div>
  );

  return (
    <div className="mt-10 flex flex-col gap-5 border-t border-border pt-8">
      <SectionHead title={t(`${m}.title`)} description={t(`${m}.description`)} />

      <Group>
        <ChoiceList<Mode>
          value={form.mode}
          onChange={(mode) => change({ mode })}
          label={t(`${m}.mode`)}
          options={[
            { value: "remote", title: t(`${m}.remote`), description: t(`${m}.remote_hint`) },
            { value: "local", title: t(`${m}.local`), description: t(`${m}.local_hint`) },
            { value: "off", title: t(`${m}.off`), description: t(`${m}.off_hint`) },
          ]}
        />
      </Group>

      {form.mode === "local" && local && (
        <Group title={t(`${m}.local_model`)} description={t(`${m}.local_model_hint`)}>
          <ChoiceList<string>
            value={form.local_model}
            onChange={(local_model) => {
              // A voice the other model cannot use does not follow to it.
              const offeredThere = local.models.find((x) => x.name === local_model)?.voices_offered ?? [];
              change({ local_model, local_voice: offeredThere.includes(form.local_voice) ? form.local_voice : "" });
            }}
            label={t(`${m}.local_model`)}
            options={local.models.map((x) => ({
              value: x.name,
              title: `${languageName(x.language)} · ${t(`${m}.tiers.${x.tier}`)}`,
              description: `${t(`${m}.model_info`, { voice: voiceName(x.voice), size: megabytes(x.size_bytes) })}${x.tier === "quality" ? ` · ${t(`${m}.slower`)}` : ""}`,
              extra: (
                <span className={`text-[11px] font-medium ${x.installed ? "text-success" : "text-muted-foreground"}`}>
                  {t(x.installed ? `${m}.installed` : `${m}.to_download`)}
                </span>
              ),
            }))}
          />
          <div className="flex flex-col gap-3 border-t border-border px-5 py-4">
            {chosen && (
              <label className="block text-sm font-medium">
                {t(`${m}.voice`)}
                <select className={`${inputCls} mt-1.5`} value={form.local_voice} disabled={readOnly} onChange={(e) => change({ local_voice: e.target.value })}>
                  <option value="">{t(`${m}.voice_default`, { voice: voiceName(chosen.voice) })}</option>
                  {missing && <option value={form.local_voice}>{voiceName(form.local_voice)}</option>}
                  <optgroup label={t(`${m}.voices_of`, { language: languageName(chosen.language) })}>{groups.own.map(voiceOption)}</optgroup>
                  <optgroup label={t(`${m}.voices_foreign`)}>{groups.foreign.map(voiceOption)}</optgroup>
                </select>
                {missing && <span className="mt-1 block text-xs font-normal text-warning">{t(`${m}.errors.voice_missing`)}</span>}
                {voice && !missing && (
                  <span className="mt-1 block text-xs font-normal leading-relaxed text-muted-foreground">
                    {voice.synthetic && `${t(`${m}.voices.${voice.name}`)} `}
                    {voice.language !== chosen.language && `${t(`${m}.accent`, { language: languageName(voice.language) })} `}
                    {t(`${m}.voice_origin`, { source: voice.source, license: voice.license })}{" "}
                    {chosen.voices_installed.includes(voice.name)
                      ? t(`${m}.installed`)
                      : t(`${m}.voice_fetch`, { size: megabytes((chosen.tier === "quality" ? voice.size_quality : voice.size_fast) ?? 0) })}
                  </span>
                )}
              </label>
            )}
            <p className="text-xs leading-relaxed text-muted-foreground">
              {t(`${m}.license`, { license: local.license, attribution: local.attribution })}{" "}
              <a className="underline" href={local.source_url} target="_blank" rel="noreferrer">
                {t(`${m}.source`)}
              </a>
            </p>
            {!local.library_available && <Note tone="warn">{t(`${m}.errors.library_missing`)}</Note>}
            {!readOnly && chosen && !chosen.installed && (
              <div>
                <button type="button" className={outlineBtn} disabled={downloading} onClick={() => void startDownload()}>
                  {downloadingThis ? <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden /> : <Download className="h-3.5 w-3.5" aria-hidden />}
                  {downloadingThis
                    ? t(`${m}.downloading`, { percent: Math.round((local.download.progress ?? 0) * 100) })
                    : t(`${m}.download`, { size: megabytes(chosen.size_bytes) })}
                </button>
              </div>
            )}
            {local.download.state === "error" && local.download.model === form.local_model && (
              <Note tone="warn">{t(`${m}.download_error`, { error: local.download.error || "" })}</Note>
            )}
            {chosen?.installed && local.library_available && trial}
            {chosen?.speed != null && (
              <Note tone={chosen.speed < 1 ? "warn" : undefined}>
                {t(`${m}.${chosen.speed < 1 ? "speed_slow" : "speed_measured"}`, { speed: chosen.speed })}
              </Note>
            )}
          </div>
        </Group>
      )}

      {form.mode === "remote" && (
        <Group title={t(`${m}.endpoint`)}>
          <FieldGrid>
            <Field label={t(`${m}.url`)} hint={t(`${m}.url_hint`)} wide>
              <TextInput
                value={form.base_url}
                mono
                placeholder="http://localhost:8005/v1"
                onChange={(base_url) => {
                  probe.reset();
                  setVoices([]);
                  change({ base_url });
                }}
              />
            </Field>
            <Field label={t(`${m}.token`)} hint={saved.has_key ? t(removing ? `${m}.key_removed` : `${m}.key_saved`) : t(`${m}.key_optional`)} wide>
              <SecretInput
                value={form.api_key ?? ""}
                placeholder={saved.has_key && !removing ? "••••••••" : ""}
                // Emptying the field again keeps the saved key.
                onChange={(v) => change({ api_key: v || null })}
                showLabel={t(`${K}.show_secret`)}
                hideLabel={t(`${K}.hide_secret`)}
              />
            </Field>
            {saved.has_key && !removing && !readOnly && (
              <div className="md:col-span-2">
                <button type="button" className={outlineBtn} onClick={() => change({ api_key: "" })}>
                  {t(`${m}.remove_key`)}
                </button>
              </div>
            )}
            <ProbeBar
              probing={probe.probing}
              onProbe={() => void runProbe()}
              label={t(`${m}.test`)}
              ok={probe.tested && probe.latency != null}
              okText={t(`${m}.test_ok`, { ms: probe.latency ?? 0, count: probe.ids.length })}
            />
            {/* The model can always be typed: many voice servers list none. */}
            <ModelField
              label={t(`${m}.model`)}
              manualLabel={t(`${m}.model`)}
              tested
              manual={!probe.tested || probe.manual}
              ids={probe.ids}
              value={form.model}
              onChange={(model) => change({ model })}
              hintBefore=""
              manualPlaceholder="tts-1"
            />
            <Field label={t(`${m}.voice`)} hint={t(voices.length > 0 ? `${m}.voice_listed` : `${m}.voice_hint`)} wide>
              <input
                value={form.voice}
                list="tts-voices"
                readOnly={readOnly}
                onChange={(e) => change({ voice: e.target.value })}
                autoComplete="off"
                spellCheck={false}
                className={`${inputCls} font-mono text-[13px]`}
              />
            </Field>
            <datalist id="tts-voices">
              {voices.map((v) => (
                <option key={v} value={v} />
              ))}
            </datalist>
            <Field label={t(`${m}.speed`)} hint={t(`${m}.optional`)}>
              <TextInput value={form.speed} onChange={(speed) => change({ speed })} placeholder="1.0" />
            </Field>
            <Field label={t(`${m}.language`)} hint={t(`${m}.optional`)}>
              <TextInput value={form.language} onChange={(language) => change({ language })} placeholder="it" />
            </Field>
            <Field label={t(`${m}.instructions`)} hint={t(`${m}.instructions_hint`)} wide>
              <TextInput value={form.instructions} onChange={(instructions) => change({ instructions })} />
            </Field>
            <Field label={t(`${m}.timeout`)}>
              <TextInput type="number" inputMode="numeric" value={form.timeout} onChange={(timeout) => change({ timeout })} placeholder="30" />
            </Field>
            {trial}
          </FieldGrid>
        </Group>
      )}

      <div aria-live="polite">{problem && <Note tone="warn">{problem}</Note>}</div>

      {!readOnly && (
        <div className="flex flex-wrap items-center justify-end gap-3">
          {dirty && <span className="mr-auto text-sm text-muted-foreground">{t(`${K}.page.unsaved`)}</span>}
          <button type="button" className={solidBtn} disabled={!dirty || busy !== ""} onClick={() => void save()}>
            {busy === "save" ? <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden /> : <Save className="h-3.5 w-3.5" aria-hidden />}
            {t(`${m}.save`)}
          </button>
        </div>
      )}
    </div>
  );
}
