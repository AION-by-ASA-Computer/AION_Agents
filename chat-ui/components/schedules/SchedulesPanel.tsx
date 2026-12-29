"use client";

/**
 * "Automazioni" page (route `/schedules`): a grid of posters, one per personal automation of the user.
 *
 * Role: the next to run comes first (double width) and the paused ones last; filters, search and creation live here, the
 * actions of a poster in `AutomationGrid`, the data in `useAutomations`. With no automation the page shows ready
 * examples. The automations of a project are in the project's panel (`AutomationsSection`). Look ported from AION
 * Desktop, shared with the agents and projects pages.
 * Gated by the `schedules` chat feature: without it the sidebar entry is hidden and the page shows `FeatureNotEnabled`,
 * also when the backend answers `403 feature_not_allowed` (permissions changed since `/auth/me` was read).
 */
import { Loader2, Plus, Search } from "lucide-react";
import { useState } from "react";

import { FeatureNotEnabled } from "@/components/layout/FeatureNotEnabled";
import { PosterPage } from "@/components/poster/PosterPage";
import { useCurrentUser } from "@/lib/auth/current-user";
import { useT } from "@/lib/i18n/use-t";
import { AutomationGrid } from "./AutomationGrid";
import { ScheduleJobDialog } from "./ScheduleJobDialog";
import { splitAutomations, type AutomationSeed, type FilterTab } from "./schedules-logic";
import { SchedulesEmptyState } from "./SchedulesEmptyState";
import { useAutomations } from "./useAutomations";

const TABS: FilterTab[] = ["all", "active", "paused"];

export function SchedulesPanel() {
  const t = useT();
  const { hasFeature } = useCurrentUser();
  const allowed = hasFeature("schedules");
  const api = useAutomations(undefined, allowed);
  const { jobs, agentNames, disabled, error } = api;
  const [query, setQuery] = useState("");
  const [tab, setTab] = useState<FilterTab>("all");
  /** Seed of the open creation dialog (empty for a blank one); null when closed. */
  const [creating, setCreating] = useState<AutomationSeed | null>(null);

  if (!allowed || api.forbidden) return <FeatureNotEnabled />;

  const list = jobs ?? [];
  const split = splitAutomations(list, query, agentNames);
  const visible = [...(tab === "paused" ? [] : split.active), ...(tab === "active" ? [] : split.paused)];
  const active = list.filter((j) => j.enabled).length;
  const counts: Record<FilterTab, number> = { all: list.length, active, paused: list.length - active };
  const narrowed = tab !== "all" || query.trim() !== "";

  return (
    <PosterPage
      title={t("schedulesPage.title")}
      subtitle={t("schedules_ui.subtitle")}
      error={error}
      action={
        list.length > 0 ? (
          <button type="button" className="ag-btn pri" onClick={() => setCreating({})}>
            <Plus aria-hidden />
            {t("schedulesPage.new")}
          </button>
        ) : null
      }
    >
      {jobs === null ? (
        <p className="ag-none">
          <Loader2 className="mx-auto mb-2 animate-spin" size={16} aria-hidden />
          {t("schedulesPage.loading")}
        </p>
      ) : null}
      {disabled ? <p className="po-info">{t("schedulesPage.feature_disabled")}</p> : null}
      {jobs !== null && list.length === 0 && !disabled && !error ? <SchedulesEmptyState onCreate={(seed) => setCreating(seed ?? {})} /> : null}

      {/* With a single automation there is nothing to filter. */}
      {list.length > 1 ? (
        <div className="po-bar">
          <div className="po-seg" role="group" aria-label={t("schedules_ui.filter_label")}>
            {TABS.map((id) => (
              <button key={id} type="button" aria-pressed={tab === id} onClick={() => setTab(id)}>
                {t(`schedules_ui.filter_${id}`)}
                <span>{counts[id]}</span>
              </button>
            ))}
          </div>
          <label className="ag-find">
            <Search aria-hidden />
            <input
              type="search"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder={t("schedules_ui.search")}
              aria-label={t("schedules_ui.search")}
            />
          </label>
        </div>
      ) : null}

      {list.length > 0 && visible.length === 0 ? <p className="ag-none">{t("schedules_ui.no_results")}</p> : null}
      {/* Mounted with an empty list too: the message after deleting the last automation lives in the grid. The wide
          poster and the "new" tile belong to the whole list, not to a search. */}
      {jobs !== null ? (
        <AutomationGrid jobs={visible} api={api} featured={!narrowed} onCreate={narrowed || list.length === 0 ? undefined : () => setCreating({})} />
      ) : null}

      {creating ? <ScheduleJobDialog job={null} seed={creating} onClose={() => setCreating(null)} onSaved={() => void api.reload()} /> : null}
    </PosterPage>
  );
}
