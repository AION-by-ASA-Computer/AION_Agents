/**
 * Small inline tag of the admin tables (users, groups, access conflicts).
 *
 * One vocabulary for every row so tags read the same everywhere: the tone
 * says what kind of information it is, never decoration.
 * - `neutral`: a fact about the object (system group, API keys);
 * - `role`:    a role or identity that changes what the object can do (super-admin);
 * - `outline`: membership (group chips);
 * - `success` / `warning` / `danger`: a state that needs (or does not need) attention.
 */

import type { ReactNode } from "react";
import type { LucideIcon } from "lucide-react";
import { cn } from "@/lib/cn";

export type TagTone = "neutral" | "role" | "outline" | "success" | "warning" | "danger";

const TONE: Record<TagTone, string> = {
  neutral: "bg-secondary text-muted-foreground ring-border/70",
  role: "bg-foreground/[0.08] text-foreground ring-foreground/15",
  outline: "bg-transparent text-foreground/85 ring-border",
  success: "bg-success/12 text-success ring-success/25",
  warning: "bg-warning/12 text-warning ring-warning/30",
  danger: "bg-destructive/10 text-destructive ring-destructive/25",
};

/**
 * @param icon  optional leading icon (same size for every tag)
 * @param title tooltip with the detail the short label leaves out
 */
export function Tag({ tone = "neutral", icon: Icon, title, className, children }: { tone?: TagTone; icon?: LucideIcon; title?: string; className?: string; children: ReactNode }) {
  return (
    <span title={title} className={cn("inline-flex h-[22px] max-w-full shrink-0 items-center gap-1 rounded-full px-2 text-[11px] font-medium leading-none ring-1 ring-inset", TONE[tone], className)}>
      {Icon && <Icon className="h-3 w-3 shrink-0" aria-hidden />}
      <span className="truncate">{children}</span>
    </span>
  );
}
