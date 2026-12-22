"use client";

/**
 * The speech engine of one microphone or speaker, used by every agent and for
 * talking from the phone. Renders nothing against a server without the choice.
 */

import { useEffect, useId, useState } from "react";

import { inputCls, Note } from "@/components/settings/ui";
import type { ChildDevice, DevicesApi } from "@/lib/devices/api";
import { engineGone, engineValues, OWN, speechKind, type SpeechEngines } from "@/lib/devices/speech";
import { useT } from "@/lib/i18n/use-t";

export function EngineChoice({
  api,
  node,
  child,
  disabled,
}: {
  api: DevicesApi;
  node: string;
  child: ChildDevice;
  disabled: boolean;
}) {
  const t = useT();
  const id = useId();
  const kind = speechKind(child);
  const [engines, setEngines] = useState<SpeechEngines | null>(null);
  /** The pick shown while the device list has not caught up; `undefined` = as saved. */
  const [picked, setPicked] = useState<string>();
  const [saving, setSaving] = useState(false);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let gone = false;
    if (kind) api.speechEngines(kind).then((list) => !gone && setEngines(list), () => {});
    return () => {
      gone = true;
    };
  }, [api, kind]);

  if (!kind || !engines) return null;
  const values = engineValues(child, engines);
  const saved = child.speech_engine ?? "";
  const value = picked ?? (values.includes(saved) ? saved : "");

  const label = (engine: string) => {
    if (engine === "") {
      const name = engines.default.name || t("devicesPage.speech.own");
      return t("devicesPage.speech.default", { name });
    }
    return engine === OWN ? t("devicesPage.speech.own") : (engines.items.find((e) => e.id === engine)?.name ?? engine);
  };

  const save = async (engine: string) => {
    setPicked(engine);
    setSaving(true);
    setFailed(false);
    try {
      await api.setSpeechEngine(node, child.id, engine || null);
    } catch {
      setPicked(undefined);
      setFailed(true);
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="space-y-1.5">
      <label htmlFor={id} className="block text-sm font-medium">
        {t(`devicesPage.speech.${kind}`)} <span className="font-normal text-muted-foreground">· {child.name}</span>
      </label>
      {values.length > 1 ? (
        <select id={id} className={inputCls} value={value} disabled={disabled || saving} onChange={(e) => void save(e.target.value)}>
          {values.map((engine) => (
            <option key={engine} value={engine}>
              {label(engine)}
            </option>
          ))}
        </select>
      ) : (
        <p id={id} className="text-sm">
          {label("")}
        </p>
      )}
      {kind === "stt" && value === OWN ? <p className="text-xs text-muted-foreground">{t("devicesPage.speech.own_stt")}</p> : null}
      {picked === undefined && engineGone(child.speech_engine, engines) ? <Note tone="warn">{t("devicesPage.speech.gone")}</Note> : null}
      {failed ? <Note tone="error">{t("devicesPage.speech.failed")}</Note> : null}
    </div>
  );
}
