"use client";

/** Feature switch and tenant settings of the Devices page. */

import { useEffect, useState } from "react";
import { apiBase } from "@/lib/api";
import { apiFetch } from "@/lib/api/headers";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";
import { inputCls, outlineBtn } from "@/components/ui/classes";
import { Switch } from "@/components/settings/ui";
import { PORT_KINDS, k, type Call, type DeviceNode, type Settings } from "@/components/devices/shared";

/** Feature switch and tenant settings; fields are saved together. */
export function SettingsCard({
  settings,
  nodes,
  busy,
  t,
  call,
}: {
  settings: Settings;
  nodes: DeviceNode[];
  busy: boolean;
  t: ReturnType<typeof useT>;
  call: Call;
}) {
  // Only an approved company node can relay phones.
  const relays = nodes.filter((n) => !n.owner && !n.private && n.approval_state === "approved" && n.class !== "phone");
  // `null` = untouched: the form then follows what the server says.
  const [draft, setDraft] = useState<Partial<Settings> | null>(null);
  const [providers, setProviders] = useState<{ slug: string; display_name: string }[]>([]);
  const v = { ...settings, ...draft };
  const set = (patch: Partial<Settings>) => setDraft((d) => ({ ...d, ...patch }));

  useEffect(() => {
    let cancelled = false;
    apiFetch(`${apiBase()}/v1/llm-providers`)
      .then(async (res) => {
        const body = res.ok ? await res.json() : [];
        if (!cancelled) setProviders(Array.isArray(body) ? body : (body.items ?? []));
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, []);

  const number = (key: "media_retention_hours" | "events_retention_days" | "max_devices_per_user", max: number) => (
    <label className="block text-sm font-medium">
      {t(`${k}.settings.${key}`)}
      <input type="number" min={1} max={max} className={cn(inputCls, "mt-1.5")} value={v[key]} onChange={(e) => set({ [key]: Number(e.target.value) })} />
    </label>
  );

  return (
    <section className="mt-6 rounded-2xl border border-border bg-card p-4">
      <div className="flex flex-wrap items-center gap-3">
        <div className="min-w-0 flex-1">
          <h2 className="text-base font-semibold">{t(`${k}.settings.title`)}</h2>
          <p className="text-sm text-muted-foreground">{t(`${k}.settings.hint`)}</p>
        </div>
        <label className="flex items-center gap-2 text-sm text-muted-foreground">
          {t(`${k}.settings.enabled`)}
          <Switch
            checked={settings.enabled}
            disabled={busy || settings.force_disabled}
            onChange={(on: boolean) => void call("/admin/device-settings", "PUT", { enabled: on }, "saved")}
            label={t(`${k}.settings.enabled`)}
          />
        </label>
      </div>
      {settings.force_disabled && <p className="mt-2 text-sm text-destructive">{t(`${k}.settings.force_disabled`)}</p>}

      <form
        className="mt-4 space-y-4"
        onSubmit={async (e) => {
          e.preventDefault();
          if (!draft) return;
          const out = await call("/admin/device-settings", "PUT", draft, "saved");
          if (out) setDraft(null);
        }}
      >
        <div className="grid gap-4 sm:grid-cols-2">
          <label className="block text-sm font-medium">
            {t(`${k}.settings.public_api_url`)}
            <input
              className={cn(inputCls, "mt-1.5")}
              value={v.public_api_url ?? ""}
              placeholder={settings.effective_public_api_url ?? "https://aion.example.com/api"}
              inputMode="url"
              onChange={(e) => set({ public_api_url: e.target.value })}
            />
            <span className="mt-1 block text-xs font-normal text-muted-foreground">{t(`${k}.settings.public_api_url_hint`)}</span>
          </label>
          <label className="block text-sm font-medium">
            {t(`${k}.settings.vision`)}
            <select className={cn(inputCls, "mt-1.5")} value={v.vision_provider_slug ?? ""} onChange={(e) => set({ vision_provider_slug: e.target.value })}>
              <option value="">{t(`${k}.settings.vision_default`)}</option>
              {providers.map((p) => (
                <option key={p.slug} value={p.slug}>
                  {p.display_name}
                </option>
              ))}
            </select>
            <span className="mt-1 block text-xs font-normal text-muted-foreground">{t(`${k}.settings.vision_hint`)}</span>
          </label>
        </div>
        <label className="block text-sm font-medium">
          {t(`${k}.settings.phone_node`)}
          <select className={cn(inputCls, "mt-1.5")} value={v.phone_node_id ?? ""} onChange={(e) => set({ phone_node_id: e.target.value })}>
            <option value="">{t(`${k}.settings.phone_node_none`)}</option>
            {relays.map((n) => (
              <option key={n.id} value={n.id}>
                {n.name ?? n.id}
              </option>
            ))}
          </select>
          <span className="mt-1 block text-xs font-normal text-muted-foreground">{t(`${k}.settings.phone_node_hint`)}</span>
        </label>
        <div className="grid gap-4 sm:grid-cols-3">
          {number("media_retention_hours", 720)}
          {number("events_retention_days", 365)}
          {number("max_devices_per_user", 50)}
        </div>
        <fieldset>
          <legend className="text-sm font-medium">{t(`${k}.settings.personal_kinds`)}</legend>
          <div className="mt-1.5 flex flex-wrap gap-x-4 gap-y-1.5">
            {PORT_KINDS.map((kind) => (
              <label key={kind} className="flex items-center gap-2 text-sm">
                <input
                  type="checkbox"
                  checked={v.personal_kinds.includes(kind)}
                  onChange={(e) =>
                    set({ personal_kinds: e.target.checked ? [...v.personal_kinds, kind] : v.personal_kinds.filter((x) => x !== kind) })
                  }
                />
                {t(`${k}.kind.${kind}`)}
              </label>
            ))}
          </div>
          <p className="mt-1 text-xs text-muted-foreground">
            {t(`${k}.settings.personal_kinds_${v.personal_kinds.length ? "hint" : "none"}`)}
          </p>
        </fieldset>
        <div className="flex justify-end">
          <button type="submit" className={outlineBtn} disabled={!draft || busy}>
            {t(`${k}.settings.save`)}
          </button>
        </div>
      </form>
    </section>
  );
}
