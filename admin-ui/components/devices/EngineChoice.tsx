"use client";

/**
 * Which engine one microphone or speaker uses: the AION default (named), one of
 * the catalogue, or the device's own. The parent stores the value and renders
 * the "add an engine" dialog (it may not sit inside another form).
 */

import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";
import { inputCls, outlineBtn } from "@/components/ui/classes";
import { k } from "@/components/devices/shared";
import { EngineTry } from "@/components/devices/EngineTry";
import type { Engine, EngineKind } from "@/components/devices/engines";

const m = `${k}.engine`;

export function EngineChoice({
  kind,
  value,
  engines,
  defaultName,
  own,
  disabled,
  onChange,
  onAdd,
}: {
  kind: EngineKind;
  /** null = default, "device", or an engine id. */
  value: string | null;
  engines: Engine[];
  defaultName: string;
  /** Whether the device can do it by itself. */
  own: boolean;
  disabled?: boolean;
  onChange: (value: string | null) => void;
  onAdd: () => void;
}) {
  const t = useT();
  const chosen = engines.find((e) => e.id === value && e.enabled);
  // Switched off or gone: the default is in use, and the list says so.
  const unavailable = value !== null && value !== "device" && !chosen;

  return (
    <div className="space-y-2">
      <label className="block text-sm font-medium">
        {t(`${m}.choice_${kind}`)}
        <select className={cn(inputCls, "mt-1.5")} value={value ?? ""} disabled={disabled} onChange={(e) => onChange(e.target.value || null)}>
          <option value="">{defaultName ? t(`${m}.default_named`, { name: defaultName }) : t(`${m}.default`)}</option>
          {engines
            .filter((e) => e.enabled)
            .map((e) => (
              <option key={e.id} value={e.id}>
                {e.name}
              </option>
            ))}
          {(own || value === "device") && <option value="device">{t(`${m}.device`)}</option>}
          {unavailable && <option value={value}>{t(`${m}.unavailable`)}</option>}
        </select>
      </label>
      {value === "device" && <p className="text-xs text-muted-foreground">{t(`${m}.device_hint_${kind}`)}</p>}
      <div className="flex flex-wrap items-start gap-3">
        {chosen && <EngineTry key={chosen.id} id={chosen.id} kind={kind} />}
        <button type="button" className={outlineBtn} disabled={disabled} onClick={onAdd}>
          {t(`${m}.add`)}
        </button>
      </div>
    </div>
  );
}
