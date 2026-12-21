"use client";

/**
 * "Ports" tab of the agent editor: which company devices this agent can reach,
 * and under which name (`device_look("door", …)`). An agent sees only the
 * devices wired here; users still need a rule that allows the device.
 *
 * Backend: `/admin/devices/ports/{agent}` (needs the `devices` permission).
 */

import { useCallback, useEffect, useState } from "react";
import { Loader2, Trash2 } from "lucide-react";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";
import { ghostBtn, inputCls, solidBtn } from "@/components/ui/classes";
import { CONSENT_POLICIES, adminCall, errorText, k, type DeviceNode, type Port } from "@/components/devices/shared";

export function AgentPortsSection({ slug, persisted, readOnly }: { slug: string; persisted: boolean; readOnly: boolean }) {
  const t = useT();
  const [ports, setPorts] = useState<Port[] | null>(null);
  const [nodes, setNodes] = useState<DeviceNode[]>([]);
  const [error, setError] = useState("");
  const [name, setName] = useState("");
  const [device, setDevice] = useState("");
  const [policy, setPolicy] = useState("");

  const [version, setVersion] = useState(0);
  const reload = useCallback(() => setVersion((n) => n + 1), []);
  const base = `/admin/devices/ports/${encodeURIComponent(slug)}`;

  useEffect(() => {
    if (!persisted) return;
    let cancelled = false;
    Promise.all([adminCall<{ items: Port[] }>(base), adminCall<{ items: DeviceNode[] }>("/admin/devices")]).then(([p, d]) => {
      if (cancelled) return;
      // Without the permission the API refuses: say so instead of an empty list.
      if (!("data" in p)) return setError(errorText(t, p));
      setPorts(p.data.items);
      if ("data" in d) setNodes(d.data.items);
    });
    return () => {
      cancelled = true;
    };
    // `t` changes identity on every render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [base, persisted, version]);

  const change = async (port: string, method: "PUT" | "DELETE", body?: unknown) => {
    const out = await adminCall(`${base}/${encodeURIComponent(port)}`, method, body);
    if (!("data" in out)) return setError(errorText(t, out));
    setError("");
    setName("");
    setDevice("");
    reload();
  };

  if (!persisted) return <p className="text-sm text-muted-foreground">{t(`${k}.ports.save_first`)}</p>;

  const choices = nodes.flatMap((node) =>
    (node.children ?? []).filter((c) => c.approval_state === "approved").map((c) => ({ id: c.id, label: `${c.name} (${node.name})` })),
  );

  return (
    <div className="space-y-4">
      <p className="max-w-[62ch] text-sm text-muted-foreground">{t(`${k}.ports.hint`)}</p>
      {error && <p className="text-sm text-destructive">{error}</p>}
      {ports === null && !error && <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" aria-label={t(`${k}.loading`)} />}
      {ports?.length === 0 && <p className="text-sm text-muted-foreground">{t(`${k}.ports.empty`)}</p>}
      <ul className="divide-y divide-border/60">
        {ports?.map((p) => (
          <li key={p.port} className="flex flex-wrap items-center gap-3 py-2">
            <code className="rounded-lg bg-secondary px-2 py-1 font-mono text-[13px]">{p.port}</code>
            <span className="min-w-0 flex-1 truncate text-sm">
              {p.device_name} <span className="text-muted-foreground">· {[p.node_name, p.location].filter(Boolean).join(" · ")}</span>
            </span>
            {p.consent_policy && <span className="text-xs text-muted-foreground">{t(`${k}.consent.${p.consent_policy}`)}</span>}
            {!readOnly && (
              <button type="button" className={cn(ghostBtn, "hover:text-destructive")} onClick={() => void change(p.port, "DELETE")} aria-label={t(`${k}.ports.remove`, { port: p.port })}>
                <Trash2 className="h-4 w-4" aria-hidden />
              </button>
            )}
          </li>
        ))}
      </ul>
      {!readOnly && ports !== null && (
        <form
          className="grid gap-3 @2xl:grid-cols-[1fr_1.5fr_1.5fr_auto] @2xl:items-end"
          onSubmit={(e) => {
            e.preventDefault();
            if (name.trim() && device) void change(name.trim(), "PUT", { device_id: device, consent_policy: policy || null });
          }}
        >
          <label className="block text-sm font-medium">
            {t(`${k}.ports.name`)}
            <input className={cn(inputCls, "mt-1.5")} value={name} onChange={(e) => setName(e.target.value)} maxLength={64} />
          </label>
          <label className="block text-sm font-medium">
            {t(`${k}.ports.device`)}
            <select className={cn(inputCls, "mt-1.5")} value={device} onChange={(e) => setDevice(e.target.value)}>
              <option value="">{t(`${k}.ports.choose`)}</option>
              {choices.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.label}
                </option>
              ))}
            </select>
          </label>
          <label className="block text-sm font-medium">
            {t(`${k}.consent.label`)}
            <select className={cn(inputCls, "mt-1.5")} value={policy} onChange={(e) => setPolicy(e.target.value)}>
              <option value="">{t(`${k}.ports.device_policy`)}</option>
              {CONSENT_POLICIES.map((p) => (
                <option key={p} value={p}>
                  {t(`${k}.consent.${p}`)}
                </option>
              ))}
            </select>
          </label>
          <button type="submit" className={cn(solidBtn, "justify-center")} disabled={!name.trim() || !device}>
            {t(`${k}.ports.connect`)}
          </button>
        </form>
      )}
    </div>
  );
}
