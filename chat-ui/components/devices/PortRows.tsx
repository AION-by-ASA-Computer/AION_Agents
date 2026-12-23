"use client";

/**
 * One line per port of an agent with the device it uses, as a labelled list to
 * choose from (plain text when there is nothing to choose). Used by the agent
 * card of the Devices page and by the connect dialog.
 */

import { useId } from "react";

import { inputCls } from "@/components/settings/ui";
import type { DevicePortNeed } from "@/lib/devices/api";
import { BOTH, canGiveBoth, currentPick, type Choice } from "@/lib/devices/mapping";
import { useT } from "@/lib/i18n/use-t";

export function PortRows({
  ports,
  choices,
  picked,
  disabled,
  onPick,
  actions,
  single,
}: {
  ports: DevicePortNeed[];
  choices: Choice[];
  picked: Record<string, string>;
  disabled: boolean;
  onPick: (port: string, device: string) => void;
  /** Extra controls under one port. */
  actions?: (port: DevicePortNeed) => React.ReactNode;
  /** The port that may also be given both cameras. */
  single?: string | null;
}) {
  const t = useT();
  const base = useId();
  const severalNodes = new Set(choices.map((c) => c.node_id)).size > 1;

  const label = (choice: Choice) => {
    const name = choice.facing ? t(`devicesPage.setup.camera.${choice.facing}`) : choice.name;
    const full = severalNodes ? `${name} · ${choice.node_name}` : name;
    return choice.status === "ready" ? full : `${full} (${t(`devicesPage.setup.map.${choice.status}`)})`;
  };

  return (
    <ul className="space-y-3">
      {ports.map((port) => {
        const id = `${base}-${port.name}`;
        const kind = t(`devicesPage.setup.kind.${port.kind}`);
        const options = choices.filter((c) => c.kind === port.kind);
        const value = picked[port.name] ?? currentPick(port);
        const current = options.find((c) => c.device_id === value);
        const both = port.name === single && (value === BOTH || canGiveBoth(options));
        return (
          <li key={port.name} className="space-y-1.5">
            <label htmlFor={id} className="flex flex-wrap items-baseline gap-x-2 text-sm font-medium">
              <span className="break-all">{port.name}</span>
              <span className="text-xs font-normal text-muted-foreground">{kind}</span>
            </label>
            {port.description ? <p className="break-words text-xs text-muted-foreground">{port.description}</p> : null}
            {both || options.length > 1 || (options.length === 1 && value !== options[0].device_id) ? (
              <select id={id} className={inputCls} value={current || value === BOTH ? value : ""} disabled={disabled} onChange={(e) => onPick(port.name, e.target.value)}>
                <option value="">{t("devicesPage.setup.map.none")}</option>
                {options.map((choice) => (
                  <option key={choice.device_id} value={choice.device_id}>
                    {label(choice)}
                  </option>
                ))}
                {both ? <option value={BOTH}>{t("devicesPage.setup.map.both")}</option> : null}
              </select>
            ) : (
              <p id={id} className="break-words text-sm">
                {current
                  ? label(current)
                  : port.connected
                    ? port.connected.device_name
                    : t("devicesPage.setup.map.nothing", { kind })}
              </p>
            )}
            {actions?.(port)}
          </li>
        );
      })}
    </ul>
  );
}
