"use client";

/**
 * Start of "New automation": say it in your own words, or fill the form for a
 * time or for something that happens. A choice the person cannot use stays
 * visible, with what is missing.
 */

import { CalendarClock, ChevronRight, Sparkles, Zap } from "lucide-react";

import { AiPrompt, type MadeDraft } from "@/components/triggers/AiPrompt";
import { Dialog } from "@/components/settings/ui";
import type { TriggersApi } from "@/lib/triggers/api";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";

export function NewAutomationChooser({
  api,
  aiMissing,
  timeMissing,
  eventMissing,
  onDraft,
  onTime,
  onEvent,
  onClose,
}: {
  api: TriggersApi;
  /** Why a choice cannot be used, or `null` when it can. */
  aiMissing: string | null;
  timeMissing: string | null;
  eventMissing: string | null;
  /** The AI wrote a draft: open its form for review. */
  onDraft: (made: MadeDraft) => void;
  onTime: () => void;
  onEvent: () => void;
  onClose: () => void;
}) {
  const t = useT();
  const choices = [
    { key: "event", Icon: Zap, missing: eventMissing, choose: onEvent },
    { key: "time", Icon: CalendarClock, missing: timeMissing, choose: onTime },
  ];
  // An example of each kind that this person can really use.
  const examples = [...(eventMissing ? [] : ["hand", "parcel"]), ...(timeMissing ? [] : ["morning"])].map((key) => t(`triggers.ai.example_${key}`));
  return (
    <div className="settings-scope">
      <Dialog title={t("schedulesPage.new")} closeLabel={t("btn.close")} onClose={onClose} className="max-w-2xl">
        <section className="rounded-2xl border border-border bg-secondary/50 p-4 sm:p-5">
          <h3 className="flex items-center gap-2 text-base font-semibold">
            <Sparkles className="h-4 w-4" aria-hidden />
            {t("triggers.ai.title")}
          </h3>
          <p className="mb-3 mt-1 text-sm text-muted-foreground">{aiMissing ?? t("triggers.ai.hint")}</p>
          <AiPrompt api={api} examples={examples} placeholder={t("triggers.ai.placeholder")} disabled={!!aiMissing} onDraft={onDraft} />
        </section>
        <h3 className="mb-2 mt-5 text-sm font-medium">{t("triggers.chooser.by_hand")}</h3>
        <div className="grid gap-3 sm:grid-cols-2">
          {choices.map(({ key, Icon, missing, choose }) => (
            <button
              key={key}
              type="button"
              disabled={!!missing}
              onClick={choose}
              className={cn(
                "focus-ring group flex items-start gap-3 rounded-2xl border border-border p-4 text-left transition-colors",
                missing ? "cursor-not-allowed border-dashed" : "hover:border-foreground/40 hover:bg-secondary/60",
              )}
            >
              <Icon className={cn("mt-0.5 h-5 w-5 shrink-0", missing && "text-muted-foreground")} aria-hidden />
              <span className="min-w-0 flex-1">
                <span className="block text-sm font-semibold">{t(`triggers.chooser.${key}`)}</span>
                <span className="mt-0.5 block text-xs text-muted-foreground">{t(`triggers.chooser.${key}_hint`)}</span>
                {missing ? <span className="mt-2 block text-xs font-medium text-warning">{missing}</span> : null}
              </span>
              {!missing && <ChevronRight className="mt-0.5 h-4 w-4 shrink-0 text-muted-foreground transition-transform group-hover:translate-x-0.5" aria-hidden />}
            </button>
          ))}
        </div>
      </Dialog>
    </div>
  );
}
