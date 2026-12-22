"use client";

/**
 * "Devices" page (route `/devices`): the agents that can use the person's phone
 * with a one-step connection, the paired devices (per-part controls and manual
 * connections under "Advanced") and what they reported.
 *
 * Gated by the `devices` chat feature. Unlike the other features this one is
 * shown only when `/auth/me` lists it: a backend without it has no such API.
 * The list is refreshed while the page is visible, for the online state and for
 * devices that have just paired.
 */

import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Loader2, Plus, Smartphone } from "lucide-react";

import { Advanced } from "@/components/devices/Advanced";
import { AgentsSection } from "@/components/devices/AgentsSection";
import { ChildDialog, type ChildForm } from "@/components/devices/ChildDialog";
import { ConnectDialog } from "@/components/devices/ConnectDialog";
import { DeviceCard } from "@/components/devices/DeviceCard";
import { EngineChoice } from "@/components/devices/EngineChoice";
import { PairDialog } from "@/components/devices/PairDialog";
import { PortsSection } from "@/components/devices/PortsSection";
import { useDeviceNames } from "@/components/devices/shared";
import { FeatureNotEnabled } from "@/components/layout/FeatureNotEnabled";
import { ShellSectionHeader } from "@/components/layout/ShellSectionHeader";
import {
  dangerBtn,
  Dialog,
  Field,
  Group,
  inputCls,
  Note,
  outlineBtn,
  Row,
  RowList,
  solidBtn,
  Toast,
  type ToastState,
} from "@/components/settings/ui";
import { baseUserHeaders } from "@/lib/api/aion";
import { FEATURE_NOT_ALLOWED } from "@/lib/api/feature-errors";
import { useCurrentUser } from "@/lib/auth/current-user";
import { useStoredToken, useStoredUserId } from "@/lib/auth/use-stored-auth";
import { apiBase } from "@/lib/config";
import {
  createDevicesApi,
  DeviceApiError,
  type ChildDevice,
  type DeviceAgents,
  type DeviceEvent,
  type DeviceList,
  type DeviceNode,
  type DevicePort,
  type PairingCode,
} from "@/lib/devices/api";
import { bothPort, choices, connectCalls } from "@/lib/devices/mapping";
import { errorKey, eventSource, newPendingNode } from "@/lib/devices/model";
import { speechKind } from "@/lib/devices/speech";
import { cameraGrant, phoneAgents, type AgentPhone } from "@/lib/devices/setup";
import { getLocale } from "@/lib/i18n/i18n-store";
import { useT } from "@/lib/i18n/use-t";
import { useShellActions } from "@/lib/shell/shell-context";

const REFRESH_MS = 5000;

type Data = { list: DeviceList; ports: DevicePort[]; events: DeviceEvent[]; agents: DeviceAgents };
type Editing =
  | { kind: "child"; node: DeviceNode; child: ChildDevice }
  | { kind: "rename"; node: DeviceNode }
  | { kind: "revoke"; node: DeviceNode };

export function DevicesPanel() {
  const t = useT();
  const names = useDeviceNames();
  const { setHeader, setDock, setDockOpen, clearChrome } = useShellActions();
  const userId = useStoredUserId();
  const token = useStoredToken();
  const { user, loading: userLoading } = useCurrentUser();
  const [forbidden, setForbidden] = useState(false);
  const allowed = !!user?.chat_features?.includes("devices") && !forbidden;

  const api = useMemo(
    () =>
      userId ? createDevicesApi({ base: apiBase(), headers: baseUserHeaders(userId, token) }) : null,
    [userId, token],
  );

  const [data, setData] = useState<Data | null>(null);
  const [connecting, setConnecting] = useState<AgentPhone | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [toast, setToast] = useState<ToastState>(null);
  const [busy, setBusy] = useState(false);
  const [pairing, setPairing] = useState<(PairingCode & { known: ReadonlySet<string> }) | null>(null);
  const [editing, setEditing] = useState<Editing | null>(null);
  const [dialogError, setDialogError] = useState<string | null>(null);
  const [approveError, setApproveError] = useState<{ node: string; message: string } | null>(null);
  /** Answers of an older load are dropped, so they cannot undo a newer one. */
  const loadSeq = useRef(0);

  const message = useCallback(
    (error: unknown) => t(errorKey(error instanceof DeviceApiError ? error.code : "generic")),
    [t],
  );

  const load = useCallback(async () => {
    if (!api || !allowed) return;
    const seq = ++loadSeq.current;
    try {
      const list = await api.list();
      // These need the feature; the list alone also answers without it.
      const [ports, events, agents] = await Promise.all([api.listPorts(), api.listEvents(), api.listAgents()]);
      if (seq !== loadSeq.current) return;
      setData({ list, ports: ports.items, events: events.items, agents });
      setLoadError(null);
    } catch (error) {
      if (seq !== loadSeq.current) return;
      if (error instanceof DeviceApiError && error.code === FEATURE_NOT_ALLOWED) setForbidden(true);
      else setLoadError(message(error));
    }
  }, [api, allowed, message]);

  useEffect(() => {
    const first = window.setTimeout(() => void load(), 0);
    const id = window.setInterval(() => {
      if (document.visibilityState === "visible") void load();
    }, REFRESH_MS);
    return () => {
      window.clearTimeout(first);
      window.clearInterval(id);
    };
  }, [load]);

  // The new device has arrived: close the QR and point the person at it.
  const arrived = pairing && data ? newPendingNode(data.list.items, pairing.known) : null;
  if (arrived) {
    setPairing(null);
    setToast({ message: t("devicesPage.pair.arrived", { name: arrived.name }), variant: "success" });
  }

  const startPairing = useCallback(async () => {
    if (!api) return;
    setBusy(true);
    try {
      // What exists now, so that the device that pairs with this code stands out.
      const known = new Set(data?.list.items.map((n) => n.id));
      setPairing({ ...(await api.createPairingCode()), known });
    } catch (error) {
      setPairing(null);
      setToast({ message: message(error), variant: "error" });
    } finally {
      setBusy(false);
    }
  }, [api, data, message]);

  /** Runs a change, then reloads. Failures go to `onError` (default: toast). */
  const act = useCallback(
    async (change: () => Promise<unknown>, onError?: (text: string) => void): Promise<boolean> => {
      setBusy(true);
      try {
        await change();
        await load();
        return true;
      } catch (error) {
        if (onError) onError(message(error));
        else setToast({ message: message(error), variant: "error" });
        return false;
      } finally {
        setBusy(false);
      }
    },
    [load, message],
  );

  const closeEditing = () => {
    setEditing(null);
    setDialogError(null);
  };

  const canChange = !!data?.list.enabled;

  const headerAction = useMemo(
    () =>
      allowed ? (
        // Icon only on narrow screens, where a long label would hide the page title.
        <button
          type="button"
          className={solidBtn}
          onClick={() => void startPairing()}
          disabled={!canChange || busy}
          aria-label={t("devicesPage.add")}
        >
          <Plus className="h-4 w-4" aria-hidden />
          <span className="hidden sm:inline">{t("devicesPage.add")}</span>
        </button>
      ) : null,
    [allowed, canChange, busy, startPairing, t],
  );

  useLayoutEffect(() => {
    setHeader(
      <ShellSectionHeader
        title={t("devicesPage.title")}
        subtitle={t("devicesPage.subtitle")}
        icon={<Smartphone className="h-5 w-5" aria-hidden />}
        action={headerAction}
      />,
    );
    setDock(null);
    setDockOpen(false);
  }, [setHeader, setDock, setDockOpen, t, headerAction]);

  useLayoutEffect(() => () => clearChrome(), [clearChrome]);

  if (userLoading) return <Loading label={t("devicesPage.loading")} />;
  if (!allowed) return <FeatureNotEnabled />;
  if (!data || !api) {
    return loadError ? (
      <div className="settings-scope min-h-0 flex-1 p-6">
        <Note tone="error">{loadError}</Note>
      </div>
    ) : (
      <Loading label={t("devicesPage.loading")} />
    );
  }

  const nodes = data.list.items;

  return (
    <div className="settings-scope min-h-0 flex-1 overflow-y-auto text-sm text-foreground">
      <div className="mx-auto max-w-5xl space-y-6 px-4 py-6 sm:px-6 lg:px-8">
        {!data.list.enabled ? <Note tone="warn">{t("devicesPage.error.devices_disabled")}</Note> : null}
        {loadError ? <Note tone="error">{loadError}</Note> : null}

        <AgentsSection
          agents={phoneAgents(data.agents)}
          nodes={nodes}
          busy={busy}
          canChange={canChange}
          onConnect={setConnecting}
          onDisconnect={(agent, port) => void act(() => api.deletePort(agent, port))}
          onApply={({ agent }, picked) =>
            act(async () => {
              const missing: string[] = [];
              for (const { node, ...body } of connectCalls(agent.ports, picked, choices(nodes), bothPort(agent))) {
                missing.push(...(await api.connect(node, { agent: agent.slug, ...body })).missing);
              }
              if (missing.length) {
                setToast({ message: t("devicesPage.setup.map.failed", { ports: missing.join(", ") }), variant: "error" });
              }
            })
          }
          onAllowCamera={(node, child) => void act(() => api.approveChild(node, child.id, cameraGrant(child)))}
        />

        {nodes.length === 0 ? (
          <div className="rounded-3xl border border-dashed border-border bg-card/40 px-6 py-12 text-center">
            <Smartphone className="mx-auto mb-3 h-8 w-8 text-muted-foreground" aria-hidden />
            <h2 className="text-lg font-semibold">{t("devicesPage.empty_title")}</h2>
            <p className="mx-auto mt-2 max-w-md text-muted-foreground">{t("devicesPage.empty_hint")}</p>
            <button
              type="button"
              className={`${solidBtn} mt-4`}
              onClick={() => void startPairing()}
              disabled={!canChange || busy}
            >
              <Plus className="h-4 w-4" aria-hidden />
              {t("devicesPage.add")}
            </button>
          </div>
        ) : (
          nodes.map((node) => (
            <DeviceCard
              key={node.id}
              node={node}
              busy={busy}
              canChange={canChange}
              speech={
                node.children.some((c) => c.approval_state === "approved" && speechKind(c)) ? (
                  <div className="space-y-3 border-t border-border px-5 py-4 empty:hidden">
                    {node.children
                      .filter((c) => c.approval_state === "approved" && speechKind(c))
                      .map((child) => (
                        <EngineChoice key={child.id} api={api} node={node.id} child={child} disabled={!canChange} />
                      ))}
                  </div>
                ) : null
              }
              approveError={approveError?.node === node.id ? approveError.message : null}
              onApproveNode={(code) => {
                setApproveError(null);
                void act(
                  () => api.approveNode(node.id, { confirmation_code: code }),
                  (text) => setApproveError({ node: node.id, message: text }),
                );
              }}
              onRename={() => setEditing({ kind: "rename", node })}
              onRevoke={() => setEditing({ kind: "revoke", node })}
              onEditChild={(child) => setEditing({ kind: "child", node, child })}
              onDisableChild={(child) => void act(() => api.disableChild(node.id, child.id))}
            />
          ))
        )}

        {nodes.length > 0 ? (
          <Advanced className="rounded-3xl border border-border bg-card/40 [&>:not(summary)]:m-3">
            <PortsSection
              nodes={nodes}
              ports={data.ports}
              agents={data.agents.items}
              busy={busy}
              canChange={canChange}
              onConnect={(agent, port, deviceId, policy) =>
                act(() => api.setPort(agent, port, { device_id: deviceId, consent_policy: policy }))
              }
              onDisconnect={(p) => void act(() => api.deletePort(p.profile_slug, p.port))}
            />
          </Advanced>
        ) : null}

        {nodes.length > 0 ? (
          <Group title={t("devicesPage.events.title")}>
            {data.events.length === 0 ? (
              <p className="px-5 py-4 text-muted-foreground">{t("devicesPage.events.empty")}</p>
            ) : (
              <RowList>
                {data.events.map((event) => {
                  const source = eventSource(nodes, event);
                  return (
                    <Row
                      key={`${event.device_id}/${event.event_id}`}
                      label={names.event(event.name)}
                      description={source ? `${source.node} / ${source.child}` : undefined}
                    >
                      <time dateTime={event.at} className="text-xs text-muted-foreground">
                        {new Date(event.at).toLocaleString(getLocale())}
                      </time>
                    </Row>
                  );
                })}
              </RowList>
            )}
          </Group>
        ) : null}
      </div>

      {pairing ? (
        <PairDialog pairing={pairing} busy={busy} onNewCode={() => void startPairing()} onClose={() => setPairing(null)} />
      ) : null}

      {connecting ? (
        <ConnectDialog api={api} target={connecting} onClose={() => setConnecting(null)} onChanged={() => void load()} />
      ) : null}

      {editing?.kind === "child" ? (
        <ChildDialog
          key={editing.child.id}
          child={editing.child}
          busy={busy}
          error={dialogError}
          onClose={closeEditing}
          onSave={(form: ChildForm) =>
            void act(() => api.approveChild(editing.node.id, editing.child.id, form), setDialogError).then((ok) => {
              if (ok) closeEditing();
            })
          }
        />
      ) : null}

      {editing?.kind === "rename" ? (
        <RenameDialog
          node={editing.node}
          busy={busy}
          error={dialogError}
          onClose={closeEditing}
          onSave={(name, location) =>
            void act(() => api.rename(editing.node.id, { name, location }), setDialogError).then((ok) => {
              if (ok) closeEditing();
            })
          }
        />
      ) : null}

      {editing?.kind === "revoke" ? (
        <Dialog
          title={t("devicesPage.revoke.title", { name: editing.node.name })}
          description={t("devicesPage.revoke.description")}
          closeLabel={t("btn.close")}
          onClose={closeEditing}
        >
          <div className="mt-4 space-y-4">
            {dialogError ? <Note tone="error">{dialogError}</Note> : null}
            <div className="flex flex-wrap justify-end gap-2">
              <button type="button" className={outlineBtn} onClick={closeEditing}>
                {t("btn.cancel")}
              </button>
              <button
                type="button"
                className={dangerBtn}
                disabled={busy}
                onClick={() =>
                  void act(() => api.revoke(editing.node.id), setDialogError).then((ok) => {
                    if (ok) closeEditing();
                  })
                }
              >
                {t("devicesPage.revoke.action")}
              </button>
            </div>
          </div>
        </Dialog>
      ) : null}

      <Toast toast={toast} onDismiss={() => setToast(null)} dismissLabel={t("btn.close")} />
    </div>
  );
}

function Loading({ label }: { label: string }) {
  return (
    <div className="flex flex-1 items-center justify-center gap-2 p-8 text-sm text-muted-foreground" role="status">
      <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
      {label}
    </div>
  );
}

function RenameDialog({
  node,
  busy,
  error,
  onSave,
  onClose,
}: {
  node: DeviceNode;
  busy: boolean;
  error: string | null;
  onSave: (name: string, location: string) => void;
  onClose: () => void;
}) {
  const t = useT();
  const [name, setName] = useState(node.name);
  const [location, setLocation] = useState(node.location ?? "");
  return (
    <Dialog title={t("devicesPage.rename_title")} closeLabel={t("btn.close")} onClose={onClose}>
      <form
        className="mt-3 space-y-4"
        onSubmit={(e) => {
          e.preventDefault();
          onSave(name, location);
        }}
      >
        <Field label={t("devicesPage.name")}>
          <input className={inputCls} value={name} maxLength={120} onChange={(e) => setName(e.target.value)} />
        </Field>
        <Field label={t("devicesPage.location")}>
          <input className={inputCls} value={location} maxLength={120} onChange={(e) => setLocation(e.target.value)} />
        </Field>
        {error ? <Note tone="error">{error}</Note> : null}
        <div className="flex flex-wrap justify-end gap-2">
          <button type="button" className={outlineBtn} onClick={onClose}>
            {t("btn.cancel")}
          </button>
          <button type="submit" className={solidBtn} disabled={busy || !name.trim()}>
            {t("btn.save")}
          </button>
        </div>
      </form>
    </Dialog>
  );
}
