"use client";

/**
 * The triggers of the Automazioni page: the list with the agents and ports they
 * refer to, refreshed while the page is visible, and what is open on screen.
 */

import { useCallback, useEffect, useMemo, useState } from "react";

import { baseUserHeaders } from "@/lib/api/aion";
import { apiBase } from "@/lib/config";
import { createTriggersApi, TriggerError, type Trigger, type TriggerAgent, type TriggerInput } from "@/lib/triggers/api";
import { useTriggerText } from "@/components/triggers/text";
import { useT } from "@/lib/i18n/use-t";

const REFRESH_MS = 15_000;

export function useTriggers(userId: string, token: string | null, enabled: boolean) {
  const t = useT();
  const { problem } = useTriggerText();
  const api = useMemo(() => createTriggersApi({ base: apiBase(), headers: baseUserHeaders(userId, token) }), [userId, token]);
  const [items, setItems] = useState<Trigger[]>([]);
  const [agents, setAgents] = useState<TriggerAgent[]>([]);
  const [error, setError] = useState<string | null>(null);
  /** A backend without triggers. */
  const [unavailable, setUnavailable] = useState(false);
  const [busy, setBusy] = useState(false);
  /** `undefined`: closed; `null`: a new one. */
  const [editing, setEditing] = useState<Trigger | null | undefined>(undefined);
  /** What the AI wrote for a new one. */
  const [seed, setSeed] = useState<TriggerInput | undefined>(undefined);
  const [deleting, setDeleting] = useState<Trigger | null>(null);

  const load = useCallback(async () => {
    if (!userId || !enabled) return;
    try {
      // Without the `devices` feature the ports are refused; the rules are still listed, to stop them.
      const [list, ports] = await Promise.all([api.list(), api.ports().catch((): TriggerAgent[] => [])]);
      setItems(list);
      setAgents(ports);
      setError(null);
      setUnavailable(false);
    } catch (e) {
      if (e instanceof TriggerError && e.status === 404) setUnavailable(true);
      else setError(t("triggers.load_error"));
    }
  }, [api, userId, enabled, t]);

  useEffect(() => {
    if (!enabled) return;
    const first = setTimeout(() => void load(), 0);
    const timer = setInterval(() => document.visibilityState === "visible" && void load(), REFRESH_MS);
    return () => {
      clearTimeout(first);
      clearInterval(timer);
    };
  }, [load, enabled]);

  /** One action on a trigger, then the list again. */
  const run = useCallback(
    async (action: () => Promise<unknown>) => {
      setBusy(true);
      let failure: string | null = null;
      try {
        await action();
      } catch (e) {
        failure = problem(e);
      }
      await load();
      if (failure) setError(failure);
      setBusy(false);
    },
    [load, problem],
  );

  return {
    api,
    items: enabled ? items : [],
    agents,
    agentName: (slug: string) => agents.find((a) => a.slug === slug)?.name ?? slug,
    error,
    unavailable,
    busy,
    run,
    editing,
    seed,
    deleting,
    create: () => {
      setSeed(undefined);
      setEditing(null);
    },
    createFrom: (draft: TriggerInput) => {
      setSeed(draft);
      setEditing(null);
    },
    edit: (trigger: Trigger) => setEditing(trigger),
    close: () => {
      setEditing(undefined);
      void load();
    },
    askDelete: setDeleting,
    remove: async () => {
      if (!deleting) return;
      await run(() => api.remove(deleting.id));
      setDeleting(null);
    },
  };
}
