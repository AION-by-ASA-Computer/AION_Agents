"use client";

/**
 * Dialog with a live poster on the left and the content on the right, like the agent editor.
 *
 * Role: the shared frame of the automation and project dialogs. It covers the window, keeps the focus inside, closes with
 * Esc, the X and a click outside, and with unsaved changes asks first, in the top bar where the X was. It is a plain
 * element and not a native `<dialog>` because the select menus used inside are portaled to `<body>`, which a native modal
 * makes unreachable. Side effect: what was in the page before it is `inert` while it is open.
 * Used by: `AgentEditorDialog`, `ScheduleJobDialog`, `RunHistoryDialog`, `NewProjectDialog`.
 */
import { Pencil, Trash2, X } from 'lucide-react'
import { useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react'
import { createPortal } from 'react-dom'

import type { CardColor } from '@/lib/look'
import { useT } from '@/lib/i18n/use-t'
import { colorStyle } from './look'
import './styles'

export function PosterDialog({
  label,
  color,
  off = false,
  poster,
  bar,
  footer,
  dirty = false,
  busy = false,
  onSubmit,
  onClose,
  children,
}: {
  /** Accessible name; also the visible title when there is no `bar`. */
  label: string
  /** Hue of the poster and of the controls that follow it. */
  color: CardColor
  /** Draw the poster faded (a paused automation). */
  off?: boolean
  /** Content of the poster. */
  poster: ReactNode
  /** Replaces the title in the top bar (e.g. the steps). */
  bar?: ReactNode
  footer?: ReactNode
  /** There are unsaved changes: closing asks first. */
  dirty?: boolean
  /** A save is running: the dialog cannot be dismissed. */
  busy?: boolean
  onSubmit?: () => void
  onClose: () => void
  children: ReactNode
}) {
  const t = useT()
  const ref = useRef<HTMLDivElement | null>(null)
  const [asking, setAsking] = useState(false)
  const pressedOutside = useRef(false)

  const request = () => {
    if (busy) return
    if (dirty) setAsking(true)
    else onClose()
  }
  // Latest version for the window listener, attached once.
  const requestRef = useRef(request)
  useEffect(() => {
    requestRef.current = request
  })

  // Take the focus and switch the app off behind the dialog; give both back on close.
  useEffect(() => {
    const before = document.activeElement as HTMLElement | null
    // Next.js renders the app straight into <body>, so there is no single root to switch off: every sibling already
    // there is. The select menus are added to <body> later, so they stay usable.
    const back = ref.current?.parentElement
    const behind = Array.from(document.body.children).filter(
      (el): el is HTMLElement => el instanceof HTMLElement && el !== back && !el.inert,
    )
    for (const el of behind) el.inert = true
    // A field with `autoFocus` already has it.
    if (!ref.current?.contains(document.activeElement)) ref.current?.focus()
    return () => {
      for (const el of behind) el.inert = false
      before?.focus()
    }
  }, [])

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return
      // An open menu inside (agent, select) takes this Esc for itself. Capture phase: it is still open here.
      if (ref.current?.querySelector('[role="combobox"][aria-expanded="true"], [aria-haspopup][aria-expanded="true"]')) return
      e.preventDefault()
      requestRef.current()
    }
    window.addEventListener('keydown', onKey, true)
    return () => window.removeEventListener('keydown', onKey, true)
  }, [])

  const submit = (e: FormEvent) => {
    e.preventDefault()
    onSubmit?.()
  }

  return createPortal(
    // The press must start outside too: selecting text and releasing on the backdrop is not a request to close.
    <div
      className="po-back ag-scope"
      onMouseDown={(e) => (pressedOutside.current = e.target === e.currentTarget)}
      onClick={(e) => e.target === e.currentTarget && pressedOutside.current && request()}
    >
      <div ref={ref} tabIndex={-1} role="dialog" aria-modal="true" aria-label={label} className="po-dlg ag-edit">
        <form noValidate onSubmit={submit} style={colorStyle(color)}>
          <div className={`ag-ps ag-pv${off ? ' po-off' : ''}`}>{poster}</div>
          <div className="ag-rt">
            {/* The keys keep the two bars apart: without them React would turn the X, focus included, into "Discard". */}
            {asking ? (
              <div key="ask" className="ag-steps ask">
                <p role="alert">{t('cards.unsaved')}</p>
                <button type="button" className="ag-btn del-now" onClick={onClose}>
                  <Trash2 aria-hidden />
                  {t('cards.discard')}
                </button>
                {/* Last, under the pointer that pressed the X: a double click never discards the work. */}
                <button type="button" className="ag-btn pri" autoFocus onClick={() => setAsking(false)}>
                  <Pencil aria-hidden />
                  {t('cards.keepEditing')}
                </button>
              </div>
            ) : (
              <div key="bar" className="ag-steps">
                {bar ?? <h2>{label}</h2>}
                <button type="button" className="ag-btn q sq" onClick={request} aria-label={t('cards.close')} title={t('cards.close')}>
                  <X aria-hidden />
                </button>
              </div>
            )}
            {/* `data-menu-bounds`: the agent menu places itself inside this scroll area, which would clip it. */}
            <div data-menu-bounds className="ag-pn">
              {children}
            </div>
            {footer ? <div className="ag-df">{footer}</div> : null}
          </div>
        </form>
      </div>
    </div>,
    document.body,
  )
}
