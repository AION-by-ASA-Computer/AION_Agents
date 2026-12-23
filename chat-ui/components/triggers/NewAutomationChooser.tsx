"use client";

/**
 * First question of "New automation": at a time, or when something happens. A
 * choice the person cannot use stays visible, with what is missing.
 */

import { CalendarClock, Zap } from "lucide-react";

import { Dialog } from "@/components/settings/ui";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";

export function NewAutomationChooser({
  timeMissing,
  eventMissing,
  onTime,
  onEvent,
  onClose,
}: {
  /** Why a choice cannot be used, or `null` when it can. */
  timeMissing: string | null;
  eventMissing: string | null;
  onTime: () => void;
  onEvent: () => void;
  onClose: () => void;
}) {
  const t = useT();
  const choices = [
    { key: "time", Icon: CalendarClock, missing: timeMissing, choose: onTime },
    { key: "event", Icon: Zap, missing: eventMissing, choose: onEvent },
  ];
  return (
    <div className="settings-scope">
      <Dialog title={t("schedulesPage.new")} closeLabel={t("btn.close")} onClose={onClose}>
        <div className="flex flex-col gap-3">
          {choices.map(({ key, Icon, missing, choose }) => (
            <button
              key={key}
              type="button"
              disabled={!!missing}
              onClick={choose}
              className={cn(
                "focus-ring flex items-start gap-4 rounded-2xl border border-border p-4 text-left transition-colors",
                missing ? "cursor-not-allowed" : "hover:bg-secondary",
              )}
            >
              <Icon className={cn("mt-0.5 h-5 w-5 shrink-0", missing && "text-muted-foreground")} aria-hidden />
              <span className="min-w-0">
                <span className="block text-sm font-semibold">{t(`triggers.chooser.${key}`)}</span>
                <span className="mt-0.5 block text-xs text-muted-foreground">{t(`triggers.chooser.${key}_hint`)}</span>
                {missing ? <span className="mt-2 block text-xs font-medium text-warning">{missing}</span> : null}
              </span>
            </button>
          ))}
        </div>
      </Dialog>
    </div>
  );
}
