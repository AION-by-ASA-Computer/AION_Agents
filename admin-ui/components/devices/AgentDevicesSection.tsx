"use client";

/**
 * "Devices" tab of the agent editor: what the agent should be able to do, who
 * connects the device for it, what is still missing, and a test.
 *
 * An agent gets the device tools only when it has at least one port.
 * Backend: `/admin/devices/ports/{agent}` and `/admin/devices/readiness`
 * (need the `devices` permission). See `docs/devices/`.
 */

import { useCallback, useEffect, useState } from "react";
import { Camera, Loader2, Mic, Monitor, Pencil, Thermometer, Trash2, Volume2 } from "lucide-react";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";
import { ghostBtn, outlineBtn, solidBtn } from "@/components/ui/classes";
import { StatusBadge } from "@/components/service-accounts/shared";
import { PortForm } from "@/components/devices/PortForm";
import { PortTest } from "@/components/devices/PortTest";
import { PortEngine } from "@/components/devices/PortEngine";
import { Requirements } from "@/components/devices/Requirements";
import { PORT_KINDS, adminCall, errorText, k, type Call, type DeviceNode, type Port, type PortKind } from "@/components/devices/shared";

const KIND_ICONS = { camera: Camera, microphone: Mic, speaker: Volume2, display: Monitor, sensor: Thermometer } as const;
const STATUS_TONES = { ready: "success", not_connected: "warning", offline: "muted", requirements_missing: "danger" } as const;

export function AgentDevicesSection({
  slug,
  persisted,
  readOnly,
  onSaveAgent,
  onCount,
}: {
  slug: string;
  persisted: boolean;
  readOnly: boolean;
  /** Saves a new agent: ports belong to a stored one. */
  onSaveAgent: () => void;
  onCount: (count: number) => void;
}) {
  const t = useT();
  const [ports, setPorts] = useState<Port[] | null>(null);
  const [nodes, setNodes] = useState<DeviceNode[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  // What is being added or edited.
  const [editing, setEditing] = useState<{ kind: PortKind; port: Port | null } | null>(null);
  const [version, setVersion] = useState(0);
  const reload = useCallback(() => setVersion((n) => n + 1), []);
  const base = `/admin/devices/ports/${encodeURIComponent(slug)}`;

  // Presence changes while the admin pairs a device.
  useEffect(() => {
    const timer = setInterval(reload, 10_000);
    return () => clearInterval(timer);
  }, [reload]);

  useEffect(() => {
    if (!persisted) return;
    let cancelled = false;
    Promise.all([adminCall<{ items: Port[] }>(base), adminCall<{ items: DeviceNode[] }>("/admin/devices")]).then(([p, d]) => {
      if (cancelled) return;
      // Without the permission the API refuses: say so instead of an empty list.
      if (!("data" in p)) return setError(errorText(t, p));
      setPorts(p.data.items);
      onCount(p.data.items.length);
      if ("data" in d) setNodes(d.data.items);
    });
    return () => {
      cancelled = true;
    };
    // `t` and `onCount` change identity on every render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [base, persisted, version]);

  const call: Call = async <T,>(path: string, method = "POST", body?: unknown) => {
    setBusy(true);
    const out = await adminCall<T>(path, method, body);
    setBusy(false);
    reload();
    if (!("data" in out)) {
      setError(errorText(t, out));
      return null;
    }
    setError("");
    return out.data;
  };

  if (!persisted) {
    return (
      <div className="space-y-3">
        <p className="max-w-[62ch] text-sm text-muted-foreground">{t(`${k}.ports.save_first`)}</p>
        {!readOnly && (
          <button type="button" className={solidBtn} onClick={onSaveAgent}>
            {t(`${k}.ports.save_agent`)}
          </button>
        )}
      </div>
    );
  }

  return (
    <div className="shrink-0 space-y-4">
      <p className="max-w-[62ch] text-sm text-muted-foreground">{t(`${k}.ports.hint`)}</p>
      {error && <p className="text-sm text-destructive">{error}</p>}
      {ports === null && !error && <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" aria-label={t(`${k}.loading`)} />}

      {ports !== null && (
        <>
          <ul className="space-y-2">
            {ports.map((port) => {
              const Icon = KIND_ICONS[port.kind];
              const connected =
                port.provided_by === "user"
                  ? t(`${k}.ports.users_connected`, { count: port.users_connected })
                  : port.device
                    ? [port.device.name, port.device.node_name, port.device.location].filter(Boolean).join(" · ")
                    : t(`${k}.ports.nothing`);
              return (
                <li key={port.name} className="flex flex-wrap items-center gap-3 rounded-2xl border border-border px-3.5 py-3">
                  <Icon className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden />
                  <div className="min-w-0 flex-1 basis-48">
                    <p className="truncate text-sm font-medium">
                      {port.name} <span className="font-normal text-muted-foreground">· {t(`${k}.ports.ability.${port.kind}`)}</span>
                    </p>
                    <p className="truncate text-xs text-muted-foreground">
                      {t(`${k}.ports.by.${port.provided_by}`)} · {connected}
                      {port.required ? ` · ${t(`${k}.ports.required_short`)}` : ""}
                    </p>
                    {/* Wired twice on purpose or by mistake: say so either way. */}
                    {port.device && ports.some((o) => o.name !== port.name && o.device?.id === port.device?.id) && (
                      <p className="text-xs text-warning">{t(`${k}.ports.same_device`)}</p>
                    )}
                  </div>
                  <div className="ml-auto flex shrink-0 items-center gap-1">
                    <StatusBadge tone={STATUS_TONES[port.status]} label={t(`${k}.ports.status.${port.status}`)} />
                    {!readOnly && (
                      <>
                      <button type="button" className={ghostBtn} onClick={() => setEditing({ kind: port.kind, port })} aria-label={t(`${k}.ports.edit`, { port: port.name })}>
                        <Pencil className="h-4 w-4" aria-hidden />
                      </button>
                      <button
                        type="button"
                        className={cn(ghostBtn, "hover:text-destructive")}
                        disabled={busy}
                        onClick={() => void call(`${base}/${encodeURIComponent(port.name)}`, "DELETE")}
                        aria-label={t(`${k}.ports.remove`, { port: port.name })}
                      >
                        <Trash2 className="h-4 w-4" aria-hidden />
                      </button>
                      </>
                    )}
                  </div>
                  {!readOnly && (
                    <>
                      {port.provided_by === "company" && (port.status === "ready" || port.status === "requirements_missing") && (
                        <PortTest base={`${base}/${encodeURIComponent(port.name)}`} kind={port.kind} />
                      )}
                      {port.provided_by === "company" && (port.kind === "microphone" || port.kind === "speaker") && port.device && (
                        <PortEngine kind={port.kind === "speaker" ? "tts" : "stt"} nodeId={port.device.node_id} childId={port.device.id} value={port.device.speech_engine} own={port.device.own_engine} onSaved={reload} />
                      )}
                    </>
                  )}
                </li>
              );
            })}
          </ul>

          {!readOnly && !editing && (
            <div>
              <h3 className="text-sm font-semibold">{t(`${k}.ports.question`)}</h3>
              <div className="mt-2 flex flex-wrap gap-2">
                {PORT_KINDS.map((kind) => {
                  const Icon = KIND_ICONS[kind];
                  return (
                    <button key={kind} type="button" className={outlineBtn} onClick={() => setEditing({ kind, port: null })}>
                      <Icon className="h-4 w-4" aria-hidden />
                      {t(`${k}.ports.ability.${kind}`)}
                    </button>
                  );
                })}
              </div>
            </div>
          )}

          {editing && (
            <PortForm
              key={editing.port?.name ?? editing.kind}
              kind={editing.kind}
              port={editing.port}
              nodes={nodes}
              busy={busy}
              call={call}
              onClose={() => setEditing(null)}
              onSave={async (name, body) => {
                // A new port must not silently replace one with the same name.
                if (!editing.port && ports.some((p) => p.name === name.toLowerCase())) return setError(t(`${k}.ports.name_taken`));
                if (await call(`${base}/${encodeURIComponent(name)}`, "PUT", body)) setEditing(null);
              }}
            />
          )}

          {ports.length > 0 && <Requirements agent={slug} version={version} onChange={reload} />}
        </>
      )}
    </div>
  );
}
