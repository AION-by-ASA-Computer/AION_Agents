/**
 * Arrow-key navigation of a radio group made of buttons.
 *
 * Role: shared by the colour picker (`ColorPicker`) and the symbols of the agent editor (`EditorSteps`).
 */
import type { KeyboardEvent } from 'react'

/**
 * Arrow-key navigation of a radio group (roving tabindex): moves focus and selection to the neighbouring
 * radio, wrapping around. Only the selected radio is in the tab order, as WAI-ARIA expects.
 */
export function arrowKeys(e: KeyboardEvent<HTMLElement>) {
  const step = e.key === 'ArrowRight' || e.key === 'ArrowDown' ? 1 : e.key === 'ArrowLeft' || e.key === 'ArrowUp' ? -1 : 0
  if (!step) return
  const radios = Array.from(e.currentTarget.querySelectorAll<HTMLButtonElement>('[role="radio"]'))
  const at = radios.indexOf(document.activeElement as HTMLButtonElement)
  if (at < 0) return
  e.preventDefault()
  const next = radios[(at + step + radios.length) % radios.length]
  next.focus()
  next.click()
}
