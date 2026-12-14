"use client";

/**
 * Placeholder shown instead of a page whose chat-ui function the user's
 * groups do not allow (`chat_features` from `/auth/me`, e.g. `/schedules`
 * reached by URL while the sidebar entry is hidden). Tells the user to ask an
 * administrator; the backend refuses the calls anyway (`feature_not_allowed`).
 */

import { Lock } from "lucide-react";

import { useT } from "@/lib/i18n/use-t";

export function FeatureNotEnabled() {
  const t = useT();
  return (
    <div className="min-h-0 flex-1 overflow-y-auto">
      <div className="mx-auto max-w-5xl px-4 py-8 sm:px-6 lg:px-8">
        <div className="rounded-3xl border border-dashed border-border/80 bg-card/40 px-6 py-14 text-center shadow-sm">
          <div className="mx-auto mb-4 flex h-14 w-14 items-center justify-center rounded-2xl border border-border/80 bg-muted/60 dark:border-white/10 dark:bg-zinc-800">
            <Lock className="h-7 w-7" aria-hidden />
          </div>
          <h2 className="text-lg font-semibold tracking-tight text-foreground">
            {t("features.not_enabled_title")}
          </h2>
          <p className="mx-auto mt-2 max-w-lg text-sm leading-relaxed text-muted-foreground">
            {t("features.not_enabled_hint")}
          </p>
        </div>
      </div>
    </div>
  );
}
