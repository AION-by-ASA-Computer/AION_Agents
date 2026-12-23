"use client";

/**
 * Small pieces shared by the "Devices" page components: translated names of
 * capabilities and events, and the checklist used when approving a device part.
 */

import { capabilityKey, eventKey, toggle } from "@/lib/devices/model";
import type { EffectiveConsent } from "@/lib/devices/api";
import { useT } from "@/lib/i18n/use-t";

/** Translated name of a capability or event; vendor names are shown as sent. */
export function useDeviceNames() {
  const t = useT();
  return {
    capability: (name: string) => {
      const key = capabilityKey(name);
      return key ? t(key) : name;
    },
    event: (name: string) => {
      const key = eventKey(name);
      return key ? t(key) : name;
    },
  };
}

export function CheckList({
  legend,
  options,
  selected,
  onChange,
  labelFor,
}: {
  legend: string;
  options: string[];
  selected: string[];
  onChange: (next: string[]) => void;
  labelFor: (value: string) => string;
}) {
  if (options.length === 0) return null;
  return (
    <fieldset className="min-w-0">
      <legend className="text-sm font-medium">{legend}</legend>
      <ul className="mt-2 space-y-1">
        {options.map((value) => (
          <li key={value}>
            <label className="flex cursor-pointer items-start gap-2.5 rounded-lg px-1 py-1.5 text-sm hover:bg-secondary/50">
              <input
                type="checkbox"
                className="focus-ring mt-0.5 h-4 w-4 shrink-0 accent-foreground"
                checked={selected.includes(value)}
                onChange={(e) => onChange(toggle(selected, value, e.target.checked))}
              />
              <span className="min-w-0 break-words">{labelFor(value)}</span>
            </label>
          </li>
        ))}
      </ul>
    </fieldset>
  );
}

/** "Without asking: the phone is in station mode": the rule that applies and where it comes from. */
export function useConsentLine() {
  const t = useT();
  return ({ policy, source }: EffectiveConsent) => `${t(`devicesPage.effective.${policy}`)}: ${t(`devicesPage.effective.why_${source}`)}`;
}
