"use client";

/**
 * Settings → Audio, second half: which voice reads answers aloud on devices.
 *
 * "device" (default) leaves it to the phone or speaker; "remote" uses an
 * OpenAI-compatible `POST {base}/audio/speech` on a server the company chooses.
 * Unlike the rest of the page it saves itself (`/admin/tts/settings`), because
 * the key is write-only: it is never read back, only replaced or removed.
 */

import { useCallback, useEffect, useState } from "react";
import { Loader2, Save, Volume2 } from "lucide-react";
import { filterModelsForKind, modelIdsFromProbe, runModelProbe } from "@/lib/llm-probe";
import { apiFetch } from "@/lib/api/headers";
import { apiBase } from "@/lib/api";
import { inputCls, outlineBtn, solidBtn } from "@/components/ui/classes";
import { ChoiceList, Field, FieldGrid, Group, ModelField, Note, ProbeBar, SecretInput, SectionHead, TextInput, useSettingsReadOnly } from "./ui";
import { useProbe } from "./useProbe";
import { K, type Notify, type T } from "./types";

const m = `${K}.tts`;

type Mode = "device" | "remote";
type Saved = {
  mode: Mode;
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
    const known = ["no_voice_engine", "unauthorized", "rejected", "timeout", "unreachable", "bad_audio", "too_large", "too_long", "address_required"];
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
    if (!validUrl()) return setProblem(t(`${m}.errors.address_required`));
    setBusy("try");
    setProblem("");
    setSoundUrl("");
    try {
      const res = await post("test", "POST", { ...toBody(form), text: t(`${m}.sample`) });
      if (res.ok) setSoundUrl(URL.createObjectURL(await res.blob()));
      else setProblem(await explain(res));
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
            { value: "device", title: t(`${m}.device`), description: t(`${m}.device_hint`) },
          ]}
        />
      </Group>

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
            {!readOnly && (
              <div className="flex flex-wrap items-center gap-3 md:col-span-2">
                <button type="button" className={outlineBtn} disabled={busy !== ""} onClick={() => void tryVoice()}>
                  {busy === "try" ? <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden /> : <Volume2 className="h-3.5 w-3.5" aria-hidden />}
                  {t(`${m}.try`)}
                </button>
                {soundUrl && <audio controls autoPlay src={soundUrl} />}
              </div>
            )}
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
