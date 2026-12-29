"use client";

/**
 * Message after an action, bottom centre (text from `useToast`). Portaled to `<body>`: inside the right panel, which
 * is blurred and animated, a fixed element would be placed relative to the panel.
 * Used by: `PosterPage`, `AutomationGrid`.
 */
import { createPortal } from 'react-dom'

import './styles'

export function Toast({ text }: { text: string | null }) {
  // Never set during the server render, so `document` is always there.
  if (!text) return null
  return createPortal(
    <p role="status" className="ag-toast ag-scope">
      {text}
    </p>,
    document.body,
  )
}
