"use client";

/**
 * The speech engine of one microphone or speaker, used by every agent and for
 * talking from the phone. Renders nothing against a server without the choice.
 */

import { useEffect, useId, useState } from "react";

import { TryEngine } from "@/components/devices/TryEngine";
import { inputCls, Note } from "@/components/settings/ui";
import type { ChildDevice, DevicesApi } from "@/lib/devices/api";
import { engineValues, engineWarning, OWN, speechKind, tryable, type SpeechEngines } from "@/lib/devices/speech";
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
      const name = engines.default.source === "device" ? t("devicesPage.speech.own") : engines.default.name;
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

  const trying = tryable(value, engines);
  // The server's view is of the saved choice: silent while a new pick is on its way.
  const warning = picked === undefined ? engineWarning(child, engines) : null;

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
      {warning ? <Note tone="warn">{t(`devicesPage.speech.${warning}`)}</Note> : null}
      {trying ? (
        // Keyed by engine: a result belongs to the engine it came from.
        <TryEngine key={trying} api={api} kind={kind} engine={trying} />
      ) : (
        <p className="text-xs text-muted-foreground">{t("devicesPage.speech.try_on_phone")}</p>
      )}
      {failed ? <Note tone="error">{t("devicesPage.speech.failed")}</Note> : null}
    </div>
  );
}
