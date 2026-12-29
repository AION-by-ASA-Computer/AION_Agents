"use client";

/**
 * Hook that drives a native `<dialog>` as a modal for the small confirmations.
 *
 * Role: `showModal()` gives the focus trap, inert background and focus return for free, so the dialogs do not
 * reimplement them. The hook opens the dialog on mount and routes both ways of dismissing it (Esc and a click on
 * the backdrop) to `onRequestClose`, which lets the caller refuse while an operation is running.
 * Used by: `DeleteDialog`.
 */
import { useEffect, useRef, type RefObject } from 'react'

/**
 * Opens the dialog held by the returned ref as a modal while the component is mounted.
 *
 * @param onRequestClose called for Esc and for a click outside the dialog; the caller decides whether to close.
 */
export function useModalDialog(onRequestClose: () => void): RefObject<HTMLDialogElement | null> {
  const ref = useRef<HTMLDialogElement | null>(null)
  // Latest callback, so the listeners below are attached once and never see a stale closure.
  const closeRef = useRef(onRequestClose)
  useEffect(() => {
    closeRef.current = onRequestClose
  })

  useEffect(() => {
    const dialog = ref.current
    if (!dialog) return
    // jsdom (tests) has no showModal; fall back to the `open` attribute so the content is still reachable.
    if (typeof dialog.showModal === 'function') {
      if (!dialog.open) dialog.showModal()
    } else dialog.setAttribute('open', '')
    // Esc fires `cancel`; its default would close the dialog without giving the caller a say.
    const onCancel = (e: Event) => {
      e.preventDefault()
      closeRef.current()
    }
    // A click whose target is the <dialog> itself landed on the backdrop (the content fills the box). The press must
    // have started there too: selecting text in a field and releasing outside also ends in a click on the dialog.
    let pressedOutside = false
    const onMouseDown = (e: MouseEvent) => {
      pressedOutside = e.target === dialog
    }
    const onClick = (e: MouseEvent) => {
      if (e.target === dialog && pressedOutside) closeRef.current()
    }
    dialog.addEventListener('cancel', onCancel)
    dialog.addEventListener('mousedown', onMouseDown)
    dialog.addEventListener('click', onClick)
    return () => {
      dialog.removeEventListener('cancel', onCancel)
      dialog.removeEventListener('mousedown', onMouseDown)
      dialog.removeEventListener('click', onClick)
      if (dialog.open && typeof dialog.close === 'function') dialog.close()
    }
  }, [])
  return ref
}
