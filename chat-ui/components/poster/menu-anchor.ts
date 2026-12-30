/**
 * Position of the "more actions" menu of a poster, measured from the button that opens it.
 * Kept apart from `PosterMenu` so that module exports only components (React Fast Refresh).
 */

/** Viewport pixels of the button (`right` counts from the right edge) and the button itself, to give focus back. */
export interface MenuAnchor {
  trigger: HTMLElement
  top: number
  bottom: number
  right: number
}

/** Measures `trigger` now; the menu is closed, not moved, when the page changes. */
export function anchorOf(trigger: HTMLElement): MenuAnchor {
  const rect = trigger.getBoundingClientRect()
  return { trigger, top: rect.top, bottom: rect.bottom, right: Math.max(8, window.innerWidth - rect.right) }
}
