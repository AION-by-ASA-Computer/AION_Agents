"use client";

/**
 * Sidebar group listing the registered extensions (admin-ui).
 *
 * Reads `GET /v1/me/extensions` (active extensions the signed-in admin may
 * see) and renders one link per extension, icon + name, to the extension's
 * URL in a new tab. Used by `AppShell` in the rail and expanded sidebars.
 * Renders nothing when there are no extensions or the call fails, so the
 * admin navigation never depends on the registry being reachable.
 */

import { useEffect, useState } from "react";
import { apiBase } from "@/lib/api";
import { apiFetch } from "@/lib/api/headers";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";
import { ExtensionIcon } from "./ExtensionIcon";

type NavExtension = { id: string; name: string; url: string; icon?: string | null };

export function ExtensionNavLinks({ rail }: { rail: boolean }) {
  const t = useT();
  const [items, setItems] = useState<NavExtension[]>([]);

  useEffect(() => {
    let cancelled = false;
    apiFetch(`${apiBase()}/v1/me/extensions`)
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
  }, []);

  if (items.length === 0) return null;
  return (
    <div className="mt-4">
      {rail ? (
        <div className="mx-auto mb-2 h-px w-6 bg-sidebar-border" aria-hidden />
      ) : (
        <div className="mb-1 px-3 text-[10.5px] font-bold uppercase tracking-widest text-muted-foreground/60">{t("admin_nav.extensions")}</div>
      )}
      <ul className="space-y-0.5">
        {items.map((e) => (
          <li key={e.id}>
            <a
              href={e.url}
              target="_blank"
              rel="noopener noreferrer"
              title={rail ? e.name : undefined}
              className={cn(
                "focus-ring group flex items-center rounded-xl border border-transparent text-sm font-medium text-muted-foreground transition-colors hover:bg-secondary hover:text-foreground",
                rail ? "mx-auto h-9 w-9 justify-center" : "gap-3 px-3 py-2",
              )}
            >
              <ExtensionIcon icon={e.icon} className="h-4 w-4 shrink-0 text-center leading-none" />
              {rail ? <span className="sr-only">{e.name}</span> : <span className="truncate">{e.name}</span>}
            </a>
          </li>
        ))}
      </ul>
    </div>
  );
}
