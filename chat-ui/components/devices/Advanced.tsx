"use client";

/** A closed-by-default "Advanced" disclosure for the per-part controls. */

import type { ReactNode } from "react";
import { ChevronRight } from "lucide-react";

import { useT } from "@/lib/i18n/use-t";

export function Advanced({ hint, className, children }: { hint?: string; className?: string; children: ReactNode }) {
  const t = useT();
  return (
    <details className={`group ${className ?? ""}`}>
      <summary className="focus-ring flex cursor-pointer list-none items-center gap-2 rounded-lg px-5 py-3 text-sm font-medium [&::-webkit-details-marker]:hidden">
        <ChevronRight className="h-4 w-4 shrink-0 transition-transform group-open:rotate-90" aria-hidden />
        {t("devicesPage.setup.advanced")}
        {hint ? <span className="truncate font-normal text-muted-foreground">{hint}</span> : null}
      </summary>
      {children}
    </details>
  );
}
