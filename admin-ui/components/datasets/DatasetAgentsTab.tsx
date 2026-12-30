"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { Bot, Check, Loader2 } from "lucide-react";
import { apiBase } from "@/lib/api";
import { apiFetch } from "@/lib/api/headers";
import { useT } from "@/lib/i18n/use-t";
import { cn } from "@/lib/cn";
import { profileSlug, type ProfileSummary } from "@/components/profiles/useProfiles";
import { apiErrorMessage, readApiError, type Dataset } from "./types";

const k = "admin_datasets.agents";

/**
 * "Agents" tab: attaches / detaches this dataset to global agents.
 *
 * Lists global agents from `GET /admin/profiles` and reads each one's current
 * links with `GET /admin/profiles/{slug}/datasets` before replacing them via
 * PUT (the backend requires the caller to manage both the agent and dataset).
 * Anyone who can use an agent can search all datasets attached to it.
 */
export function DatasetAgentsTab({
  dataset,
  canWrite,
  show,
  onChanged,
}: {
  dataset: Dataset;
  canWrite: boolean;
  show: (message: string, variant?: "success" | "error" | "warning" | "info") => void;
  onChanged: () => void;
}) {
  const t = useT();
  const [profiles, setProfiles] = useState<ProfileSummary[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busySlug, setBusySlug] = useState<string | null>(null);

  const linked = useMemo(() => new Set(dataset.agents ?? []), [dataset.agents]);

  const loadProfiles = useCallback(async () => {
    try {
      const res = await apiFetch(`${apiBase()}/admin/profiles`);
      if (!res.ok) throw await readApiError(res);
      const data = (await res.json()) as ProfileSummary[];
      setProfiles(Array.isArray(data) ? data : []);
      setError(null);
    } catch (err) {
      setError(apiErrorMessage(t, err));
      setProfiles([]);
    }
  }, [t]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- fetch on mount
    void loadProfiles();
  }, [loadProfiles]);

  const toggle = async (profile: ProfileSummary) => {
    if (!canWrite || busySlug) return;
    const slug = profileSlug(profile);
    const currentlyLinked = linked.has(slug);
    setBusySlug(slug);
    try {
      const url = `${apiBase()}/admin/profiles/${encodeURIComponent(slug)}/datasets`;
      const getRes = await apiFetch(url);
      if (!getRes.ok) throw await readApiError(getRes);
      const current = (await getRes.json()) as { dataset_ids?: string[] };
      const ids = Array.isArray(current.dataset_ids) ? current.dataset_ids : [];
      const next = currentlyLinked ? ids.filter((id) => id !== dataset.id) : [...ids.filter((id) => id !== dataset.id), dataset.id];
      const putRes = await apiFetch(url, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ dataset_ids: next }),
      });
      if (!putRes.ok) throw await readApiError(putRes);
      show(
        t(currentlyLinked ? `${k}.detached` : `${k}.attached`, { agent: profile.name || slug }),
        "success",
      );
      onChanged();
    } catch (err) {
      show(apiErrorMessage(t, err), "error");
    } finally {
      setBusySlug(null);
    }
  };

  const visible = profiles ?? [];

  return (
    <div className="flex flex-col gap-4">
      <p className="max-w-[72ch] text-sm text-muted-foreground">{t(`${k}.hint`)}</p>
      {error && (
        <p className="rounded-xl border border-destructive/30 bg-destructive/10 px-3.5 py-2.5 text-sm text-destructive" role="alert">
          {error}
        </p>
      )}
      {profiles === null ? (
        <div className="flex items-center justify-center gap-2 py-10 text-sm text-muted-foreground" role="status">
          <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
          {t("admin_datasets.loading")}
        </div>
      ) : visible.length === 0 ? (
        <p className="rounded-2xl border border-dashed border-border px-6 py-10 text-center text-sm text-muted-foreground">
          {t(`${k}.empty`)}
        </p>
      ) : (
        <ul className="divide-y divide-border/60 overflow-hidden rounded-2xl border border-border/70 bg-card">
          {visible.map((p) => {
            const slug = profileSlug(p);
            const on = linked.has(slug);
            const manageable = p.manageable !== false;
            const disabled = !canWrite || !manageable || busySlug === slug;
            return (
              <li key={slug}>
                <label
                  className={cn(
                    "flex items-start gap-3 px-4 py-3 transition-colors",
                    disabled ? "cursor-default opacity-80" : "cursor-pointer hover:bg-secondary/40",
                  )}
                >
                  <input
                    type="checkbox"
                    checked={on}
                    disabled={disabled}
                    onChange={() => void toggle(p)}
                    className="sr-only"
                    aria-label={p.name || slug}
                  />
                  <span
                    aria-hidden
                    className={cn(
                      "mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-md border transition-colors",
                      on ? "border-foreground bg-foreground text-background" : "border-border bg-background",
                    )}
                  >
                    {busySlug === slug ? (
                      <Loader2 className="h-3 w-3 animate-spin" />
                    ) : on ? (
                      <Check className="h-3.5 w-3.5" />
                    ) : null}
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="flex items-center gap-2">
                      <Bot className="h-3.5 w-3.5 shrink-0 text-muted-foreground" aria-hidden />
                      <span className="truncate text-sm font-medium">{p.name || slug}</span>
                      <span className="font-mono text-[11px] text-muted-foreground">{slug}</span>
                    </span>
                    {p.description && (
                      <span className="mt-0.5 block line-clamp-2 text-xs text-muted-foreground">{p.description}</span>
                    )}
                    {!manageable && (
                      <span className="mt-0.5 block text-xs text-warning">{t(`${k}.not_manageable`)}</span>
                    )}
                  </span>
                  {on && (
                    <span className="shrink-0 rounded-full bg-success/12 px-2 py-0.5 text-[11px] font-medium text-success ring-1 ring-inset ring-success/25">
                      {t(`${k}.linked`)}
                    </span>
                  )}
                </label>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
