"use client";

/**
 * Sidebar entries for the extensions registered in AION Agents (chat-ui).
 *
 * Fetches `GET /v1/me/extensions`, which already filters by the caller's
 * access (active extensions only; non-admins see just those marked visible to
 * everyone), and renders one link per extension, icon + name, opening the
 * extension's URL in a new tab. Rendered inside `ThreadSidebar` in both the
 * collapsed (icon only) and expanded variants. Failures render nothing: the
 * navigation must never break because the registry is unavailable.
 * See `docs/security/extensions.md`.
 */

import { useEffect, useState } from "react";
import { AppWindow, BarChart3, Blocks, FileText, Globe, LayoutGrid, Plug, Puzzle, type LucideIcon } from "lucide-react";
import { apiBase } from "@/lib/config";
import { cn } from "@/lib/cn";

/** Navigation entry returned by the backend (never carries accounts or keys). */
type NavExtension = { id: string; slug: string; name: string; url: string; icon?: string | null };

/** Curated lucide names; the icon field may also be an emoji (rendered as text). */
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

function Glyph({ icon }: { icon?: string | null }) {
  const v = (icon || "").trim();
  if (v && !/^[a-z0-9-]+$/i.test(v)) return <span aria-hidden className="inline-flex h-4 w-4 items-center justify-center text-sm leading-none">{v}</span>;
  const Icon = ICONS[v.toLowerCase()] ?? Puzzle;
  return <Icon className="h-4 w-4 shrink-0" aria-hidden />;
}

/** `collapsed` renders icon-only buttons (rail); otherwise full-width rows. */
export function ExtensionNavLinks({ token, collapsed }: { token: string | null; collapsed?: boolean }) {
  const [items, setItems] = useState<NavExtension[]>([]);

  useEffect(() => {
    if (!token) return;
    let cancelled = false;
    void fetch(`${apiBase()}/v1/me/extensions`, { headers: { Authorization: `Bearer ${token}` } })
      .then((r) => (r.ok ? r.json() : { items: [] }))
      .then((d: { items?: NavExtension[] }) => {
        if (!cancelled) setItems(Array.isArray(d.items) ? d.items : []);
      })
      .catch(() => {
        if (!cancelled) setItems([]);
      });
    return () => {
      cancelled = true;
    };
  }, [token]);

  // Without a token the list is never shown (a stale one is hidden after logout).
  if (!token || items.length === 0) return null;
  return (
    <div className={cn("flex flex-col", collapsed ? "mt-1.5 items-center gap-1.5" : "mt-1 gap-1 px-2.5")} data-testid="extension-nav">
      {items.map((e) => (
        <a
          key={e.id}
          href={e.url}
          target="_blank"
          rel="noopener noreferrer"
          title={e.name}
          aria-label={collapsed ? e.name : undefined}
          className={
            collapsed
              ? "inline-flex h-9 w-9 items-center justify-center rounded-xl text-muted-foreground transition-all duration-200 hover:bg-muted/60 hover:text-foreground"
              : "group flex items-center gap-2.5 rounded-xl px-3 py-2 text-sm font-medium text-muted-foreground transition-all duration-300 hover:translate-x-1 hover:bg-muted/50 hover:text-foreground"
          }
        >
          <Glyph icon={e.icon} />
          {collapsed ? null : <span className="truncate">{e.name}</span>}
        </a>
      ))}
    </div>
  );
}
