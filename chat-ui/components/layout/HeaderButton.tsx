"use client";

/**
 * Shared pill button of the chat header (sidebar toggle, share, export,
 * right-dock toggle). Keeps every action the same 32px height and surface;
 * the padding + icon give an exact 32×32 icon-only square, while labelled
 * buttons grow with the label. Callers only hide the label at their breakpoint.
 */

import type { ButtonHTMLAttributes, ReactNode } from "react";

import { cn } from "@/lib/cn";

export function HeaderButton({
  icon,
  children,
  labelClassName,
  active = false,
  className,
  ...props
}: Omit<ButtonHTMLAttributes<HTMLButtonElement>, "children"> & {
  icon: ReactNode;
  /** Optional label; when omitted the button is a square icon-only control. */
  children?: ReactNode;
  labelClassName?: string;
  active?: boolean;
}) {
  const iconOnly = children === undefined || children === null || children === false;
  return (
    <button
      type="button"
      {...props}
      className={cn(
        "focus-ring inline-flex h-[32px] shrink-0 items-center justify-center gap-1.5 rounded-full border border-black/[0.08] bg-card/60 px-[7.5px] text-xs font-medium text-muted-foreground shadow-2xs backdrop-blur-xl transition-all duration-200 hover:bg-muted/60 hover:text-foreground disabled:cursor-not-allowed disabled:opacity-50 dark:border-white/[0.08] dark:bg-card/40",
        active && "bg-muted text-foreground",
        className,
      )}
    >
      <span className="flex size-[15px] shrink-0 items-center justify-center">{icon}</span>
      {!iconOnly ? (
        <span className={cn("min-w-0 truncate", labelClassName)}>{children}</span>
      ) : null}
    </button>
  );
}
