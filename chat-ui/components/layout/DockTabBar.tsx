"use client";

/**
 * Top bar of the right dock (chat and project panels): a row of tabs that
 * adapts to the dock width and a close button that always stays visible.
 *
 * At narrow widths labels collapse to icon-only (tooltip + accessible name
 * remain) so all tabs fit; if there are more tabs than space even for icons,
 * the tab strip scrolls horizontally while the close button stays pinned.
 * The active tab is scrolled into view when it changes or the dock is resized.
 */

import { useEffect, useRef, type ReactNode } from "react";
import { X } from "lucide-react";

import { cn } from "@/lib/cn";

export type DockTabItem = {
  id: string;
  label: string;
  icon: ReactNode;
  /** Extra classes for the selected state (coloured tabs in the chat dock). */
  activeClassName?: string;
};

export function DockTabBar({
  tabs,
  active,
  onSelect,
  onClose,
  ariaLabel,
  closeTitle,
}: {
  tabs: DockTabItem[];
  active: string;
  onSelect: (id: string) => void;
  onClose: () => void;
  ariaLabel: string;
  closeTitle: string;
}) {
  const stripRef = useRef<HTMLDivElement | null>(null);
  const tabIds = tabs.map((tab) => tab.id).join("|");

  useEffect(() => {
    const strip = stripRef.current;
    if (!strip) return;
    const reveal = (smooth: boolean) => {
      const el = strip.querySelector<HTMLElement>('[data-active="true"]');
      if (!el) return;
      const box = strip.getBoundingClientRect();
      const rect = el.getBoundingClientRect();
      if (rect.left < box.left) {
        strip.scrollTo({
          left: strip.scrollLeft - (box.left - rect.left) - 8,
          behavior: smooth ? "smooth" : "auto",
        });
      } else if (rect.right > box.right) {
        strip.scrollTo({
          left: strip.scrollLeft + (rect.right - box.right) + 8,
          behavior: smooth ? "smooth" : "auto",
        });
      }
    };
    reveal(true);
    if (typeof ResizeObserver === "undefined") return;
    let frame = 0;
    const observer = new ResizeObserver(() => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => reveal(false));
    });
    observer.observe(strip);
    return () => {
      cancelAnimationFrame(frame);
      observer.disconnect();
    };
  }, [active, tabIds]);

  return (
    <div className="flex h-12 shrink-0 items-center gap-1.5 border-b border-black/[0.06] bg-card/60 px-2.5 backdrop-blur-xl dark:border-white/[0.08] dark:bg-card/40">
      <div
        ref={stripRef}
        role="tablist"
        aria-label={ariaLabel}
        className="no-scrollbar flex min-w-0 flex-1 items-center gap-1 overflow-x-auto scroll-smooth"
      >
        {tabs.map((tab) => {
          const isActive = active === tab.id;
          return (
            <button
              key={tab.id}
              type="button"
              role="tab"
              aria-selected={isActive}
              aria-label={tab.label}
              title={tab.label}
              data-active={isActive ? "true" : undefined}
              onClick={() => onSelect(tab.id)}
              className={cn(
                "@container focus-ring relative flex h-9 min-w-8 flex-1 basis-0 items-center justify-center gap-1.5 rounded-xl px-2 text-xs font-semibold transition-all duration-200",
                isActive
                  ? tab.activeClassName ??
                      "bg-black/[0.08] font-semibold text-foreground shadow-2xs ring-1 ring-black/10 dark:bg-white/[0.12] dark:ring-white/15"
                  : "text-muted-foreground hover:bg-muted/50 hover:text-foreground",
              )}
            >
              {tab.icon}
              <span
                className="hidden min-w-0 truncate whitespace-nowrap @min-[7rem]:inline"
                aria-hidden
              >
                {tab.label}
              </span>
            </button>
          );
        })}
      </div>
      <div className="flex shrink-0 items-center border-l border-black/[0.06] pl-1 dark:border-white/[0.08]">
        <button
          type="button"
          onClick={onClose}
          title={closeTitle}
          aria-label={closeTitle}
          className="focus-ring flex h-8 w-8 items-center justify-center rounded-xl text-muted-foreground transition hover:bg-muted/60 hover:text-foreground"
        >
          <X size={15} aria-hidden />
        </button>
      </div>
    </div>
  );
}
