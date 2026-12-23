"use client";

/**
 * "Devices" tab of a private agent: what of the person's own devices this agent
 * can use (its ports). Each change is saved at once, apart from the rest of the
 * profile. Connecting an actual phone happens in the chat or on the Devices page.
 */

import { useCallback, useEffect, useMemo, useState } from "react";
import { Loader2, Plus, Trash2 } from "lucide-react";

import { createDevicesApi, DeviceApiError, type DeviceAgent, type DeviceKind } from "@/lib/devices/api";
import { errorKey, normalizePortName, PORT_NAME_MAX } from "@/lib/devices/model";
import { PHONE_KINDS } from "@/lib/devices/setup";
import { baseUserHeaders } from "@/lib/api/aion";
import { apiBase } from "@/lib/config";
import { useT } from "@/lib/i18n/use-t";
import { fieldCls, primaryBtn, secondaryBtn } from "./ModalShell";

export function MyProfileDevicesSection({ slug, userId, token }: { slug: string; userId: string; token: string | null }) {
  const t = useT();
  const api = useMemo(
    () => createDevicesApi({ base: apiBase(), headers: baseUserHeaders(userId, token) }),
    [userId, token],
  );
  const [ports, setPorts] = useState<DeviceAgent["ports"] | null>(null);
  const [allowed, setAllowed] = useState<readonly DeviceKind[]>(PHONE_KINDS);
  const [kind, setKind] = useState<DeviceKind>("camera");
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const fail = useCallback(
    (cause: unknown) => setError(t(errorKey(cause instanceof DeviceApiError ? cause.code : "generic"))),
    [t],
  );

  const load = useCallback(async () => {
    try {
      const list = await api.listAgents();
      setPorts(list.items.find((a) => a.slug === slug)?.ports ?? []);
      setAllowed(PHONE_KINDS.filter((k) => list.personal_kinds.includes(k)));
    } catch (cause) {
      fail(cause);
    }
  }, [api, slug, fail]);

  useEffect(() => {
    const first = window.setTimeout(() => void load(), 0);
    return () => window.clearTimeout(first);
  }, [load]);

  const change = async (work: () => Promise<unknown>) => {
    setBusy(true);
    setError(null);
    try {
      await work();
      await load();
    } catch (cause) {
      fail(cause);
    } finally {
      setBusy(false);
    }
  };

  const chosen = allowed.includes(kind) ? kind : (allowed[0] ?? kind);
  // The name is what the agent calls it; the translated kind is a sensible default.
  const wanted = normalizePortName(name || t(`devicesPage.setup.kind.${chosen}`));
  const taken = !!ports?.some((p) => p.name === wanted);

  return (
    <div className="space-y-4 text-sm">
      <p className="text-xs text-muted-foreground">{t("devicesPage.setup.private_hint")}</p>
      {ports === null && !error ? (
        <p role="status" className="flex items-center gap-2 text-muted-foreground">
          <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
          {t("devicesPage.loading")}
        </p>
      ) : null}

      {ports?.length ? (
        <ul className="divide-y divide-border/60 rounded-2xl border border-border/70">
          {ports.map((port) => (
            <li key={port.name} className="flex items-center gap-3 px-3 py-2">
              <span className="min-w-0 flex-1 break-words">
                {port.name}
                <span className="block text-xs text-muted-foreground">{t(`devicesPage.setup.kind.${port.kind}`)}</span>
              </span>
              <button
                type="button"
                className={secondaryBtn}
                disabled={busy}
                aria-label={`${t("devicesPage.setup.remove")}: ${port.name}`}
                onClick={() => void change(() => api.deleteAgentPort(slug, port.name))}
              >
                <Trash2 className="h-3.5 w-3.5" aria-hidden />
                {t("devicesPage.setup.remove")}
              </button>
            </li>
          ))}
        </ul>
      ) : null}

      {allowed.length === 0 ? (
        <p className="text-muted-foreground">{t("devicesPage.error.personal_devices_disabled")}</p>
      ) : (
        <div className="flex flex-col gap-2 sm:flex-row sm:items-end">
          <label className="flex flex-col gap-1 text-xs font-semibold text-muted-foreground">
            {t("devicesPage.setup.add_kind")}
            <select className={fieldCls} value={chosen} onChange={(e) => setKind(e.target.value as DeviceKind)}>
              {allowed.map((k) => (
                <option key={k} value={k}>
                  {t(`devicesPage.setup.kind.${k}`)}
                </option>
              ))}
            </select>
          </label>
          <label className="flex min-w-0 flex-1 flex-col gap-1 text-xs font-semibold text-muted-foreground">
            {t("devicesPage.ports.name")}
            <input
              className={fieldCls}
              value={name}
              maxLength={PORT_NAME_MAX}
              placeholder={t(`devicesPage.setup.kind.${chosen}`)}
              onChange={(e) => setName(e.target.value)}
            />
          </label>
          <button
            type="button"
            className={`${primaryBtn} justify-center`}
            disabled={busy || !wanted || taken}
            onClick={() =>
              wanted &&
              void change(async () => {
                await api.setAgentPort(slug, wanted, { kind: chosen });
                setName("");
              })
            }
          >
            <Plus className="h-3.5 w-3.5" aria-hidden />
            {t("devicesPage.setup.add_port")}
          </button>
        </div>
      )}
      {error ? (
        <p role="alert" className="text-xs text-destructive">
          {error}
        </p>
      ) : null}
    </div>
  );
}
