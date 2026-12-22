"use client";

/** Grant capabilities and events of one device (Devices page and agent Devices tab). */

import { useState } from "react";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";
import { Dialog } from "@/components/profiles/Dialog";
import { ghostBtn, inputCls, solidBtn } from "@/components/ui/classes";
import { EngineChoice } from "@/components/devices/EngineChoice";
import { EngineForm } from "@/components/devices/EngineForm";
import { useEngines } from "@/components/devices/engines";
import { CONSENT_POLICIES, k, type Child, type ConsentPolicy } from "@/components/devices/shared";

/** Grant capabilities and events of one device. */
export function ChildDialog({
  child,
  busy,
  t,
  onClose,
  onSubmit,
}: {
  child: Child;
  busy: boolean;
  t: ReturnType<typeof useT>;
  onClose: () => void;
  /** `engine` is undefined when the choice was not touched. */
  onSubmit: (body: Record<string, unknown>, engine?: string | null) => void;
}) {
  // Reserved by the protocol: it can never be granted.
  const capabilities = child.declared_capabilities.filter((c) => c !== "actuator.set");
  const [granted, setGranted] = useState<string[]>(child.granted_capabilities);
  const [events, setEvents] = useState<string[]>(child.granted_events);
  const [name, setName] = useState(child.name);
  const [location, setLocation] = useState(child.location ?? "");
  const [policy, setPolicy] = useState<ConsentPolicy>(child.consent_policy);

  const [engine, setEngine] = useState(child.speech_engine);
  const [adding, setAdding] = useState(false);
  // Only microphones and speakers have an engine; the kind of the latter is "tts".
  const engineKind = child.class === "speaker" ? "tts" : "stt";
  const { engines, defaultName, reload } = useEngines(engineKind);
  const boxes = (title: string, all: string[], value: string[], onChange: (next: string[]) => void) =>
    all.length > 0 && (
      <fieldset>
        <legend className="text-sm font-medium">{title}</legend>
        <div className="mt-1.5 flex flex-wrap gap-x-4 gap-y-1.5">
          {all.map((item) => (
            <label key={item} className="flex items-center gap-2 font-mono text-[13px]">
              <input type="checkbox" checked={value.includes(item)} onChange={(e) => onChange(e.target.checked ? [...value, item] : value.filter((x) => x !== item))} />
              {item}
            </label>
          ))}
        </div>
      </fieldset>
    );

  return (
    <>
    <Dialog title={t(`${k}.child.title`, { name: child.name })} closeLabel={t(`${k}.close`)} onClose={onClose}>
      <form
        className="space-y-4"
        onSubmit={(e) => {
          e.preventDefault();
          onSubmit({ capabilities: granted, events, name, location, consent_policy: policy }, engine === child.speech_engine ? undefined : engine);
        }}
      >
        <div className="grid gap-4 sm:grid-cols-2">
          <label className="block text-sm font-medium">
            {t(`${k}.child.name`)}
            <input className={cn(inputCls, "mt-1.5")} value={name} onChange={(e) => setName(e.target.value)} maxLength={120} />
          </label>
          <label className="block text-sm font-medium">
            {t(`${k}.child.location`)}
            <input className={cn(inputCls, "mt-1.5")} value={location} onChange={(e) => setLocation(e.target.value)} maxLength={120} />
          </label>
        </div>
        {boxes(t(`${k}.child.capabilities`), capabilities, granted, setGranted)}
        {capabilities.includes("camera.burst") && !granted.includes("camera.burst") && (
          <p className="text-xs text-muted-foreground">{t(`${k}.child.can_watch`)}</p>
        )}
        {boxes(t(`${k}.child.events`), child.declared_events, events, setEvents)}
        <label className="block text-sm font-medium">
          {t(`${k}.consent.label`)}
          <select className={cn(inputCls, "mt-1.5")} value={policy} onChange={(e) => setPolicy(e.target.value as ConsentPolicy)}>
            {CONSENT_POLICIES.map((p) => (
              <option key={p} value={p}>
                {t(`${k}.consent.${p}`)}
              </option>
            ))}
          </select>
        </label>
        {(child.class === "microphone" || child.class === "speaker") && (
          <EngineChoice
            kind={engineKind}
            value={engine}
            engines={engines}
            defaultName={defaultName}
            own={child.declared_capabilities.includes(engineKind === "stt" ? "mic.transcribe" : "speaker.say")}
            onChange={setEngine}
            onAdd={() => setAdding(true)}
          />
        )}
        <div className="flex justify-end gap-2 pt-1">
          <button type="button" className={ghostBtn} onClick={onClose}>
            {t(`${k}.cancel`)}
          </button>
          <button type="submit" className={solidBtn} disabled={busy}>
            {t(`${k}.child.save`)}
          </button>
        </div>
      </form>
    </Dialog>
    {adding && (
      <EngineForm
        kind={engineKind}
        onClose={() => setAdding(false)}
        onSaved={(saved) => {
          setAdding(false);
          reload();
          setEngine(saved.id);
        }}
      />
    )}
    </>
  );
}
