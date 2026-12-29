"use client";

/**
 * Short message after an action ("Automation started"), shown for a few seconds at the bottom of the page.
 * The page renders `text` in an `ag-toast` element. Used by the agents, projects and automations pages.
 */
import { useCallback, useEffect, useRef, useState } from 'react'

/** Long enough to read one sentence. */
const SHOWN_MS = 4500

/** `say` replaces any message still visible; `text` is null when there is nothing to show. */
export function useToast(): { text: string | null; say: (text: string) => void } {
  const [text, setText] = useState<string | null>(null)
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  // Stop a pending timer when the page goes away.
  useEffect(() => () => clearTimeout(timer.current), [])
  const say = useCallback((next: string) => {
    clearTimeout(timer.current)
    setText(next)
    timer.current = setTimeout(() => setText(null), SHOWN_MS)
  }, [])
  return { text, say }
}
