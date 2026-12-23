"use client";

/** History of one trigger in plain words: why each event did, or did not, start the agent. */

import Link from "next/link";
import { useEffect, useState } from "react";

import { useTriggerText } from "@/components/triggers/text";
import { Badge } from "@/components/settings/ui";
import type { TriggersApi, TriggerRun } from "@/lib/triggers/api";
import { checkReason, running } from "@/lib/triggers/model";
import { useT } from "@/lib/i18n/use-t";

const REFRESH_MS = 2000;
const IDLE_REFRESH_MS = 15_000;

export function TriggerRuns({ api, id, limit = 20 }: { api: TriggersApi; id: string; limit?: number }) {
  const t = useT();
  const text = useTriggerText();
  const [runs, setRuns] = useState<TriggerRun[] | null>(null);
  const [failed, setFailed] = useState(false);
  const busy = !runs?.length || runs.some(running);

  useEffect(() => {
    let gone = false;
    const load = () =>
      api.runs(id, limit).then(
        (items) => !gone && (setRuns(items), setFailed(false)),
        () => !gone && setFailed(true),
      );
    void load();
    // Quick while something is going on, slow otherwise: events arrive on their own.
    const timer = setInterval(() => document.visibilityState === "visible" && void load(), busy ? REFRESH_MS : IDLE_REFRESH_MS);
    return () => {
      gone = true;
      clearInterval(timer);
    };
  }, [api, id, limit, busy]);

  if (runs === null) return <p className="text-xs text-muted-foreground">{failed ? t("triggers.runs.error") : t("schedulesPage.runs_loading")}</p>;
  if (!runs.length) return <p className="text-xs text-muted-foreground">{t("triggers.runs.empty")}</p>;
  return (
    <ul className="max-h-72 space-y-1.5 overflow-y-auto" aria-live="polite">
      {runs.map((run) => {
        const why = checkReason(run) || text.why(run) || run.error || "";
        return (
          <li key={run.id} className="flex flex-wrap items-start justify-between gap-2 rounded-xl border border-border bg-card p-2.5 text-xs">
            <div className="min-w-0 flex-1">
              <p className="flex flex-wrap items-center gap-2">
                <span className="font-semibold">{text.outcome(run)}</span>
                {run.test ? <Badge>{t("triggers.runs.test")}</Badge> : null}
                <span className="text-muted-foreground">{run.started_at ? new Date(run.started_at).toLocaleString() : ""}</span>
              </p>
              {why ? <p className="mt-1 break-words text-muted-foreground">{why}</p> : null}
              {(run.look_count ?? 0) > 1 ? <p className="mt-1 text-muted-foreground">{t("triggers.runs.looks", { count: String(run.look_count) })}</p> : null}
              {run.merged_count ? <p className="mt-1 text-muted-foreground">{t("triggers.runs.merged", { count: String(run.merged_count) })}</p> : null}
            </div>
            {run.conversation_id ? (
              <Link href={`/c/${run.conversation_id}`} className="focus-ring shrink-0 rounded-lg border border-border px-2.5 py-1 font-semibold hover:bg-secondary">
                {t("schedulesPage.open_run_chat")}
              </Link>
            ) : null}
          </li>
        );
      })}
    </ul>
  );
}
