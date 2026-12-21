"use client";

/**
 * List of the phone's devices with a switch each: what the person allows agents
 * to use. Shared by the pairing page and the running /device page. Switching a
 * camera or the microphone on triggers the browser's permission prompt.
 */

import { useState } from "react";

import { Switch } from "@/components/ui/Switch";
import { AuthAlert } from "@/components/auth/AuthShell";
import type { PhoneNode, NodeState } from "@/lib/device-node/runtime";
import { CHILD_IDS, type ChildId } from "@/lib/device-node/protocol";
import { useT } from "@/lib/i18n/use-t";

export function DeviceToggles({ node, state }: { node: PhoneNode; state: NodeState }) {
  const t = useT();
  const [refused, setRefused] = useState<ChildId | null>(null);

  async function toggle(id: ChildId, enabled: boolean) {
    setRefused(null);
    try {
      await node.setEnabled(id, enabled);
    } catch {
      setRefused(id);
    }
  }

  return (
    <div className="flex flex-col gap-1">
      <ul className="flex flex-col divide-y divide-border/60">
        {CHILD_IDS.map((id) => {
          const child = state.children.find((c) => c.id === id);
          const status = !state.supported[id]
            ? "unsupported"
            : !child
              ? "off"
              : child.denied
                ? "denied"
                : child.state;
          return (
            <li key={id} className="py-2.5">
              <Switch
                id={`device-${id}`}
                className="items-center"
                checked={!!child}
                disabled={!state.supported[id]}
                onChange={(on) => void toggle(id, on)}
                label={<span className="break-words">{t(`device.child.${id}`)}</span>}
                description={t(`device.state.${status}`)}
              />
            </li>
          );
        })}
      </ul>
      {refused && <AuthAlert>{t("device.permission_error", { device: t(`device.child.${refused}`) })}</AuthAlert>}
    </div>
  );
}
