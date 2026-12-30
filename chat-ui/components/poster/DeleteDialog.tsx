"use client";

/**
 * Confirmation before deleting an agent, a project or an automation.
 *
 * Role: one small dialog for the three pages. When `typeName` is set the user must first type the name by hand: the
 * delete button stays off until it matches and the field refuses pasted text (agents and projects take other things
 * with them and cannot be recovered). The caller owns the deletion; this dialog shows the question, the progress and
 * the error of the last attempt, because the page behind it is covered.
 * Used by: `MyProfilesPanel`, `DeleteProjectDialog`, `AutomationGrid`.
 */
import { AlertTriangle, Loader2 } from 'lucide-react'
import { useId, useState, type FormEvent, type SyntheticEvent } from 'react'

import { useT } from '@/lib/i18n/use-t'
import './styles'
import { useModalDialog } from './useModalDialog'

/**
 * Text with the differences a keyboard cannot control removed: accents stored as one or two code points, the kind of
 * space, and the quotes or dashes that "smart punctuation" replaces.
 */
const typeable = (text: string): string =>
  text
    .normalize('NFC')
    .replace(/\s/g, ' ')
    .replace(/[\u2018\u2019]/g, "'")
    .replace(/[\u201C\u201D]/g, '"')
    .replace(/\u2014|\u2013|--/g, '-')
    .trim()

export function DeleteDialog({
  name,
  text,
  confirmLabel,
  typeName = false,
  busy,
  error,
  onConfirm,
  onClose,
}: {
  name: string
  /** What is lost and what stays. */
  text: string
  confirmLabel: string
  typeName?: boolean
  /** The deletion is running: the controls are locked and the dialog cannot be dismissed. */
  busy: boolean
  error: string | null
  onConfirm: () => void
  onClose: () => void
}) {
  const t = useT()
  const id = useId()
  const ref = useModalDialog(() => {
    if (!busy) onClose()
  })
  const [typed, setTyped] = useState('')
  /** The last thing the user tried was pasting or dropping: the hint says why nothing happened. */
  const [pasteRefused, setPasteRefused] = useState(false)
  const confirmed = !typeName || typeable(typed) === typeable(name)

  const refuse = (e: SyntheticEvent) => {
    e.preventDefault()
    setPasteRefused(true)
  }

  // A form, so Enter confirms; the guard covers Enter pressed before the name matches or while deleting.
  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (confirmed && !busy) onConfirm()
  }

  return (
    <dialog ref={ref} className="ag-dlg ag-del ag-scope" aria-labelledby={`${id}-title`} aria-describedby={`${id}-text`}>
      {/* The padding is on the form, not on the dialog: a click on the dialog itself means "outside" and closes it. */}
      <form onSubmit={submit} autoComplete="off">
        <div className="hd">
          <h2 id={`${id}-title`}>{t('cards.delete_title', { name })}</h2>
          <p id={`${id}-text`}>{text}</p>
        </div>
        {typeName ? (
          <div>
            <label htmlFor={`${id}-name`}>
              {t('cards.delete_type')} <b>{name}</b>
            </label>
            {/* Read-only (not disabled) while deleting, so a failed attempt leaves the focus in place. */}
            <input
              id={`${id}-name`}
              className="ag-in"
              type="text"
              value={typed}
              readOnly={busy}
              onChange={(e) => {
                setTyped(e.target.value)
                setPasteRefused(false)
              }}
              onPaste={refuse}
              onDrop={refuse}
              aria-describedby={`${id}-hint`}
              spellCheck={false}
            />
            <p id={`${id}-hint`} className={`hint${pasteRefused ? ' bad' : ''}`} aria-live="polite">
              {pasteRefused ? t('cards.delete_no_paste') : t('cards.delete_hint')}
            </p>
          </div>
        ) : null}
        {error ? (
          <p role="alert" className="ag-err-banner">
            <AlertTriangle aria-hidden />
            {error}
          </p>
        ) : null}
        <div className="row">
          <button type="button" className="ag-btn" onClick={onClose} disabled={busy}>
            {t('btn.cancel')}
          </button>
          <button type="submit" className="ag-btn danger" disabled={!confirmed || busy}>
            {busy ? <Loader2 className="animate-spin" aria-hidden /> : null}
            {confirmLabel}
          </button>
        </div>
      </form>
    </dialog>
  )
}
