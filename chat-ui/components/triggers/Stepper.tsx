"use client";

/**
 * Progress of the automation form: one marker per step joined by a line that
 * fills up. Steps already reached are links back; on a phone only the current
 * step is named, the others stay as icons.
 */

import { Check, type LucideIcon } from "lucide-react";

import { cn } from "@/lib/cn";

export type StepInfo<S extends string> = { id: S; label: string; Icon: LucideIcon };

export function Stepper<S extends string>({
  steps,
  current,
  reached,
  label,
  onGo,
}: {
  steps: StepInfo<S>[];
  current: S;
  /** Index of the furthest step that can be opened. */
  reached: number;
  label: string;
  onGo: (step: S) => void;
}) {
  const index = steps.findIndex((s) => s.id === current);
  return (
    <nav aria-label={label}>
      <ol className="flex">
        {steps.map(({ id, label: name, Icon }, i) => {
          const now = i === index;
          const done = i < index;
          return (
            <li key={id} className="relative flex min-w-0 flex-1 flex-col items-center gap-2">
              {i > 0 && (
                <span aria-hidden className="absolute right-1/2 top-[1.125rem] h-0.5 w-full -translate-y-1/2 overflow-hidden rounded-full bg-border">
                  <span
                    className={cn(
                      "block h-full origin-left bg-foreground transition-transform duration-500 ease-out motion-reduce:transition-none",
                      i <= index ? "scale-x-100" : "scale-x-0",
                    )}
                  />
                </span>
              )}
              <button
                type="button"
                disabled={i > reached}
                aria-current={now ? "step" : undefined}
                aria-label={name}
                onClick={() => onGo(id)}
                className={cn(
                  "focus-ring relative z-10 flex h-9 w-9 items-center justify-center rounded-full border transition-all duration-300 motion-reduce:transition-none",
                  now && "scale-110 border-foreground bg-foreground text-background shadow-[0_0_0_5px_color-mix(in_oklab,currentColor_14%,transparent)]",
                  done && "border-foreground bg-foreground text-background hover:opacity-85",
                  !now && !done && "border-border bg-card text-muted-foreground enabled:hover:border-foreground/50 enabled:hover:text-foreground",
                )}
              >
                {done ? <Check className="h-4 w-4" aria-hidden /> : <Icon className="h-4 w-4" aria-hidden />}
              </button>
              <span aria-hidden className={cn("px-1 text-center text-xs leading-tight transition-colors", now ? "font-semibold" : "text-muted-foreground max-sm:invisible")}>
                {name}
              </span>
            </li>
          );
        })}
      </ol>
    </nav>
  );
}
