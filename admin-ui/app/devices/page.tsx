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
import { Check, Copy, Loader2, Plus, ShieldOff } from "lucide-react";
import { apiBase } from "@/lib/api";
import { apiFetch } from "@/lib/api/headers";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";
import { PageToast, type ToastState } from "@/components/PageToast";
import { Dialog } from "@/components/profiles/Dialog";
import { dangerBtn, ghostBtn, inputCls, outlineBtn, solidBtn } from "@/components/ui/classes";
import { Switch } from "@/components/settings/ui";
import { StatusBadge, formatDate } from "@/components/service-accounts/shared";
import { CONSENT_POLICIES, adminCall, errorText, k, type Child, type ConsentPolicy, type DeviceNode } from "@/components/devices/shared";

/** `GET /admin/device-settings`. */
interface Settings {
  enabled: boolean;
  public_api_url: string | null;
  vision_provider_slug: string | null;
  media_retention_hours: number;
  events_retention_days: number;
  max_devices_per_user: number;
  effective_public_api_url: string | null;
  force_disabled: boolean;
  max_connections: number;
}

/** Pairing code, shown once. */
interface PairingCode {
  code: string;
  pair_url: string;
  expires_at: string;
}

type Call = <T>(path: string, method?: string, body?: unknown, okKey?: string) => Promise<T | null>;

const stateTone = { approved: "success", pending: "warning", disabled: "muted", revoked: "danger" } as const;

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
      <header className="flex flex-wrap items-start gap-4">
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

      {code && <CodeDialog code={code} t={t} onClose={() => setCode(null)} />}

      {approving && (
        <ChildDialog
          child={approving.child}
          busy={busy}
          t={t}
          onClose={() => setApproving(null)}
          onSubmit={async (body) => {
            const out = await call(`/admin/devices/${approving.node.id}/children/${approving.child.id}/approve`, "POST", body, "child_approved");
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

/** Feature switch and tenant settings; fields are saved together. */
function SettingsCard({ settings, busy, t, call }: { settings: Settings; busy: boolean; t: ReturnType<typeof useT>; call: Call }) {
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
        <div className="grid gap-4 sm:grid-cols-3">
          {number("media_retention_hours", 720)}
          {number("events_retention_days", 365)}
          {number("max_devices_per_user", 50)}
        </div>
        <div className="flex justify-end">
          <button type="submit" className={outlineBtn} disabled={!draft || busy}>
            {t(`${k}.settings.save`)}
          </button>
        </div>
      </form>
    </section>
  );
}

/**
 * Approval of a pending node: the admin types the number read on the device.
 * The API never returns it, so approving proves someone looked at the device.
 */
function PendingApproval({ node, busy, t, call }: { node: DeviceNode; busy: boolean; t: ReturnType<typeof useT>; call: Call }) {
  const [number, setNumber] = useState("");
  return (
    <form
      className="mt-3 flex flex-wrap items-end gap-3 rounded-xl border border-border bg-background px-3.5 py-3"
      onSubmit={async (e) => {
        e.preventDefault();
        const out = await call(`/admin/devices/${node.id}/approve`, "POST", { confirmation_code: number }, "approved");
        if (!out) setNumber("");
      }}
    >
      <p className="min-w-0 basis-full text-sm text-muted-foreground">{t(`${k}.approve_hint`)}</p>
      <label className="block text-sm font-medium">
        {t(`${k}.code_label`)}
        <input
          className={cn(inputCls, "mt-1.5 block w-40 font-mono text-lg tracking-[0.2em]")}
          value={number}
          inputMode="numeric"
          autoComplete="off"
          maxLength={6}
          onChange={(e) => setNumber(e.target.value.replace(/\D/g, ""))}
        />
      </label>
      <button type="submit" className={solidBtn} disabled={busy || number.length !== 6}>
        <Check className="h-4 w-4" aria-hidden />
        {t(`${k}.approve`)}
      </button>
    </form>
  );
}

/** One node with its approval step and its child devices. */
function NodeCard({
  node,
  busy,
  t,
  call,
  onRevoke,
  onApproveChild,
}: {
  node: DeviceNode;
  busy: boolean;
  t: ReturnType<typeof useT>;
  call: Call;
  onRevoke: () => void;
  onApproveChild: (child: Child) => void;
}) {
  return (
    <article className="rounded-2xl border border-border bg-card p-4">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="min-w-0 truncate text-base font-semibold">{node.private ? t(`${k}.personal`, { owner: node.owner ?? "—" }) : node.name}</h2>
        <StatusBadge tone={stateTone[node.approval_state]} label={t(`${k}.state.${node.approval_state}`)} />
        <StatusBadge tone={node.online ? "success" : "muted"} label={t(`${k}.${node.online ? "online" : "offline"}`)} />
        <span className="ml-auto text-xs text-muted-foreground">
          {[node.class, node.platform, node.location].filter(Boolean).join(" · ")}
          {node.last_seen_at ? ` · ${t(`${k}.last_seen`, { when: formatDate(node.last_seen_at) })}` : ""}
        </span>
      </div>
      {node.private && <p className="mt-1 text-sm text-muted-foreground">{t(`${k}.personal_hint`, { count: node.children_count })}</p>}

      {!node.private && node.approval_state === "pending" && <PendingApproval node={node} busy={busy} t={t} call={call} />}

      <ul className="mt-3 divide-y divide-border/60">
        {node.children?.map((child) => (
          <li key={child.id} className="flex flex-wrap items-center gap-2 py-2">
            <div className="min-w-0 flex-1">
              <p className="truncate text-sm font-medium">
                {child.name} <span className="font-normal text-muted-foreground">· {child.class}</span>
              </p>
              <p className="truncate text-xs text-muted-foreground">
                {child.approval_state === "approved"
                  ? [...child.granted_capabilities, ...child.granted_events].join(", ") || t(`${k}.nothing_granted`)
                  : [child.location, child.key].filter(Boolean).join(" · ")}
              </p>
            </div>
            <StatusBadge tone={stateTone[child.approval_state]} label={t(`${k}.state.${child.approval_state}`)} />
            <button type="button" className={outlineBtn} disabled={busy || node.approval_state !== "approved"} onClick={() => onApproveChild(child)}>
              {t(`${k}.child.${child.approval_state === "approved" ? "edit" : "approve"}`)}
            </button>
            {child.approval_state === "approved" && (
              <button
                type="button"
                className={ghostBtn}
                disabled={busy}
                onClick={() => void call(`/admin/devices/${node.id}/children/${child.id}/disable`, "POST", undefined, "child_disabled")}
              >
                {t(`${k}.child.disable`)}
              </button>
            )}
          </li>
        ))}
      </ul>

      <div className="mt-2 flex justify-end">
        <button type="button" className={cn(ghostBtn, "hover:text-destructive")} disabled={busy} onClick={onRevoke}>
          <ShieldOff className="h-4 w-4" aria-hidden />
          {t(`${k}.revoke.cta`)}
        </button>
      </div>
    </article>
  );
}

/** Grant capabilities and events of one device. */
function ChildDialog({
  child,
  busy,
  t,
  onClose,
  onSubmit,
}: {
  child: Child;
  busy: boolean;
  t: ReturnType<typeof useT>;
  onClose: () => void;
  onSubmit: (body: Record<string, unknown>) => void;
}) {
  // Reserved by the protocol: it can never be granted.
  const capabilities = child.declared_capabilities.filter((c) => c !== "actuator.set");
  const [granted, setGranted] = useState<string[]>(child.granted_capabilities);
  const [events, setEvents] = useState<string[]>(child.granted_events);
  const [name, setName] = useState(child.name);
  const [location, setLocation] = useState(child.location ?? "");
  const [policy, setPolicy] = useState<ConsentPolicy>(child.consent_policy);

  const boxes = (title: string, all: string[], value: string[], onChange: (next: string[]) => void) =>
    all.length > 0 && (
      <fieldset>
        <legend className="text-sm font-medium">{title}</legend>
        <div className="mt-1.5 flex flex-wrap gap-x-4 gap-y-1.5">
          {all.map((item) => (
            <label key={item} className="flex items-center gap-2 font-mono text-[13px]">
              <input type="checkbox" checked={value.includes(item)} onChange={(e) => onChange(e.target.checked ? [...value, item] : value.filter((x) => x !== item))} />
              {item}
            </label>
          ))}
        </div>
      </fieldset>
    );

  return (
    <Dialog title={t(`${k}.child.title`, { name: child.name })} closeLabel={t(`${k}.close`)} onClose={onClose}>
      <form
        className="space-y-4"
        onSubmit={(e) => {
          e.preventDefault();
          onSubmit({ capabilities: granted, events, name, location, consent_policy: policy });
        }}
      >
        <div className="grid gap-4 sm:grid-cols-2">
          <label className="block text-sm font-medium">
            {t(`${k}.child.name`)}
            <input className={cn(inputCls, "mt-1.5")} value={name} onChange={(e) => setName(e.target.value)} maxLength={120} />
          </label>
          <label className="block text-sm font-medium">
            {t(`${k}.child.location`)}
            <input className={cn(inputCls, "mt-1.5")} value={location} onChange={(e) => setLocation(e.target.value)} maxLength={120} />
          </label>
        </div>
        {boxes(t(`${k}.child.capabilities`), capabilities, granted, setGranted)}
        {boxes(t(`${k}.child.events`), child.declared_events, events, setEvents)}
        <label className="block text-sm font-medium">
          {t(`${k}.consent.label`)}
          <select className={cn(inputCls, "mt-1.5")} value={policy} onChange={(e) => setPolicy(e.target.value as ConsentPolicy)}>
            {CONSENT_POLICIES.map((p) => (
              <option key={p} value={p}>
                {t(`${k}.consent.${p}`)}
              </option>
            ))}
          </select>
        </label>
        <div className="flex justify-end gap-2 pt-1">
          <button type="button" className={ghostBtn} onClick={onClose}>
            {t(`${k}.cancel`)}
          </button>
          <button type="submit" className={solidBtn} disabled={busy}>
            {t(`${k}.child.save`)}
          </button>
        </div>
      </form>
    </Dialog>
  );
}

/** The one-time pairing link, kept only while the dialog is open. */
function CodeDialog({ code, t, onClose }: { code: PairingCode; t: ReturnType<typeof useT>; onClose: () => void }) {
  const [copied, setCopied] = useState(false);
  return (
    <Dialog title={t(`${k}.code.title`)} closeLabel={t(`${k}.close`)} onClose={onClose}>
      <p className="text-sm text-muted-foreground">{t(`${k}.code.body`)}</p>
      <code className="mt-4 block break-all rounded-xl border border-border bg-background px-3.5 py-3 font-mono text-[13px]" data-testid="device-pair-url">
        {code.pair_url}
      </code>
      <p className="mt-2 text-xs text-muted-foreground">{t(`${k}.code.expires`, { when: formatDate(code.expires_at) })}</p>
      <div className="mt-5 flex justify-end gap-2">
        <button type="button" className={outlineBtn} onClick={() => void navigator.clipboard?.writeText(code.pair_url).then(() => setCopied(true))}>
          {copied ? <Check className="h-4 w-4" aria-hidden /> : <Copy className="h-4 w-4" aria-hidden />}
          {t(`${k}.code.${copied ? "copied" : "copy"}`)}
        </button>
        <button type="button" className={solidBtn} onClick={onClose}>
          {t(`${k}.code.done`)}
        </button>
      </div>
    </Dialog>
  );
}
