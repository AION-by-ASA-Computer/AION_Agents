"use client";

/**
 * Frame of the "I miei agenti", "Progetti" and "Automazioni" pages: title, one main action and the scroll area.
 *
 * Role: keeps the three pages identical and equal to the ones of AION Desktop, where the title is part of the page.
 * It therefore empties the header bar and the right panel of the shell; on narrow windows, where the sidebar is a
 * drawer, it adds the button that opens it (the bar used to carry it).
 * Used by: `MyProfilesPanel`, `ProjectsPanel`, `SchedulesPanel`.
 */
import { AlertTriangle, PanelLeft } from 'lucide-react'
import { useLayoutEffect, type ReactNode } from 'react'

import { useT } from '@/lib/i18n/use-t'
import { useShellActions } from '@/lib/shell/shell-context'
import './styles'
import { Toast } from './Toast'

export function PosterPage({
  title,
  subtitle,
  action,
  error,
  toast,
  children,
}: {
  title: string
  subtitle: string
  /** Main button, beside the title. */
  action?: ReactNode
  /** Failed operation, shown above the content. */
  error?: string | null
  /** Short message after an action (see `useToast`). */
  toast?: string | null
  children: ReactNode
}) {
  const t = useT()
  const { clearChrome, toggleSidebar } = useShellActions()
  useLayoutEffect(() => clearChrome(), [clearChrome])

  return (
    // The page owns its scroll area; it is also the container the width breakpoints look at.
    <div className="ag-page ag-scope min-h-0 flex-1">
      <div className="ag-wr">
        <button type="button" className="ag-btn q sq po-menu-btn" onClick={toggleSidebar} aria-label={t('cards.open_sidebar')} title={t('cards.open_sidebar')}>
          <PanelLeft aria-hidden />
        </button>
        <div className="ag-h">
          <div>
            <h1>{title}</h1>
            <p>{subtitle}</p>
          </div>
          {action}
        </div>
        {error ? (
          <p role="alert" className="ag-err-banner">
            <AlertTriangle aria-hidden />
            {error}
          </p>
        ) : null}
        {children}
      </div>
      <Toast text={toast ?? null} />
    </div>
  )
}
