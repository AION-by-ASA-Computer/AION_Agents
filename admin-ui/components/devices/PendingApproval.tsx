"use client";

/** Approval of a paired node, on the Devices page and in the agent's Devices tab. */

import { useState } from "react";
import { Check } from "lucide-react";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";
import { inputCls, solidBtn } from "@/components/ui/classes";
import { k, type Call, type DeviceNode } from "@/components/devices/shared";

/**
 * Approval of a pending node: the admin types the number read on the device.
 * The API never returns it, so approving proves someone looked at the device.
 */
export function PendingApproval({ node, busy, t, call }: { node: DeviceNode; busy: boolean; t: ReturnType<typeof useT>; call: Call }) {
  const [number, setNumber] = useState("");
  return (
    <form
      className="mt-3 flex flex-wrap items-end gap-3 rounded-xl border border-border bg-background px-3.5 py-3"
      onSubmit={async (e) => {
        e.preventDefault();
        const out = await call(`/admin/devices/${node.id}/approve`, "POST", { confirmation_code: number }, "approved");
        if (!out) setNumber("");
      }}
    >
      <p className="min-w-0 basis-full text-sm text-muted-foreground">{t(`${k}.approve_hint`)}</p>
      <label className="block text-sm font-medium">
        {t(`${k}.code_label`)}
        <input
          className={cn(inputCls, "mt-1.5 block w-40 font-mono text-lg tracking-[0.2em]")}
          value={number}
          inputMode="numeric"
          autoComplete="off"
          maxLength={6}
          onChange={(e) => setNumber(e.target.value.replace(/\D/g, ""))}
        />
      </label>
      <button type="submit" className={solidBtn} disabled={busy || number.length !== 6}>
        <Check className="h-4 w-4" aria-hidden />
        {t(`${k}.approve`)}
      </button>
    </form>
  );
}
