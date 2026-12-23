"use client";

/**
 * In the chat of an agent that has something for the person's phone and nothing
 * connected yet: "This agent can use your phone". Dismissible per agent. Renders
 * nothing without the `devices` chat feature or against a server without it.
 */

import { useCallback, useEffect, useMemo, useState } from "react";
import { Smartphone, X } from "lucide-react";

import { ConnectDialog } from "@/components/devices/ConnectDialog";
import { baseUserHeaders } from "@/lib/api/aion";
import { useCurrentUser } from "@/lib/auth/current-user";
import { useStoredToken, useStoredUserId } from "@/lib/auth/use-stored-auth";
import { apiBase } from "@/lib/config";
import { createDevicesApi } from "@/lib/devices/api";
import { agentPhone, unavailableKey, type AgentPhone } from "@/lib/devices/setup";
import { useT } from "@/lib/i18n/use-t";

const dismissKey = (user: string, agent: string) => `aion_phone_banner_dismissed:${user}:${agent}`;

export function AgentPhoneBanner({ agentSlug }: { agentSlug: string }) {
  const t = useT();
  const userId = useStoredUserId();
  const token = useStoredToken();
  const { user } = useCurrentUser();
  const enabled = !!user?.chat_features?.includes("devices");
  const api = useMemo(
    () => (userId ? createDevicesApi({ base: apiBase(), headers: baseUserHeaders(userId, token) }) : null),
    [userId, token],
  );
  const [found, setFound] = useState<AgentPhone | null>(null);
  const [open, setOpen] = useState<AgentPhone | null>(null);
  const [dismissed, setDismissed] = useState<string | null>(null);

  const load = useCallback(async () => {
    if (!api || !enabled || !agentSlug) return setFound(null);
    try {
      const list = await api.listAgents();
      const agent = list.items.find((a) => a.slug === agentSlug);
      setFound(agent ? agentPhone(agent, list.personal_kinds) : null);
    } catch {
      setFound(null);
    }
  }, [api, enabled, agentSlug]);

  useEffect(() => {
    const first = window.setTimeout(() => void load(), 0);
    return () => window.clearTimeout(first);
  }, [load]);

  const key = dismissKey(userId ?? "", agentSlug);
  // Read while rendering: only reached after a load, so never during server rendering.
  const hidden = !found || found.agent.slug !== agentSlug || dismissed === key || localStorage.getItem(key) === "1";
  // Offered until something is connected; a kind that cannot work yet is only explained.
  const offer = !!found && found.wanted.length > 0 && found.connected.length === 0;
  const blocked = !!found && found.unavailable.length > 0 && found.connected.length === 0;

  return (
    <>
      {!hidden && (offer || blocked) ? (
        <div className="mb-3 flex items-center gap-3 rounded-2xl border border-border bg-card px-3 py-2.5 text-sm">
          <Smartphone className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden />
          {/* Text and button wrap among themselves, so the close button stays put on a narrow screen. */}
          <div className="flex min-w-0 flex-1 flex-wrap items-center gap-x-3 gap-y-2">
            <p className="min-w-0 flex-1 basis-48">
              {offer ? <span className="font-medium">{t("devicesPage.setup.banner")}</span> : null}
              {found.unavailable.map((kind) => (
                <span key={kind} className="block text-muted-foreground">
                  {t(unavailableKey(kind))}
                </span>
              ))}
            </p>
            {offer ? (
              <button
                type="button"
                className="focus-ring inline-flex h-9 cursor-pointer items-center rounded-xl bg-foreground px-3.5 text-sm font-semibold text-background"
                onClick={() => setOpen(found)}
              >
                {t("devicesPage.setup.connect")}
              </button>
            ) : null}
          </div>
          <button
            type="button"
            aria-label={t("devicesPage.setup.dismiss")}
            className="focus-ring inline-flex size-8 shrink-0 cursor-pointer items-center justify-center rounded-lg text-muted-foreground hover:bg-secondary"
            onClick={() => {
              localStorage.setItem(key, "1");
              setDismissed(key);
            }}
          >
            <X className="h-4 w-4" aria-hidden />
          </button>
        </div>
      ) : null}
      {/* Outside the banner: it stays open when the connection makes the banner go. */}
      {open && api ? (
        <ConnectDialog api={api} target={open} onClose={() => setOpen(null)} onChanged={() => void load()} />
      ) : null}
    </>
  );
}
