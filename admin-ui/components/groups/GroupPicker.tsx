"use client";

/**
 * Group multi-select as a dropdown, used wherever an account's groups are
 * chosen: the create-user wizard (Users page) and the "Access" dialog of a
 * user. The trigger shows the chosen groups as small chips; the floating list
 * toggles them with a check mark. The default group (the one new accounts
 * join) carries a star. Controlled component: the parent owns the selected
 * ids; groups are optional, so an empty selection is valid.
 *
 * Positioning and portal logic mirror `components/ui/Select.tsx` (the list is
 * portaled into the closest <dialog> so it stays above native modals and is
 * never clipped by the dialog's scroll container).
 */

import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Check, ChevronDown, Search, Star } from "lucide-react";
import { cn } from "@/lib/cn";
import { inputCls } from "@/components/ui/classes";
import { k, type Group, type T } from "./shared";

const GAP = 6;
const MAX_LIST = 320;
/** Above this many groups the list gets a search field. */
const SEARCH_FROM = 7;

/**
 * @param groups     every group of the tenant (`GET /admin/groups`)
 * @param value      selected group ids
 * @param invalid    paints the trigger's border red
 * @param disabled   read-only display of the selection (no list)
 * @param labelledBy id of the visible label of the field
 */
export function GroupPicker({
  groups,
  value,
  onChange,
  invalid,
  disabled,
  labelledBy,
  t,
}: {
  groups: Group[];
  value: string[];
  onChange: (ids: string[]) => void;
  invalid?: boolean;
  disabled?: boolean;
  labelledBy?: string;
  t: T;
}) {
  const uid = useId();
  const listId = `${uid}-list`;
  const btn = useRef<HTMLButtonElement>(null);
  const pop = useRef<HTMLDivElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);
  const [pos, setPos] = useState<{ top?: number; bottom?: number; left: number; width: number; maxHeight: number } | null>(null);
  const [host, setHost] = useState<HTMLElement | null>(null);

  const withSearch = groups.length >= SEARCH_FROM;
  // Default group first, then alphabetical: the one most admins look for.
  const sorted = useMemo(
    () => [...groups].sort((a, b) => Number(b.is_default) - Number(a.is_default) || a.name.localeCompare(b.name)),
    [groups],
  );
  const shown = useMemo(() => {
    const q = query.trim().toLowerCase();
    return q ? sorted.filter((g) => g.name.toLowerCase().includes(q) || (g.description || "").toLowerCase().includes(q)) : sorted;
  }, [sorted, query]);
  const chosen = useMemo(() => sorted.filter((g) => value.includes(g.id)), [sorted, value]);

  // Place the list under the trigger, or above it when there is no room.
  const place = useCallback(() => {
    const el = btn.current;
    if (!el) return;
    const r = el.getBoundingClientRect();
    const below = window.innerHeight - r.bottom - GAP - 8;
    const above = r.top - GAP - 8;
    const wanted = Math.min(MAX_LIST, groups.length * 44 + (withSearch ? 56 : 12));
    const up = below < Math.min(wanted, 180) && above > below;
    const room = Math.max(140, Math.min(MAX_LIST, up ? above : below));
    const left = Math.max(8, Math.min(window.innerWidth - r.width - 8, r.left));
    setPos(up ? { bottom: window.innerHeight - r.top + GAP, left, width: r.width, maxHeight: room } : { top: r.bottom + GAP, left, width: r.width, maxHeight: room });
  }, [groups.length, withSearch]);

  const openList = () => {
    if (disabled) return;
    setHost((btn.current?.closest("dialog") as HTMLElement | null) ?? document.body);
    setQuery("");
    setActive(0);
    setOpen(true);
  };
  const close = useCallback((refocus = true) => {
    setOpen(false);
    if (refocus) btn.current?.focus();
  }, []);

  const toggle = (id: string) => onChange(value.includes(id) ? value.filter((x) => x !== id) : [...value, id]);

  useLayoutEffect(() => {
    if (open) place();
  }, [open, place]);

  // Focus the search field when the list opens (keyboard users type at once).
  useEffect(() => {
    if (open && withSearch) searchRef.current?.focus();
  }, [open, withSearch]);

  // Close on outside click; follow the trigger on scroll / resize.
  useEffect(() => {
    if (!open) return;
    const away = (e: MouseEvent) => {
      const n = e.target as Node;
      if (!pop.current?.contains(n) && !btn.current?.contains(n)) setOpen(false);
    };
    const onScroll = (e: Event) => {
      if (pop.current?.contains(e.target as Node)) return;
      place();
    };
    document.addEventListener("mousedown", away);
    window.addEventListener("scroll", onScroll, true);
    window.addEventListener("resize", place);
    return () => {
      document.removeEventListener("mousedown", away);
      window.removeEventListener("scroll", onScroll, true);
      window.removeEventListener("resize", place);
    };
  }, [open, place]);

  useEffect(() => {
    if (!open) return;
    pop.current?.querySelector<HTMLElement>(`[data-i="${active}"]`)?.scrollIntoView({ block: "nearest" });
  }, [open, active]);

  // Shared keyboard handling for trigger and search field (combobox pattern).
  const onKeyDown = (e: React.KeyboardEvent) => {
    if (disabled) return;
    const key = e.key;
    if (!open) {
      if (key === "ArrowDown" || key === "ArrowUp" || key === "Enter" || key === " ") {
        e.preventDefault();
        openList();
      }
      return;
    }
    if (key === "Escape") {
      // Keep the surrounding <dialog> from closing with the list.
      e.preventDefault();
      e.stopPropagation();
      close();
    } else if (key === "ArrowDown") {
      e.preventDefault();
      setActive((a) => Math.min(shown.length - 1, a + 1));
    } else if (key === "ArrowUp") {
      e.preventDefault();
      setActive((a) => Math.max(0, a - 1));
    } else if (key === "Enter" || (key === " " && e.target === btn.current)) {
      // Toggle without closing: several groups are usually picked in a row.
      e.preventDefault();
      const g = shown[active];
      if (g) toggle(g.id);
    } else if (key === "Tab") {
      setOpen(false);
    }
  };

  if (groups.length === 0) return <p className="text-sm text-muted-foreground">{t(`${k}.picker.no_groups`)}</p>;

  return (
    <>
      <button
        ref={btn}
        type="button"
        role="combobox"
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={open ? listId : undefined}
        aria-activedescendant={open && shown[active] ? `${uid}-o${active}` : undefined}
        aria-labelledby={labelledBy}
        aria-invalid={invalid || undefined}
        disabled={disabled}
        onClick={() => (open ? close(false) : openList())}
        onKeyDown={onKeyDown}
        className={cn(
          inputCls,
          "flex min-h-[2.75rem] cursor-pointer items-center gap-2 py-1.5 text-left disabled:cursor-default",
          open && "border-foreground/40",
          invalid && "border-destructive/60",
        )}
      >
        <span className="flex min-w-0 flex-1 flex-wrap items-center gap-1.5">
          {chosen.length === 0 ? (
            <span className="text-muted-foreground/70">{t(`${k}.picker.none`)}</span>
          ) : (
            chosen.map((g) => (
              <span key={g.id} className="inline-flex max-w-full items-center gap-1 rounded-md bg-secondary px-2 py-0.5 text-[13px] font-medium text-foreground">
                {g.is_default && <Star className="h-3 w-3 shrink-0 fill-warning text-warning" aria-label={t(`${k}.default_badge`)} />}
                <span className="truncate">{g.name}</span>
              </span>
            ))
          )}
        </span>
        {!disabled && (
          <ChevronDown className={cn("h-4 w-4 shrink-0 text-muted-foreground transition-transform duration-150", open && "rotate-180")} aria-hidden />
        )}
      </button>

      {open &&
        pos &&
        host &&
        createPortal(
          <div
            ref={pop}
            style={{ position: "fixed", top: pos.top, bottom: pos.bottom, left: pos.left, width: pos.width, maxHeight: pos.maxHeight }}
            className="z-[100] flex flex-col overflow-hidden rounded-2xl border border-border bg-popover text-popover-foreground shadow-[0_18px_40px_-16px_rgba(0,0,0,0.5)]"
          >
            {withSearch && (
              <div className="flex items-center gap-2 border-b border-border px-3">
                <Search className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden />
                <input
                  ref={searchRef}
                  value={query}
                  onChange={(e) => {
                    setQuery(e.target.value);
                    setActive(0);
                  }}
                  onKeyDown={onKeyDown}
                  placeholder={t(`${k}.picker.search`)}
                  aria-label={t(`${k}.picker.search`)}
                  aria-controls={listId}
                  className="h-10 min-w-0 flex-1 bg-transparent text-sm outline-none placeholder:text-muted-foreground/70"
                />
              </div>
            )}
            <ul
              id={listId}
              role="listbox"
              aria-multiselectable="true"
              aria-labelledby={labelledBy}
              tabIndex={-1}
              className="min-h-0 flex-1 overflow-y-auto overscroll-contain p-1.5"
              // Keep focus on the trigger / search field while clicking options.
              onMouseDown={(e) => e.preventDefault()}
            >
              {shown.length === 0 && <li className="px-2.5 py-2 text-sm text-muted-foreground">{t(`${k}.picker.no_match`)}</li>}
              {shown.map((g, i) => {
                const on = value.includes(g.id);
                return (
                  <li
                    key={g.id}
                    id={`${uid}-o${i}`}
                    data-i={i}
                    role="option"
                    aria-selected={on}
                    onMouseMove={() => active !== i && setActive(i)}
                    onClick={() => toggle(g.id)}
                    className={cn("flex cursor-pointer items-center gap-2.5 rounded-lg px-2.5 py-2 text-sm transition-colors", i === active && "bg-secondary")}
                  >
                    {/* Checkbox-like box: a multi-select must not look like a single choice. */}
                    <span
                      className={cn(
                        "flex h-4 w-4 shrink-0 items-center justify-center rounded border transition-colors",
                        on ? "border-foreground bg-foreground text-background" : "border-border",
                      )}
                      aria-hidden
                    >
                      {on && <Check className="h-3 w-3" strokeWidth={3} />}
                    </span>
                    <span className="min-w-0 flex-1">
                      <span className={cn("flex items-center gap-1.5", on && "font-medium")}>
                        <span className="truncate">{g.name}</span>
                        {g.is_default && <Star className="h-3.5 w-3.5 shrink-0 fill-warning text-warning" aria-label={t(`${k}.default_badge`)} />}
                      </span>
                      {(g.is_default || g.description) && (
                        <span className="block truncate text-xs text-muted-foreground">
                          {g.is_default ? t(`${k}.default_hint`) : g.description}
                        </span>
                      )}
                    </span>
                  </li>
                );
              })}
            </ul>
          </div>,
          host,
        )}
    </>
  );
}
