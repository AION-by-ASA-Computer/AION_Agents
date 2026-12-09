"use client";

/**
 * Admin page: Extensions (Access → Extensions).
 *
 * Extensions are external apps (e.g. AION Apps) registered in AION Agents,
 * which acts as the control plane. From this page an admin registers an
 * extension, generates a short-lived ONE-TIME pairing code (shown once) that the
 * extension exchanges for its own service-account API key, and then manages the
 * lifecycle: see which service account and permissions the extension uses,
 * rotate or revoke its key, disable it, edit it or delete it.
 *
 * Backend: `/admin/extensions*` (`src/api/admin_extensions.py`).
 * Secrets (pairing code, rotated key) are only ever present in the response
 * that creates them and are kept in component state just until the dialog closes.
 * See `docs/security/extensions.md`.
 */

import { useCallback, useEffect, useState } from "react";
import { Copy, Check, KeyRound, Loader2, Pencil, Plus, RefreshCw, ShieldOff, Trash2, Link2 } from "lucide-react";
import { apiBase } from "@/lib/api";
import { apiFetch } from "@/lib/api/headers";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";
import { PageToast, type ToastState } from "@/components/PageToast";
import { Dialog } from "@/components/profiles/Dialog";
import { dangerBtn, ghostBtn, inputCls, outlineBtn, solidBtn } from "@/components/ui/classes";
import { Switch } from "@/components/settings/ui";
import { ExtensionIcon, ICON_NAMES } from "@/components/extensions/ExtensionIcon";
import { EXTENSION_SCOPES, StatusBadge, formatDate, readError, scopeLabel } from "@/components/service-accounts/shared";

/** i18n namespace of the page. */
const k = "admin_extensions";

/** Row of `GET /admin/extensions` (shape of `_view` in the backend). */
interface Extension {
  id: string;
  slug: string;
  name: string;
  url: string;
  icon?: string | null;
  status: "pending" | "active" | "disabled";
  visible_to: "admins" | "all";
  scopes: string[];
  service_account: { id: string; identifier: string; disabled: boolean } | null;
  key_scopes: string[];
  keys: { id: string; prefix: string; status: string; expires_at?: string | null; last_used_at?: string | null }[];
  pending_code: { expires_at: string; attempts: number; max_attempts: number } | null;
  created_at?: string | null;
  paired_at?: string | null;
}

/** Values collected by the register / edit form. */
interface FormValues {
  slug: string;
  name: string;
  url: string;
  icon: string;
  visible_to: "admins" | "all";
  scopes: string[];
}

const SLUG_RE = /^[a-z0-9][a-z0-9-]{1,54}$/;
const statusTone = { active: "success", pending: "warning", disabled: "muted" } as const;

/** Secret shown exactly once (pairing code or rotated key); `kind` picks the explanatory text. */
type Reveal = { kind: "code" | "key"; ext: Extension; secret: string; expires_at?: string | null };

/** Copy-to-clipboard button for a secret. */
function CopyButton({ value, label, done }: { value: string; label: string; done: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      className={outlineBtn}
      onClick={() => {
        void navigator.clipboard?.writeText(value).then(() => {
          setCopied(true);
          setTimeout(() => setCopied(false), 2000);
        });
      }}
    >
      {copied ? <Check className="h-4 w-4" aria-hidden /> : <Copy className="h-4 w-4" aria-hidden />}
      {copied ? done : label}
    </button>
  );
}

export default function ExtensionsPage() {
  const t = useT();
  const [items, setItems] = useState<Extension[]>([]);
  const [state, setState] = useState<"loading" | "ready" | "error">("loading");
  const [toast, setToast] = useState<ToastState>(null);
  const [form, setForm] = useState<Extension | "new" | null>(null);
  const [reveal, setReveal] = useState<Reveal | null>(null);
  const [confirm, setConfirm] = useState<{ ext: Extension; action: "revoke" | "delete" | "rotate" } | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  // Bumping `version` reloads the registry (on mount and after every mutation).
  const [version, setVersion] = useState(0);
  const load = useCallback(() => setVersion((n) => n + 1), []);
  useEffect(() => {
    let cancelled = false;
    apiFetch(`${apiBase()}/admin/extensions`)
      .then(async (res) => {
        if (!res.ok) throw new Error((await readError(res)).message);
        const body = await res.json();
        if (!cancelled) {
          setItems(body.items ?? []);
          setState("ready");
        }
      })
      .catch(() => {
        if (!cancelled) setState("error");
      });
    return () => {
      cancelled = true;
    };
  }, [version]);

  /** Runs a mutation, toasts the outcome and reloads; returns the parsed body or null on failure. */
  const call = async (id: string, path: string, method: string, body?: unknown, okKey?: string) => {
    setBusy(id);
    try {
      const res = await apiFetch(`${apiBase()}/admin/extensions${path}`, {
        method,
        headers: { "Content-Type": "application/json" },
        body: body === undefined ? undefined : JSON.stringify(body),
      });
      if (!res.ok) {
        const err = await readError(res);
        setToast({ message: t(`${k}.errors.${err.code}`) !== `${k}.errors.${err.code}` ? t(`${k}.errors.${err.code}`) : err.message, variant: "error" });
        return null;
      }
      if (okKey) setToast({ message: t(`${k}.toast.${okKey}`), variant: "success" });
      load();
      return res.status === 204 ? {} : await res.json().catch(() => ({}));
    } finally {
      setBusy(null);
    }
  };

  const save = async (v: FormValues) => {
    const editing = form !== null && form !== "new";
    const payload = editing
      ? { name: v.name, url: v.url, icon: v.icon, visible_to: v.visible_to, scopes: v.scopes }
      : v;
    const out = await call(editing ? (form as Extension).id : "new", editing ? `/${(form as Extension).id}` : "", editing ? "PATCH" : "POST", payload, editing ? "updated" : "created");
    if (out) setForm(null);
  };

  /** Generates a pairing code and shows it once. */
  const pair = async (ext: Extension) => {
    const out = await call(ext.id, `/${ext.id}/pairing-codes`, "POST");
    if (out?.code) setReveal({ kind: "code", ext, secret: out.code, expires_at: out.expires_at });
  };

  const rotate = async (ext: Extension) => {
    const out = await call(ext.id, `/${ext.id}/rotate-key`, "POST");
    setConfirm(null);
    if (out?.key) setReveal({ kind: "key", ext, secret: out.key });
  };

  return (
    <div className="mx-auto w-full max-w-5xl px-4 py-8 sm:px-6">
      <header className="flex flex-wrap items-start gap-4">
        <div className="min-w-0 flex-1">
          <h1 className="text-2xl font-semibold tracking-[-0.02em]">{t(`${k}.title`)}</h1>
          <p className="mt-1 max-w-[62ch] text-sm text-muted-foreground">{t(`${k}.subtitle`)}</p>
        </div>
        <button type="button" className={solidBtn} onClick={() => setForm("new")}>
          <Plus className="h-4 w-4" aria-hidden />
          {t(`${k}.register`)}
        </button>
      </header>

      <div className="mt-6 space-y-3">
        {state === "loading" && <Loader2 className="mx-auto h-5 w-5 animate-spin text-muted-foreground" aria-label={t(`${k}.loading`)} />}
        {state === "error" && <p className="text-sm text-destructive">{t(`${k}.errors.load_failed`)}</p>}
        {state === "ready" && items.length === 0 && (
          <div className="rounded-3xl border border-dashed border-border px-6 py-14 text-center">
            <h2 className="text-lg font-semibold">{t(`${k}.empty.title`)}</h2>
            <p className="mx-auto mt-1.5 max-w-[52ch] text-sm text-muted-foreground">{t(`${k}.empty.body`)}</p>
          </div>
        )}
        {items.map((ext) => (
          <article key={ext.id} className="rounded-2xl border border-border bg-card p-4">
            <div className="flex flex-wrap items-center gap-3">
              <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-secondary text-lg">
                <ExtensionIcon icon={ext.icon} className="h-5 w-5" />
              </span>
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-2">
                  <h2 className="truncate text-base font-semibold">{ext.name}</h2>
                  <StatusBadge tone={statusTone[ext.status]} label={t(`${k}.status.${ext.status}`)} />
                </div>
                <a href={ext.url} target="_blank" rel="noopener noreferrer" className="block truncate text-sm text-muted-foreground hover:underline">
                  {ext.url}
                </a>
              </div>
              <label className="flex items-center gap-2 text-sm text-muted-foreground">
                {t(`${k}.enabled`)}
                <Switch
                  checked={ext.status !== "disabled"}
                  disabled={busy === ext.id}
                  onChange={(on: boolean) => void call(ext.id, `/${ext.id}`, "PATCH", { disabled: !on }, on ? "enabled" : "disabled")}
                  label={t(`${k}.enabled`)}
                />
              </label>
            </div>

            {/* Which service account the extension uses and what its key may do */}
            <dl className="mt-3 grid gap-x-6 gap-y-1.5 text-sm sm:grid-cols-2">
              <div>
                <dt className="text-xs font-medium uppercase tracking-wider text-muted-foreground">{t(`${k}.account`)}</dt>
                <dd className="font-mono text-[13px]">{ext.service_account?.identifier ?? t(`${k}.not_paired`)}</dd>
              </div>
              <div>
                <dt className="text-xs font-medium uppercase tracking-wider text-muted-foreground">{t(`${k}.permissions`)}</dt>
                <dd>
                  {(ext.service_account ? ext.key_scopes : ext.scopes).length === 0
                    ? t(`${k}.no_scopes`)
                    : (ext.service_account ? ext.key_scopes : ext.scopes).map((s) => scopeLabel(t, s)).join(", ")}
                </dd>
              </div>
              <div>
                <dt className="text-xs font-medium uppercase tracking-wider text-muted-foreground">{t(`${k}.visible_to`)}</dt>
                <dd>{t(`${k}.visibility.${ext.visible_to}`)}</dd>
              </div>
              <div>
                <dt className="text-xs font-medium uppercase tracking-wider text-muted-foreground">{t(`${k}.paired_at`)}</dt>
                <dd>{ext.paired_at ? formatDate(ext.paired_at) : "—"}</dd>
              </div>
            </dl>
            {ext.pending_code && (
              <p className="mt-2 text-xs text-muted-foreground">
                {t(`${k}.pending_code`, { when: formatDate(ext.pending_code.expires_at), used: ext.pending_code.attempts, max: ext.pending_code.max_attempts })}
              </p>
            )}

            <div className="mt-3 flex flex-wrap gap-2">
              <button type="button" className={outlineBtn} disabled={busy === ext.id || ext.status === "disabled"} onClick={() => void pair(ext)}>
                <Link2 className="h-4 w-4" aria-hidden />
                {t(`${k}.actions.pair`)}
              </button>
              <button type="button" className={outlineBtn} disabled={busy === ext.id || !ext.service_account || ext.status !== "active"} onClick={() => setConfirm({ ext, action: "rotate" })}>
                <RefreshCw className="h-4 w-4" aria-hidden />
                {t(`${k}.actions.rotate`)}
              </button>
              <button type="button" className={outlineBtn} disabled={busy === ext.id || ext.status !== "active"} onClick={() => setConfirm({ ext, action: "revoke" })}>
                <ShieldOff className="h-4 w-4" aria-hidden />
                {t(`${k}.actions.revoke`)}
              </button>
              <button type="button" className={ghostBtn} onClick={() => setForm(ext)}>
                <Pencil className="h-4 w-4" aria-hidden />
                {t(`${k}.actions.edit`)}
              </button>
              <button type="button" className={cn(ghostBtn, "hover:text-destructive")} onClick={() => setConfirm({ ext, action: "delete" })}>
                <Trash2 className="h-4 w-4" aria-hidden />
                {t(`${k}.actions.delete`)}
              </button>
            </div>
          </article>
        ))}
      </div>

      {form && <FormDialog ext={form === "new" ? null : form} busy={busy !== null} t={t} onSubmit={save} onClose={() => setForm(null)} />}

      {confirm && (
        <Dialog title={t(`${k}.confirm.${confirm.action}.title`, { name: confirm.ext.name })} closeLabel={t(`${k}.close`)} onClose={() => setConfirm(null)}>
          <p className="text-sm text-muted-foreground">{t(`${k}.confirm.${confirm.action}.body`)}</p>
          <div className="mt-5 flex justify-end gap-2">
            <button type="button" className={ghostBtn} onClick={() => setConfirm(null)}>
              {t(`${k}.cancel`)}
            </button>
            <button
              type="button"
              className={confirm.action === "rotate" ? solidBtn : dangerBtn}
              disabled={busy !== null}
              onClick={async () => {
                const { ext, action } = confirm;
                if (action === "rotate") return void rotate(ext);
                const out = await call(ext.id, action === "revoke" ? `/${ext.id}/revoke` : `/${ext.id}`, action === "revoke" ? "POST" : "DELETE", undefined, action === "revoke" ? "revoked" : "deleted");
                if (out) setConfirm(null);
              }}
            >
              {t(`${k}.confirm.${confirm.action}.cta`)}
            </button>
          </div>
        </Dialog>
      )}

      {reveal && (
        <Dialog title={t(`${k}.reveal.${reveal.kind}.title`, { name: reveal.ext.name })} closeLabel={t(`${k}.close`)} onClose={() => setReveal(null)}>
          <p className="text-sm text-muted-foreground">{t(`${k}.reveal.${reveal.kind}.body`)}</p>
          <code className="mt-4 block break-all rounded-xl border border-border bg-background px-3.5 py-3 font-mono text-[13px]" data-testid="extension-secret">
            {reveal.secret}
          </code>
          {reveal.expires_at && <p className="mt-2 text-xs text-muted-foreground">{t(`${k}.reveal.expires`, { when: formatDate(reveal.expires_at) })}</p>}
          <div className="mt-5 flex justify-end gap-2">
            <CopyButton value={reveal.secret} label={t(`${k}.copy`)} done={t(`${k}.copied`)} />
            <button type="button" className={solidBtn} onClick={() => setReveal(null)}>
              {t(`${k}.reveal.done`)}
            </button>
          </div>
        </Dialog>
      )}

      <PageToast toast={toast} onDismiss={() => setToast(null)} />
    </div>
  );
}

/**
 * Register / edit dialog. The slug is chosen once (it names the service account
 * `svc-ext-<slug>`) and is hidden when editing. Scopes default to none: the key
 * only identifies the extension unless the admin grants more.
 */
function FormDialog({ ext, busy, t, onSubmit, onClose }: { ext: Extension | null; busy: boolean; t: ReturnType<typeof useT>; onSubmit: (v: FormValues) => void; onClose: () => void }) {
  const [v, setV] = useState<FormValues>({
    slug: ext?.slug ?? "",
    name: ext?.name ?? "",
    url: ext?.url ?? "",
    icon: ext?.icon ?? "puzzle",
    visible_to: ext?.visible_to ?? "admins",
    scopes: ext?.scopes ?? [],
  });
  const valid = v.name.trim() !== "" && /^https?:\/\//i.test(v.url.trim()) && (ext !== null || SLUG_RE.test(v.slug));
  const set = (patch: Partial<FormValues>) => setV((s) => ({ ...s, ...patch }));

  return (
    <Dialog title={t(`${k}.form.${ext ? "edit" : "create"}`)} closeLabel={t(`${k}.close`)} onClose={onClose}>
      <form
        className="space-y-4"
        onSubmit={(e) => {
          e.preventDefault();
          if (valid) onSubmit({ ...v, name: v.name.trim(), url: v.url.trim(), icon: v.icon.trim() });
        }}
      >
        {!ext && (
          <label className="block text-sm font-medium">
            {t(`${k}.form.slug`)}
            <input className={cn(inputCls, "mt-1.5 font-mono")} value={v.slug} onChange={(e) => set({ slug: e.target.value.toLowerCase() })} placeholder="apps" autoFocus />
            <span className="mt-1 block text-xs font-normal text-muted-foreground">{t(`${k}.form.slug_hint`)}</span>
          </label>
        )}
        <label className="block text-sm font-medium">
          {t(`${k}.form.name`)}
          <input className={cn(inputCls, "mt-1.5")} value={v.name} onChange={(e) => set({ name: e.target.value })} maxLength={128} />
        </label>
        <label className="block text-sm font-medium">
          {t(`${k}.form.url`)}
          <input className={cn(inputCls, "mt-1.5")} value={v.url} onChange={(e) => set({ url: e.target.value })} placeholder="https://apps.example.com" inputMode="url" />
        </label>
        <div className="grid gap-4 sm:grid-cols-2">
          <label className="block text-sm font-medium">
            {t(`${k}.form.icon`)}
            <input className={cn(inputCls, "mt-1.5")} value={v.icon} onChange={(e) => set({ icon: e.target.value })} list="extension-icons" maxLength={64} />
            <datalist id="extension-icons">
              {ICON_NAMES.map((n) => (
                <option key={n} value={n} />
              ))}
            </datalist>
          </label>
          <label className="block text-sm font-medium">
            {t(`${k}.visible_to`)}
            <select className={cn(inputCls, "mt-1.5")} value={v.visible_to} onChange={(e) => set({ visible_to: e.target.value as FormValues["visible_to"] })}>
              <option value="admins">{t(`${k}.visibility.admins`)}</option>
              <option value="all">{t(`${k}.visibility.all`)}</option>
            </select>
          </label>
        </div>
        <fieldset>
          <legend className="text-sm font-medium">{t(`${k}.permissions`)}</legend>
          <p className="mb-2 text-xs text-muted-foreground">{t(`${k}.form.scopes_hint`)}</p>
          <div className="flex flex-wrap gap-x-4 gap-y-1.5">
            {EXTENSION_SCOPES.map((s) => (
              <label key={s} className="flex items-center gap-2 text-sm">
                <input type="checkbox" checked={v.scopes.includes(s)} onChange={(e) => set({ scopes: e.target.checked ? [...v.scopes, s] : v.scopes.filter((x) => x !== s) })} />
                {scopeLabel(t, s)}
              </label>
            ))}
          </div>
        </fieldset>
        <div className="flex justify-end gap-2 pt-1">
          <button type="button" className={ghostBtn} onClick={onClose}>
            {t(`${k}.cancel`)}
          </button>
          <button type="submit" className={solidBtn} disabled={!valid || busy}>
            {busy ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden /> : <KeyRound className="h-4 w-4" aria-hidden />}
            {t(`${k}.form.${ext ? "save" : "submit"}`)}
          </button>
        </div>
      </form>
    </Dialog>
  );
}
