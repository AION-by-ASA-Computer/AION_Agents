"use client";

/**
 * Icon of a registered extension (admin-ui → Extensions).
 *
 * The backend stores `icon` as a free short string: either a lucide icon name
 * or an emoji. Importing the whole lucide set just to resolve names would bloat
 * the bundle, so only a small curated set is mapped; anything else that looks
 * like an emoji is rendered as text, and unknown names fall back to a puzzle.
 */

import { AppWindow, BarChart3, Blocks, FileText, Globe, LayoutGrid, Plug, Puzzle, type LucideIcon } from "lucide-react";

const ICONS: Record<string, LucideIcon> = {
  puzzle: Puzzle,
  "app-window": AppWindow,
  blocks: Blocks,
  "bar-chart-3": BarChart3,
  "file-text": FileText,
  globe: Globe,
  "layout-grid": LayoutGrid,
  plug: Plug,
};

/** Names offered by the form's icon picker (keys of the curated map). */
export const ICON_NAMES = Object.keys(ICONS);

/** True for plain lucide-style names (ascii letters, digits, dashes). */
const isName = (v: string) => /^[a-z0-9-]+$/i.test(v);

export function ExtensionIcon({ icon, className }: { icon?: string | null; className?: string }) {
  const value = (icon || "").trim();
  if (value && !isName(value)) {
    // Emoji or other glyph: shown as text, decorative.
    return (
      <span aria-hidden className={className}>
        {value}
      </span>
    );
  }
  const Cmp = ICONS[value.toLowerCase()] ?? Puzzle;
  return <Cmp className={className} aria-hidden />;
}
