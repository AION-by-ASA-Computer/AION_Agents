"use client";

/** One trigger in the Automazioni list: its sentence, how it last went and its history. */

import { useState } from "react";
import { ChevronDown, ChevronUp, FlaskConical, Pause, Pencil, Play, Trash2, Zap } from "lucide-react";

import { useTriggerText } from "@/components/triggers/text";
import { TriggerRuns } from "@/components/triggers/TriggerRuns";
import { Badge, outlineBtn } from "@/components/settings/ui";
import type { Trigger, TriggersApi } from "@/lib/triggers/api";
import { toDraft } from "@/lib/triggers/model";
import { useT } from "@/lib/i18n/use-t";

export function TriggerCard({
  api,
  trigger,
  agentName,
  busy,
  onTest,
  onToggle,
  onEdit,
  onDelete,
}: {
  api: TriggersApi;
  trigger: Trigger;
  agentName: string;
  busy: boolean;
  onTest: () => void;
  onToggle: () => void;
  onEdit: () => void;
  onDelete: () => void;
}) {
  const t = useT();
  const text = useTriggerText();
  const [open, setOpen] = useState(false);
  /** Bumped by "Try", so that the history is read again at once. */
  const [tried, setTried] = useState(0);
  const last = trigger.last_run;

  return (
    <article className="settings-scope flex h-fit min-w-0 flex-col gap-3 rounded-2xl border border-border bg-card p-5">
      <header className="flex items-start gap-3">
        <span className="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl border border-border bg-secondary">
          <Zap className="h-5 w-5" aria-hidden />
        </span>
        <div className="min-w-0 flex-1">
          <h3 className="break-words text-base font-bold">{trigger.name}</h3>
          <p className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
            <Badge tone={trigger.enabled ? "success" : "warning"}>{t(trigger.enabled ? "schedulesPage.badge_active" : "schedulesPage.badge_paused")}</Badge>
            {t("triggers.card.kind")}
          </p>
        </div>
      </header>
      <p className="break-words text-sm">{text.summary(toDraft(trigger), agentName)}</p>
      {!trigger.enabled && trigger.pause_reason ? (
        <p className="rounded-xl border border-warning/40 bg-warning/10 px-3 py-2 text-xs">
          {t(`triggers.card.paused_${["quota", "admin"].includes(trigger.pause_reason) ? trigger.pause_reason : "other"}`)}
        </p>
      ) : null}
      {trigger.enabled && trigger.device !== undefined && !trigger.device?.online ? (
        <p className="rounded-xl border border-warning/40 bg-warning/10 px-3 py-2 text-xs">
          {t(trigger.device ? "triggers.card.offline" : "triggers.card.no_device", { device: trigger.device?.name ?? "" })}
        </p>
      ) : null}
      <p className="text-xs text-muted-foreground">
        {last
          ? t("triggers.card.last", { outcome: text.outcome(last), when: last.started_at ? new Date(last.started_at).toLocaleString() : "" })
          : t("triggers.runs.empty")}
      </p>
      <div className="flex flex-wrap gap-2">
        <button
          type="button"
          className={outlineBtn}
          disabled={busy}
          onClick={() => {
            setOpen(true);
            setTried((n) => n + 1);
            onTest();
          }}
        >
          <FlaskConical className="h-3.5 w-3.5" aria-hidden />
          {t("triggers.try")}
        </button>
        {/* An admin's pause is lifted by an admin only. */}
        <button type="button" className={outlineBtn} disabled={busy || trigger.pause_reason === "admin"} onClick={onToggle}>
          {trigger.enabled ? <Pause className="h-3.5 w-3.5" aria-hidden /> : <Play className="h-3.5 w-3.5" aria-hidden />}
          {t(trigger.enabled ? "schedulesPage.pause" : "schedulesPage.resume")}
        </button>
        <button type="button" className={outlineBtn} disabled={busy} onClick={onEdit}>
          <Pencil className="h-3.5 w-3.5" aria-hidden />
          {t("schedulesPage.edit")}
        </button>
        <button type="button" className={outlineBtn} disabled={busy} onClick={onDelete}>
          <Trash2 className="h-3.5 w-3.5" aria-hidden />
          {t("schedulesPage.delete")}
        </button>
      </div>
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
        className="focus-ring inline-flex items-center gap-1 self-start rounded-lg text-xs font-semibold text-muted-foreground hover:text-foreground"
      >
        {open ? <ChevronUp className="h-3.5 w-3.5" aria-hidden /> : <ChevronDown className="h-3.5 w-3.5" aria-hidden />}
        {t("triggers.card.history")}
      </button>
      {open ? <TriggerRuns key={tried} api={api} id={trigger.id} /> : null}
    </article>
  );
}
