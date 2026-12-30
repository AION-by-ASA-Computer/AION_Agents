"use client";

/**
 * Shared visual pieces of the "Progetti" section (project list, project
 * page, project badge in the chat header).
 *
 * A project is recognised by its initials and its colour: large on its poster
 * and page header (`ProjectSheets`, `components/poster/*`), small in the lists
 * (`ProjectMark`). The panels around keep the neutral surfaces of the app.
 */

import { FolderKanban } from "lucide-react";

import { colorOf, colorStyle } from "@/components/poster/look";
import "@/components/poster/styles";
import { cn } from "@/lib/cn";
import { getLocale } from "@/lib/i18n/i18n-store";

/** Primary action (dark pill), same as the "Nuovo profilo" / "Nuova automazione" buttons. */
export const primaryBtn =
  "focus-ring inline-flex cursor-pointer items-center justify-center gap-1.5 rounded-xl bg-zinc-900 px-4 py-2 text-xs font-semibold text-white shadow-sm transition hover:bg-zinc-800 disabled:cursor-not-allowed disabled:opacity-50 dark:bg-zinc-100 dark:text-zinc-900 dark:hover:bg-white sm:text-sm";

/** Secondary action (outlined), for actions next to a primary one. */
export const secondaryBtn =
  "focus-ring inline-flex cursor-pointer items-center justify-center gap-1.5 rounded-xl border border-border/80 bg-background px-3 py-1.5 text-xs font-semibold text-foreground transition hover:bg-muted disabled:cursor-not-allowed disabled:opacity-50 dark:border-white/15 dark:bg-zinc-800/80 dark:hover:bg-zinc-700/80";

/** Square icon-only button (toolbar, row actions). Callers add `title` + `aria-label`. */
export const iconBtn =
  "focus-ring inline-flex h-9 w-9 shrink-0 cursor-pointer items-center justify-center rounded-xl text-muted-foreground transition hover:bg-muted hover:text-foreground dark:hover:bg-zinc-800";

/** Destructive action (outlined red), used in the settings danger zone. */
export const dangerBtn =
  "focus-ring inline-flex cursor-pointer items-center justify-center gap-1.5 rounded-xl border border-destructive/40 px-3 py-1.5 text-xs font-semibold text-destructive transition hover:bg-destructive hover:text-white disabled:cursor-not-allowed disabled:opacity-50";

/** Text input / textarea of the project dialogs (same as the profile editor fields). */
export const fieldCls =
  "w-full rounded-xl border border-border/80 bg-background/90 px-3 py-2 text-sm text-foreground outline-none transition placeholder:text-muted-foreground/70 focus:border-zinc-400 focus:ring-2 focus:ring-zinc-400/20 dark:border-white/15 dark:bg-black/40 dark:focus:border-zinc-500";

/** Outer frame of a project page section (chat list, instructions, members). */
export const sectionCls = "rounded-3xl border border-border/80 bg-card/60 shadow-xs dark:border-white/10";

/**
 * Address a project called `name` would get, close enough to choose its colour before it exists (the backend builds
 * the real one in `src/projects/service.py`).
 */
export function slugPreview(name: string): string {
  const slug = name
    .toLowerCase()
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-|-$/g, "");
  return slug || "project";
}

/** Up to two initials of a name ("Piano marketing Q3" → "PM"), skipping short link words ("Gara d'appalto" → "GA"). */
export function initials(name: string): string {
  const all = name.trim().split(/[\s_\-.@'’]+/).filter(Boolean);
  // Lower-case words of one or two letters ("di", "of") say nothing, unless too little is left without them.
  const main = all.filter((w) => !/^\p{Ll}{1,2}$/u.test(w));
  const words = main.length >= 2 ? main : all;
  if (words.length === 0) return "?";
  if (words.length === 1) return words[0].slice(0, 2).toUpperCase();
  return (words[0][0] + words[1][0]).toUpperCase();
}

/**
 * Small poster mark of a project: the same paper sheets and colour as its
 * poster (`ProjectSheets`), sized for the sidebar and memory dock. The folder
 * icon is shown while the name is not known yet.
 */
export function ProjectMark({
  name,
  color,
  slug,
  size = "md",
}: {
  name?: string | null;
  color?: string | null;
  slug?: string | null;
  size?: "xs" | "sm" | "md" | "lg";
}) {
  const style = colorStyle(colorOf(color, slug || name || "project"));
  const label = name?.trim();
  return (
    <div aria-hidden style={style} className={cn("po-mark", `po-mark-${size}`)}>
      {label ? (
        <span className="po-sheets">
          <i />
          <i />
          <i>{initials(label)}</i>
        </span>
      ) : (
        <FolderKanban className="m-auto h-4 w-4" />
      )}
    </div>
  );
}

/** Round avatar of a person (members list, invite picker). */
export function PersonAvatar({ name, highlight = false }: { name: string; highlight?: boolean }) {
  return (
    <span
      aria-hidden
      className={cn(
        "flex h-8 w-8 shrink-0 items-center justify-center rounded-full text-[11px] font-bold",
        highlight
          ? "bg-primary/15 text-primary"
          : "bg-muted text-muted-foreground dark:bg-zinc-800 dark:text-zinc-300",
      )}
    >
      {initials(name)}
    </span>
  );
}

/** "3 giorni fa" / "2 hours ago" in the UI language; empty for a missing date. */
export function formatRelative(iso?: string | null, now: number = Date.now()): string {
  if (!iso) return "";
  const then = new Date(iso).getTime();
  if (Number.isNaN(then)) return "";
  const diffSec = Math.round((then - now) / 1000);
  const abs = Math.abs(diffSec);
  const rtf = new Intl.RelativeTimeFormat(getLocale(), { numeric: "auto" });
  if (abs < 60) return rtf.format(0, "second");
  if (abs < 3600) return rtf.format(Math.round(diffSec / 60), "minute");
  if (abs < 86400) return rtf.format(Math.round(diffSec / 3600), "hour");
  if (abs < 7 * 86400) return rtf.format(Math.round(diffSec / 86400), "day");
  // Beyond a week a calendar date reads better than "5 weeks ago".
  return new Date(then).toLocaleDateString(getLocale(), { day: "numeric", month: "short", year: "numeric" });
}

/** Time bucket of a chat for the grouped list (keys of `projects_ws.group_*`). */
export type TimeBucket = "today" | "yesterday" | "week" | "month" | "older";

/** Bucket of a date relative to the local calendar day of `now`. */
export function timeBucket(iso?: string | null, now: Date = new Date()): TimeBucket {
  if (!iso) return "older";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "older";
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const t = d.getTime();
  const day = 86400_000;
  if (t >= startOfToday) return "today";
  if (t >= startOfToday - day) return "yesterday";
  if (t >= startOfToday - 6 * day) return "week";
  if (t >= startOfToday - 29 * day) return "month";
  return "older";
}

export const TIME_BUCKETS: TimeBucket[] = ["today", "yesterday", "week", "month", "older"];

/**
 * Heading row of the project page side sections (Documenti, Membri): icon,
 * title, optional count badge and an action on the right.
 */
export function SectionHeading({
  icon,
  title,
  count,
  action,
}: {
  icon: React.ReactNode;
  title: string;
  count?: number;
  action?: React.ReactNode;
}) {
  return (
    <div className="flex items-center justify-between gap-2 px-5 pt-4 pb-3">
      <h2 className="flex min-w-0 items-center gap-2 text-sm font-semibold text-foreground">
        <span className="text-muted-foreground">{icon}</span>
        <span className="truncate">{title}</span>
        {count !== undefined ? (
          <span className="rounded-full bg-muted px-2 py-0.5 text-[10px] font-bold tabular-nums text-muted-foreground dark:bg-zinc-800">
            {count}
          </span>
        ) : null}
      </h2>
      {action}
    </div>
  );
}
