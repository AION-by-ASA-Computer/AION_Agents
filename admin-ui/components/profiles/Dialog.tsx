"use client";

import { useEffect, useRef, type ReactNode } from "react";
import { X } from "lucide-react";
import { cn } from "@/lib/cn";

/**
 * Modal on the native <dialog>: focus trap, Escape and inert background come from the browser.
 * Opens with the shared `aion-dialog` entrance (globals.css; off under reduced motion).
 *
 * @param fill        fixed-height layout for long editors (group rules, user access): the
 *                    dialog never scrolls as a whole; the body is a flex column whose
 *                    children decide which part scrolls (`min-h-0 flex-1 overflow-y-auto`),
 *                    so title, filters and action buttons stay in place. The header gets a
 *                    divider so the fixed chrome reads apart from the scrolling content.
 * @param icon        optional leading icon of the header (rendered in a tile)
 * @param description optional line under the title (context or the rule that governs the editor)
 */
export function Dialog({
  title,
  closeLabel,
  onClose,
  children,
  className,
  fill = false,
  icon,
  description,
}: {
  title: string;
  closeLabel: string;
  onClose: () => void;
  children: ReactNode;
  className?: string;
  fill?: boolean;
  icon?: ReactNode;
  description?: ReactNode;
}) {
  const ref = useRef<HTMLDialogElement>(null);

  useEffect(() => {
    const el = ref.current;
    if (el && !el.open) el.showModal();
  }, []);

  return (
    <dialog
      ref={ref}
      onClose={onClose}
      onClick={(e) => {
        if (e.target === ref.current) onClose();
      }}
      className={cn(
        "aion-dialog m-auto w-[calc(100%-2rem)] max-w-lg rounded-3xl border border-border bg-card p-0 text-foreground shadow-[0_24px_60px_-20px_rgba(0,0,0,0.45)] backdrop:bg-black/55 backdrop:backdrop-blur-[2px]",
        // Fixed height within the viewport, no outer scrollbar (see `fill`).
        fill && "h-[min(52rem,calc(100dvh-2rem))] max-h-[calc(100dvh-2rem)] overflow-hidden",
        className,
      )}
    >
      <div className={cn(fill && "flex h-full flex-col")}>
        <div className={cn("flex shrink-0 items-start gap-4 px-6 pb-2 pt-6", fill && "border-b border-border/60 pb-4")}>
          {icon && (
            <span aria-hidden className="grid h-10 w-10 shrink-0 place-items-center rounded-2xl bg-secondary text-foreground ring-1 ring-inset ring-border/70 [&>svg]:h-[18px] [&>svg]:w-[18px]">
              {icon}
            </span>
          )}
          <div className="flex min-w-0 flex-1 flex-col gap-1">
            <h2 className="text-balance text-lg font-semibold tracking-[-0.015em]">{title}</h2>
            {description && <p className="text-sm leading-snug text-muted-foreground">{description}</p>}
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label={closeLabel}
            className="focus-ring -mr-2 -mt-1 inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-xl text-muted-foreground transition-colors hover:bg-secondary hover:text-foreground"
          >
            <X className="h-4 w-4" aria-hidden />
          </button>
        </div>
        <div className={cn("px-6 pb-6", fill && "flex min-h-0 flex-1 flex-col pt-4")}>{children}</div>
      </div>
    </dialog>
  );
}
