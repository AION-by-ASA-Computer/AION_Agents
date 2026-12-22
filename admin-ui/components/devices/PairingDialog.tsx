"use client";

/** The one-time pairing link (Devices page and agent Devices tab). */

import { useState } from "react";
import { Check, Copy } from "lucide-react";
import { useT } from "@/lib/i18n/use-t";
import { Dialog } from "@/components/profiles/Dialog";
import { outlineBtn, solidBtn } from "@/components/ui/classes";
import { formatDate } from "@/components/service-accounts/shared";
import { k, type PairingCode } from "@/components/devices/shared";

/** The one-time pairing link, kept only while the dialog is open. */
export function PairingDialog({ code, t, onClose }: { code: PairingCode; t: ReturnType<typeof useT>; onClose: () => void }) {
  const [copied, setCopied] = useState(false);
  return (
    <Dialog title={t(`${k}.code.title`)} closeLabel={t(`${k}.close`)} onClose={onClose}>
      <p className="text-sm text-muted-foreground">{t(`${k}.code.body`)}</p>
      <code className="mt-4 block break-all rounded-xl border border-border bg-background px-3.5 py-3 font-mono text-[13px]" data-testid="device-pair-url">
        {code.pair_url}
      </code>
      <p className="mt-2 text-xs text-muted-foreground">{t(`${k}.code.expires`, { when: formatDate(code.expires_at) })}</p>
      <div className="mt-5 flex justify-end gap-2">
        <button type="button" className={outlineBtn} onClick={() => void navigator.clipboard?.writeText(code.pair_url).then(() => setCopied(true))}>
          {copied ? <Check className="h-4 w-4" aria-hidden /> : <Copy className="h-4 w-4" aria-hidden />}
          {t(`${k}.code.${copied ? "copied" : "copy"}`)}
        </button>
        <button type="button" className={solidBtn} onClick={onClose}>
          {t(`${k}.code.done`)}
        </button>
      </div>
    </Dialog>
  );
}
