"use client";

/**
 * Modal frame shared by the chat/project dialogs (profile editor, schedules,
 * project deletion, share confirmations). Rendered in a portal on <body> so
 * the overlay always covers the viewport even when opened from a header with
 * backdrop-filter (which would otherwise become its containing block).
 *
 * Layout: gradient header (icon, title, subtitle, close), scrollable body and
 * sticky footer with the actions.
 */

import type { ReactNode } from "react";
import { createPortal } from "react-dom";
import { X } from "lucide-react";

import { cn } from "@/lib/cn";

export function ModalShell({
  icon,
  title,
  subtitle,
  closeLabel,
  onClose,
  footer,
  children,
  wide = false,
  full = false,
  danger = false,
  headerExtra,
  bodyClassName,
}: {
  icon: ReactNode;
  title: string;
  subtitle?: string;
  closeLabel: string;
  onClose: () => void;
  footer: ReactNode;
  children: ReactNode;
  /** Editor width instead of the confirm-dialog width. */
  wide?: boolean;
  /** Document-editor size (large, fixed height): the body fills it and the
   *  children manage their own scrolling (e.g. the project SOUL.md editor). */
  full?: boolean;
  /** Red icon badge (destructive confirmations). */
  danger?: boolean;
  /** Controls rendered in the header before the close button (e.g. tabs). */
  headerExtra?: ReactNode;
  /** Replaces the default body padding/scrolling classes. */
  bodyClassName?: string;
}) {
  if (typeof document === "undefined") return null;

  return createPortal(
    <div
      className="fixed inset-0 z-[100] flex items-center justify-center bg-zinc-950/65 p-4 backdrop-blur-md animate-in fade-in duration-200 sm:p-6"
      role="presentation"
      onClick={onClose}
    >
      <div
        className={cn(
          "flex max-h-[90vh] w-full flex-col overflow-hidden rounded-[28px] border border-border/70 bg-card text-card-foreground shadow-[0_28px_90px_-16px_rgba(0,0,0,0.55)] ring-1 ring-black/5 animate-in zoom-in-95 duration-200 dark:border-white/10 dark:bg-[#141417]",
          full ? "h-[90vh] max-w-5xl" : wide ? "max-w-3xl" : "max-w-lg",
        )}
        role="dialog"
        aria-modal="true"
        aria-label={title}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="relative flex shrink-0 items-start justify-between gap-4 border-b border-border/60 bg-gradient-to-br from-muted/60 via-card to-card px-5 py-5 sm:px-6 sm:py-6">
          <div className="flex min-w-0 items-start gap-3.5">
            <div
              className={cn(
                "flex h-11 w-11 shrink-0 items-center justify-center rounded-2xl border shadow-xs sm:h-12 sm:w-12",
                danger
                  ? "border-destructive/30 bg-destructive/10 text-destructive"
                  : "border-primary/25 bg-primary/10 text-primary",
              )}
            >
              {icon}
            </div>
            <div className="min-w-0 flex-1 pt-0.5">
              <h2 className="truncate text-lg font-bold tracking-tight text-foreground sm:text-xl">
                {title}
              </h2>
              {subtitle ? (
                <p className="mt-1 line-clamp-2 text-xs leading-relaxed text-muted-foreground sm:text-sm">
                  {subtitle}
                </p>
              ) : null}
            </div>
          </div>
          {headerExtra ? <div className="mr-2 hidden shrink-0 sm:block">{headerExtra}</div> : null}
          <button
            type="button"
            onClick={onClose}
            className="focus-ring shrink-0 cursor-pointer rounded-full border border-border/70 bg-background/70 p-2 text-muted-foreground shadow-xs transition hover:bg-muted hover:text-foreground"
            aria-label={closeLabel}
          >
            <X className="h-4 w-4" />
          </button>
        </div>
        <div
          className={cn(
            "min-h-0 flex-1 overflow-y-auto bg-background/35",
            bodyClassName ?? "p-5 sm:p-6",
          )}
        >
          {children}
        </div>
        <div className="flex shrink-0 items-center justify-end gap-3 border-t border-border/60 bg-muted/30 px-5 py-4 sm:px-6">
          {footer}
        </div>
      </div>
    </div>,
    document.body,
  );
}

/** Secondary (cancel) button of the dialogs. */
export const secondaryBtn =
  "focus-ring inline-flex items-center justify-center gap-1.5 rounded-xl border border-border/80 bg-background px-4 py-2 text-xs font-semibold text-foreground shadow-xs transition hover:bg-muted disabled:cursor-not-allowed disabled:opacity-50 dark:border-white/15 dark:bg-zinc-800/80 dark:hover:bg-zinc-700/80";

/** Primary action (dark pill). */
export const primaryBtn =
  "focus-ring inline-flex cursor-pointer items-center justify-center gap-2 rounded-xl bg-zinc-900 px-5 py-2 text-xs font-semibold text-white shadow-sm transition hover:bg-zinc-800 disabled:cursor-not-allowed disabled:opacity-50 dark:bg-zinc-100 dark:text-zinc-900 dark:hover:bg-white";

/** Text field style shared by the editor forms. */
export const fieldCls =
  "w-full rounded-xl border border-border/80 bg-background/90 px-3 py-2 text-sm text-foreground placeholder:text-muted-foreground outline-none transition focus:border-zinc-400 focus:ring-2 focus:ring-zinc-400/20 dark:border-white/15 dark:bg-black/40 dark:focus:border-zinc-500";
