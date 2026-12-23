"use client";

/**
 * The six digits the person types in AION to confirm this phone. The approval
 * screen never shows them, so reading them here proves the phone is in hand.
 */

import { useT } from "@/lib/i18n/use-t";

export function ConfirmationCode({ code }: { code: string }) {
  const t = useT();
  return (
    <div className="rounded-2xl border border-primary/50 bg-primary/10 p-4 text-center">
      <p className="text-sm font-semibold">{t("device.confirm.title")}</p>
      <p className="my-2 font-mono text-4xl font-bold tracking-[0.2em]" aria-label={code.split("").join(" ")}>
        {code}
      </p>
      <p className="text-sm text-muted-foreground">{t("device.confirm.text")}</p>
      <p role="status" className="mt-2 text-sm font-medium">
        {t("device.confirm.waiting")}
      </p>
    </div>
  );
}
