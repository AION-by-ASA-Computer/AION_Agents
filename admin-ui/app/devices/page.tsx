"use client";

/**
 * Admin page: Devices (Agents → Devices).
 *
 * Physical devices connect through a "node" (a program next to them). Here an
 * admin turns the feature on, pairs company nodes, approves them with the
 * number shown on the node, decides what each child device may do, and revokes.
 * Personal nodes are listed without any detail and can only be revoked.
 *
 * Backend: `/admin/devices*` and `/admin/device-settings`
 * (`src/api/admin_devices.py`). Who may use a company device is set in the
 * rules of users and groups. See `docs/devices/`.
 */

import { useCallback, useEffect, useState } from "react";
import { Loader2, Plus } from "lucide-react";
import { useT } from "@/lib/i18n/use-t";
import { PageToast, type ToastState } from "@/components/PageToast";
import { Dialog } from "@/components/profiles/Dialog";
import { dangerBtn, ghostBtn, solidBtn } from "@/components/ui/classes";
import { ChildDialog } from "@/components/devices/ChildDialog";
import { NodeCard } from "@/components/devices/NodeCard";
import { PairingDialog } from "@/components/devices/PairingDialog";
import { Requirements } from "@/components/devices/Requirements";
import { SettingsCard } from "@/components/devices/SettingsCard";
import { adminCall, errorText, k, type Call, type Child, type DeviceNode, type PairingCode, type Settings } from "@/components/devices/shared";

export default function DevicesPage() {
  const t = useT();
  const [settings, setSettings] = useState<Settings | null>(null);
  const [nodes, setNodes] = useState<DeviceNode[]>([]);
  const [state, setState] = useState<"loading" | "ready" | "error">("loading");
  const [toast, setToast] = useState<ToastState>(null);
  const [code, setCode] = useState<PairingCode | null>(null);
  const [revoking, setRevoking] = useState<DeviceNode | null>(null);
  const [approving, setApproving] = useState<{ node: DeviceNode; child: Child } | null>(null);
  const [busy, setBusy] = useState(false);

  // Bumping `version` reloads; a slow timer keeps presence and new nodes current.
  const [version, setVersion] = useState(0);
  const reload = useCallback(() => setVersion((n) => n + 1), []);
  useEffect(() => {
    const timer = setInterval(reload, 10_000);
    return () => clearInterval(timer);
  }, [reload]);

  useEffect(() => {
    let cancelled = false;
    Promise.all([adminCall<Settings>("/admin/device-settings"), adminCall<{ items: DeviceNode[] }>("/admin/devices")])
      .then(([s, d]) => {
        if (cancelled) return;
        if (!("data" in s) || !("data" in d)) return setState("error");
        setSettings(s.data);
        setNodes(d.data.items);
        setState("ready");
      })
      .catch(() => {
        if (!cancelled) setState("error");
      });
    return () => {
      cancelled = true;
    };
  }, [version]);

  /** Runs a mutation, toasts the outcome and reloads; null on failure. */
  const call: Call = async <T,>(path: string, method = "POST", body?: unknown, okKey?: string) => {
    setBusy(true);
    try {
      const out = await adminCall<T>(path, method, body);
      if (!("data" in out)) {
        setToast({ message: errorText(t, out), variant: "error" });
        // A refusal can change the list too (a node revoked after five wrong numbers).
        reload();
        return null;
      }
      if (okKey) setToast({ message: t(`${k}.toast.${okKey}`), variant: "success" });
      reload();
      return out.data;
    } finally {
      setBusy(false);
    }
  };

  const pair = async () => {
    const out = await call<PairingCode>("/admin/devices/pairing-codes");
    if (out) setCode(out);
  };

  return (
    <div className="mx-auto w-full max-w-5xl px-4 py-8 sm:px-6">
      <header className="flex flex-col items-start gap-4 sm:flex-row">
        <div className="min-w-0 flex-1">
          <h1 className="text-2xl font-semibold tracking-[-0.02em]">{t(`${k}.title`)}</h1>
          <p className="mt-1 max-w-[62ch] text-sm text-muted-foreground">{t(`${k}.subtitle`)}</p>
        </div>
        <button type="button" className={solidBtn} disabled={busy || !settings?.enabled || settings.force_disabled} onClick={() => void pair()}>
          <Plus className="h-4 w-4" aria-hidden />
          {t(`${k}.pair`)}
        </button>
      </header>

      {state === "loading" && <Loader2 className="mx-auto mt-8 h-5 w-5 animate-spin text-muted-foreground" aria-label={t(`${k}.loading`)} />}
      {state === "error" && <p className="mt-6 text-sm text-destructive">{t(`${k}.errors.load_failed`)}</p>}

      {state === "ready" && settings && (
        <>
          <SettingsCard settings={settings} busy={busy} t={t} call={call} />
          <Requirements version={version} onChange={reload} />
          <div className="mt-6 space-y-3">
            {nodes.length === 0 && (
              <div className="rounded-3xl border border-dashed border-border px-6 py-14 text-center">
                <h2 className="text-lg font-semibold">{t(`${k}.empty.title`)}</h2>
                <p className="mx-auto mt-1.5 max-w-[52ch] text-sm text-muted-foreground">{t(`${k}.empty.body`)}</p>
              </div>
            )}
            {nodes.map((node) => (
              <NodeCard
                key={node.id}
                node={node}
                busy={busy}
                t={t}
                call={call}
                onRevoke={() => setRevoking(node)}
                onApproveChild={(child) => setApproving({ node, child })}
              />
            ))}
          </div>
        </>
      )}

      {code && <PairingDialog code={code} t={t} onClose={() => setCode(null)} />}

      {approving && (
        <ChildDialog
          child={approving.child}
          busy={busy}
          t={t}
          onClose={() => setApproving(null)}
          onSubmit={async (body, engine) => {
            const child = `/admin/devices/${approving.node.id}/children/${approving.child.id}`;
            let out = await call(`${child}/approve`, "POST", body, "child_approved");
            // After approving: the device's own engine needs the capability granted.
            if (out && engine !== undefined) out = await call(child, "PATCH", { speech_engine: engine }, "saved");
            if (out) setApproving(null);
          }}
        />
      )}

      {revoking && (
        <Dialog title={t(`${k}.revoke.title`)} closeLabel={t(`${k}.close`)} onClose={() => setRevoking(null)}>
          <p className="text-sm text-muted-foreground">{t(`${k}.revoke.body`)}</p>
          <div className="mt-5 flex justify-end gap-2">
            <button type="button" className={ghostBtn} onClick={() => setRevoking(null)}>
              {t(`${k}.cancel`)}
            </button>
            <button
              type="button"
              className={dangerBtn}
              disabled={busy}
              onClick={async () => {
                const out = await call(`/admin/devices/${revoking.id}/revoke`, "POST", undefined, "revoked");
                if (out) setRevoking(null);
              }}
            >
              {t(`${k}.revoke.cta`)}
            </button>
          </div>
        </Dialog>
      )}

      <PageToast toast={toast} onDismiss={() => setToast(null)} />
    </div>
  );
}
