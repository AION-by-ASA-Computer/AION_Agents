"use client";

/**
 * "More actions" menu of a poster (agent, automation, project).
 *
 * Role: a small fixed menu under the "…" button. Keyboard: arrows move, Esc closes and returns focus to the button, a
 * click outside closes. It is portaled to `<body>`: the pages are size containers, which may become the reference of
 * fixed elements inside them. The page decides the entries and what they do.
 * Used by: `MyProfilesPanel`, `AutomationGrid`, `ProjectsPanel`.
 */
import { useCallback, useEffect, useRef, type KeyboardEvent } from 'react'
import { createPortal } from 'react-dom'
import type { LucideIcon } from 'lucide-react'

import './styles'
import type { MenuAnchor } from './menu-anchor'

/** One entry. `danger` marks a destructive one. */
export interface PosterMenuItem {
  icon: LucideIcon
  label: string
  onSelect: () => void
  danger?: boolean
}

export function PosterMenu({ anchor, items, onClose }: { anchor: MenuAnchor; items: PosterMenuItem[]; onClose: () => void }) {
  const ref = useRef<HTMLDivElement | null>(null)
  const { trigger } = anchor

  const close = useCallback(
    (restoreFocus: boolean) => {
      onClose()
      if (restoreFocus) trigger.focus()
    },
    [trigger, onClose],
  )

  // Focus the first item on open.
  useEffect(() => ref.current?.querySelector<HTMLButtonElement>('button')?.focus(), [])

  // Close on any pointer press outside the menu; a press on the trigger is left to the trigger, which toggles.
  useEffect(() => {
    const onDown = (e: MouseEvent) => {
      if (!ref.current?.contains(e.target as Node) && !trigger.contains(e.target as Node)) close(false)
    }
    document.addEventListener('mousedown', onDown)
    return () => document.removeEventListener('mousedown', onDown)
  }, [close, trigger])

  const onKey = (e: KeyboardEvent<HTMLDivElement>) => {
    if (e.key === 'Escape') {
      e.preventDefault()
      close(true)
      return
    }
    if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return
    e.preventDefault()
    const buttons = Array.from(ref.current?.querySelectorAll<HTMLButtonElement>('button') ?? [])
    const at = buttons.indexOf(document.activeElement as HTMLButtonElement)
    const step = e.key === 'ArrowDown' ? 1 : -1
    buttons[(at + step + buttons.length) % buttons.length]?.focus()
  }

  // Near the bottom of the window the menu opens above its button (36px per entry plus its padding).
  const height = items.length * 36 + 12
  const top = anchor.bottom + 6 + height > window.innerHeight ? Math.max(8, anchor.top - 6 - height) : anchor.bottom + 6

  return createPortal(
    <div ref={ref} role="menu" className="ag-menu ag-scope" style={{ top, right: anchor.right }} onKeyDown={onKey}>
      {items.map(({ icon: Icon, label, onSelect, danger }) => (
        <button
          key={label}
          type="button"
          role="menuitem"
          className={danger ? 'del' : undefined}
          onClick={() => {
            onClose()
            onSelect()
          }}
        >
          <Icon aria-hidden />
          {label}
        </button>
      ))}
    </div>,
    document.body,
  )
}
