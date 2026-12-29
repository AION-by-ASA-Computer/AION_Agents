"use client";

/**
 * "Add" button of the Plugins page and of a plugin: the ways to bring in what is not in
 * a catalog, as a plugin of its own or inside the open one.
 * Keyboard follows the WAI-ARIA menu button pattern (arrows, Home/End, Esc). It only
 * calls back; the page opens the matching dialog.
 */
import { ChevronDown, Plus, type LucideIcon } from "lucide-react";
import { useEffect, useId, useRef, useState, type KeyboardEvent } from "react";
import { useT } from "@/lib/i18n/use-t";
import { Spinner } from "./parts";

export interface AddItem {
  /** Texts are `admin_plugins.add.<id>` and `<id>_hint`. */
  id: string;
  icon: LucideIcon;
}

/**
 * @param onSelect gets the id of the chosen entry
 * @param compact  in the bar of a plugin, next to its other actions
 */
export function AddMenu({ items, busy, onSelect, compact = false }: { items: AddItem[]; busy: boolean; onSelect: (id: string) => void; compact?: boolean }) {
  const t = useT();
  const id = useId();
  const [open, setOpen] = useState(false);
  const button = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);

  // While open: focus the first entry and close on a press outside.
  useEffect(() => {
    if (!open) return;
    menu.current?.querySelector<HTMLButtonElement>("[role=menuitem]")?.focus();
    const onDown = (e: MouseEvent) => {
      const target = e.target as Node;
      if (!menu.current?.contains(target) && !button.current?.contains(target)) setOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [open]);

  const close = () => {
    setOpen(false);
    button.current?.focus();
  };
  const onKey = (e: KeyboardEvent) => {
    const entries = [...(menu.current?.querySelectorAll<HTMLButtonElement>("[role=menuitem]") ?? [])];
    const at = entries.indexOf(document.activeElement as HTMLButtonElement);
    const move = (n: number) => entries[(n + entries.length) % entries.length]?.focus();
    if (e.key === "ArrowDown") move(at + 1);
    else if (e.key === "ArrowUp") move(at - 1);
    else if (e.key === "Home") move(0);
    else if (e.key === "End") move(entries.length - 1);
    else if (e.key === "Escape") close();
    else if (e.key === "Tab") return setOpen(false);
    else return;
    e.preventDefault();
  };

  if (items.length === 0) return null;
  return (
    <div className="relative">
      <button ref={button} type="button" aria-haspopup="menu" aria-expanded={open} aria-controls={open ? id : undefined} disabled={busy} onClick={() => setOpen(!open)} className={compact ? "pl-btn" : "pl-btn tall pri"}>
        {busy ? <Spinner /> : <Plus aria-hidden />}
        {t("admin_plugins.add.title")}
        <ChevronDown aria-hidden />
      </button>
      {open ? (
        <div
          ref={menu}
          id={id}
          role="menu"
          aria-label={t("admin_plugins.add.title")}
          onKeyDown={onKey}
          className="plugins-menu absolute right-0 top-[calc(100%+6px)] z-30 w-[320px] max-w-[calc(100vw-2rem)] origin-top-right rounded-2xl border border-border bg-popover p-1.5 shadow-[0_16px_40px_-16px_rgb(0_0_0/0.55)] @max-[600px]:left-0 @max-[600px]:right-auto"
        >
          {items.map(({ id: key, icon: Icon }) => (
            <button
              key={key}
              type="button"
              role="menuitem"
              tabIndex={-1}
              onClick={() => {
                close();
                onSelect(key);
              }}
              className="flex w-full cursor-pointer items-start gap-3 rounded-xl px-2.5 py-2 text-left outline-none transition-colors hover:bg-muted focus-visible:bg-muted"
            >
              <Icon className="mt-0.5 h-4 w-4 shrink-0 text-muted-foreground" aria-hidden />
              <span className="min-w-0">
                <span className="block text-[13px] font-medium">{t(`admin_plugins.add.${key}`)}</span>
                <span className="block text-xs text-muted-foreground">{t(`admin_plugins.add.${key}_hint`)}</span>
              </span>
            </button>
          ))}
        </div>
      ) : null}
    </div>
  );
}
