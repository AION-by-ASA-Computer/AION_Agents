"use client";

/**
 * Admin → Devices: the automations people built on device events.
 *
 * Read only, plus pause and resume: who, which agent and port, what starts it
 * and how often it ran in the last 24 hours. Names, instructions and answers
 * are never sent to admins. Backend: `/admin/device-triggers`.
 */

import { useEffect, useState } from "react";
import { adminCall, k, type Call } from "@/components/devices/shared";
import { ghostBtn } from "@/components/ui/classes";

type Row = {
  id: string;
  owner: string;
  agent_slug: string;
  port: string;
  /** Any of them starts it. */
  kinds: string[];
  enabled: boolean;
  pause_reason: string | null;
  counts_24h: Record<string, number>;
};

export function TriggersList({ version, busy, t, call }: { version: number; busy: boolean; t: (key: string, vars?: Record<string, string | number>) => string; call: Call }) {
  const [rows, setRows] = useState<Row[]>([]);

  useEffect(() => {
    let cancelled = false;
    adminCall<{ items: Row[] }>("/admin/device-triggers")
      .then((out) => {
        if (!cancelled && "data" in out) setRows(out.data.items);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [version]);

  if (rows.length === 0) return null;
  const x = `${k}.triggers`;
  const state = (row: Row) => (row.pause_reason ? t(`${x}.paused_${row.pause_reason}`) : row.enabled ? t(`${x}.on`) : t(`${x}.off`));

  return (
    <section className="mt-8">
      <h2 className="text-lg font-semibold">{t(`${x}.title`)}</h2>
      <p className="mt-1 max-w-[62ch] text-sm text-muted-foreground">{t(`${x}.hint`)}</p>
      <div className="mt-3 overflow-x-auto rounded-2xl border border-border">
        <table className="w-full text-left text-sm">
          <thead className="text-xs text-muted-foreground">
            <tr>
              {["owner", "agent", "port", "kind", "runs", "state"].map((column) => (
                <th key={column} className="px-3 py-2 font-medium">
                  {t(`${x}.${column}`)}
                </th>
              ))}
              <th className="px-3 py-2" />
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.id} className="border-t border-border">
                <td className="px-3 py-2">{row.owner}</td>
                <td className="px-3 py-2">{row.agent_slug}</td>
                <td className="px-3 py-2">{row.port}</td>
                <td className="px-3 py-2">{row.kinds.map((kind) => t(`${x}.kinds.${kind}`)).join(", ")}</td>
                <td className="px-3 py-2 tabular-nums">
                  {t(`${x}.runs_value`, { ran: row.counts_24h.ran ?? 0, total: Object.values(row.counts_24h).reduce((a, b) => a + b, 0) })}
                </td>
                <td className="px-3 py-2">{state(row)}</td>
                <td className="px-3 py-2 text-right">
                  {row.pause_reason === "admin" ? (
                    <button type="button" className={ghostBtn} disabled={busy} onClick={() => void call(`/admin/device-triggers/${row.id}/resume`, "POST", undefined, "trigger_resumed")}>
                      {t(`${x}.resume`)}
                    </button>
                  ) : (
                    <button type="button" className={ghostBtn} disabled={busy} onClick={() => void call(`/admin/device-triggers/${row.id}/pause`, "POST", undefined, "trigger_paused")}>
                      {t(`${x}.pause`)}
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
