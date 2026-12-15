"use client";

/**
 * Admin page: Registro attività (Access → Registro attività), super-admins only.
 *
 * Shows the tamper-evident audit chain: every change made in the admin panel,
 * private profiles and projects created from the chat, MCP installs and, in
 * evidence, every acceptance of an MCP with known vulnerabilities. From here a
 * super-admin verifies the integrity of the whole chain (hashes, links,
 * signatures, head) and exports it with a stand-alone verifier for an expert.
 *
 * Backend: `/admin/audit-chain*` (`src/api/admin_audit_chain.py`, logic in
 * `src/audit_chain/`). Read-only: the page never changes the history.
 * See `docs/security/audit-chain.md`.
 */

import { Fragment, useCallback, useEffect, useState } from "react";
import { AlertTriangle, ChevronDown, ChevronRight, Download, Loader2, ShieldAlert, ShieldCheck, ShieldQuestion } from "lucide-react";
import { apiBase } from "@/lib/api";
import { apiFetch } from "@/lib/api/headers";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";
import { PageToast, type ToastState } from "@/components/PageToast";
import { inputCls, outlineBtn, solidBtn } from "@/components/ui/classes";
import { formatDate, readError } from "@/components/service-accounts/shared";

/** i18n namespace of the page. */
const k = "admin_audit";

/** One chained event (`event_public` in `src/audit_chain/store.py`). */
interface AuditEvent {
  id: number;
  seq: number;
  occurred_at: string | null;
  actor: string;
  actor_user_id: string | null;
  actor_roles: string[] | null;
  client_ip: string | null;
  user_agent: string | null;
  operation: string;
  resource_type: string | null;
  resource_id: string | null;
  payload: unknown;
  prev_hash: string;
  entry_hash: string;
  signature: string;
  key_index: number;
}

/** Result of `POST /verify` (also kept as `last_verify_result`). */
interface VerifyResult {
  ok: boolean;
  checked: number;
  first_broken_seq: number | null;
  reason: string | null;
  detail: string | null;
  signatures_checked?: boolean;
  head_seq?: number;
  verified_at?: string;
}

/** `GET /status`. */
interface ChainStatus {
  started: boolean;
  head_seq: number;
  head_hash: string;
  /** K0 sealed with AION's public key (normal case): signatures checked only by AION. */
  sealed: boolean;
  sealed_key_id: string | null;
  /** K0 still in clear (development, no public key shipped). */
  genesis_key_on_server: boolean;
  last_verified_at: string | null;
  last_verify_result: VerifyResult | null;
  write_failures: { count: number; last_error: string | null; last_at: string | null };
}

/** Quick filters on the operation (prefix match in the backend). */
const OPERATION_FILTERS = [
  { id: "all", prefix: "" },
  { id: "vulns", prefix: "mcp_custom.vulnerabilities_accepted" },
  { id: "mcp", prefix: "mcp_custom." },
  { id: "admin", prefix: "admin." },
  { id: "profiles", prefix: "user_profile." },
  { id: "projects", prefix: "project." },
] as const;
type OperationFilter = (typeof OPERATION_FILTERS)[number]["id"];

/** The event the feature exists for: an MCP installed despite known vulnerabilities. */
const RISK_OPERATION = "mcp_custom.vulnerabilities_accepted";

/**
 * Translated label of an operation. Unknown names of a known family (dynamic
 * ones such as `data_bridge.<op>`) read "<family> · <rest>"; anything else
 * falls back to the raw id, so a new event is never hidden.
 */
function operationLabel(t: ReturnType<typeof useT>, op: string): string {
  const key = `${k}.ops.${op.replace(/\./g, "_")}`;
  const label = t(key);
  if (label !== key) return label;
  const [family, ...rest] = op.split(".");
  const familyKey = `${k}.op_families.${family}`;
  const familyLabel = t(familyKey);
  return familyLabel !== familyKey && rest.length ? `${familyLabel} · ${rest.join(".")}` : op;
}

/** Integrity banner: never verified, intact, or the first tampered event. */
function IntegrityBanner({ status, result }: { status: ChainStatus | null; result: VerifyResult | null }) {
  const t = useT();
  if (!status) return null;
  if (!result) {
    return (
      <div className="flex items-start gap-3 rounded-2xl border border-border bg-card p-4">
        <ShieldQuestion className="mt-0.5 h-5 w-5 shrink-0 text-muted-foreground" aria-hidden />
        <div className="text-sm">
          <p className="font-medium">{t(`${k}.integrity.never_title`)}</p>
          <p className="text-muted-foreground">{t(`${k}.integrity.never_body`, { count: status.head_seq })}</p>
        </div>
      </div>
    );
  }
  const when = result.verified_at ? formatDate(result.verified_at) : "";
  if (result.ok) {
    return (
      <div className="flex items-start gap-3 rounded-2xl border border-success/30 bg-success/8 p-4">
        <ShieldCheck className="mt-0.5 h-5 w-5 shrink-0 text-success" aria-hidden />
        <div className="text-sm">
          <p className="font-medium">{t(`${k}.integrity.ok_title`, { count: result.checked })}</p>
          <p className="text-muted-foreground">
            {result.signatures_checked ? t(`${k}.integrity.ok_signatures`) : t(`${k}.integrity.ok_hashes_only`)} ·{" "}
            {t(`${k}.integrity.checked_at`, { when })}
          </p>
        </div>
      </div>
    );
  }
  const reasonKey = `${k}.reasons.${result.reason}`;
  const reason = t(reasonKey) === reasonKey ? result.detail || result.reason : t(reasonKey);
  return (
    <div role="alert" className="flex items-start gap-3 rounded-2xl border border-destructive/40 bg-destructive/8 p-4">
      <ShieldAlert className="mt-0.5 h-5 w-5 shrink-0 text-destructive" aria-hidden />
      <div className="text-sm">
        <p className="font-medium text-destructive">
          {result.first_broken_seq
            ? t(`${k}.integrity.broken_at`, { seq: result.first_broken_seq })
            : t(`${k}.integrity.broken`)}
        </p>
        <p className="text-muted-foreground">
          {reason} · {t(`${k}.integrity.checked_at`, { when })}
        </p>
      </div>
    </div>
  );
}

/** Expanded row: who, from where, what (payload) and the chain fields. */
function EventDetail({ ev }: { ev: AuditEvent }) {
  const t = useT();
  const field = (label: string, value: React.ReactNode) => (
    <div className="min-w-0">
      <dt className="text-xs font-medium uppercase tracking-wider text-muted-foreground">{label}</dt>
      <dd className="break-all">{value ?? "—"}</dd>
    </div>
  );
  return (
    <div className="space-y-4 px-4 pb-4 pt-1">
      <dl className="grid gap-x-6 gap-y-2 text-sm sm:grid-cols-2">
        {field(t(`${k}.detail.user`), ev.actor_user_id ? `${ev.actor} (${ev.actor_user_id})` : ev.actor)}
        {field(t(`${k}.detail.roles`), ev.actor_roles?.length ? ev.actor_roles.join(", ") : null)}
        {field(t(`${k}.detail.ip`), ev.client_ip)}
        {field(t(`${k}.detail.user_agent`), ev.user_agent)}
      </dl>
      {ev.payload != null && (
        <div>
          <p className="mb-1 text-xs font-medium uppercase tracking-wider text-muted-foreground">{t(`${k}.detail.payload`)}</p>
          <pre className="max-h-80 overflow-auto rounded-xl bg-secondary/60 p-3 text-xs leading-relaxed">
            {JSON.stringify(ev.payload, null, 2)}
          </pre>
        </div>
      )}
      <dl className="grid gap-x-6 gap-y-2 font-mono text-[11px] text-muted-foreground sm:grid-cols-3">
        {field(t(`${k}.detail.entry_hash`), ev.entry_hash)}
        {field(t(`${k}.detail.prev_hash`), ev.prev_hash)}
        {field(t(`${k}.detail.signature`), `${ev.signature} (K${ev.key_index})`)}
      </dl>
    </div>
  );
}

export default function AuditPage() {
  const t = useT();
  const [status, setStatus] = useState<ChainStatus | null>(null);
  const [verifyResult, setVerifyResult] = useState<VerifyResult | null>(null);
  const [events, setEvents] = useState<AuditEvent[]>([]);
  const [nextBefore, setNextBefore] = useState<number | null>(null);
  const [state, setState] = useState<"loading" | "ready" | "error">("loading");
  const [verifying, setVerifying] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [open, setOpen] = useState<number | null>(null);
  const [toast, setToast] = useState<ToastState>(null);
  const [opFilter, setOpFilter] = useState<OperationFilter>("all");
  const [actor, setActor] = useState("");
  const [resource, setResource] = useState("");

  /** Query string of the current filters (+ optional page cursor). */
  const query = useCallback(
    (before?: number | null) => {
      const p = new URLSearchParams({ limit: "50" });
      const prefix = OPERATION_FILTERS.find((f) => f.id === opFilter)?.prefix;
      if (prefix) p.set("operation", prefix);
      if (actor.trim()) p.set("actor", actor.trim());
      if (resource.trim()) p.set("resource", resource.trim());
      if (before) p.set("before_seq", String(before));
      return p.toString();
    },
    [opFilter, actor, resource],
  );

  // Reload status + first page whenever the filters change (debounced for typing).
  useEffect(() => {
    let cancelled = false;
    const timer = setTimeout(async () => {
      try {
        const [sRes, eRes] = await Promise.all([
          apiFetch(`${apiBase()}/admin/audit-chain/status`),
          apiFetch(`${apiBase()}/admin/audit-chain/events?${query()}`),
        ]);
        if (!sRes.ok || !eRes.ok) throw new Error();
        const s = (await sRes.json()) as ChainStatus;
        const e = await eRes.json();
        if (cancelled) return;
        setStatus(s);
        setVerifyResult((prev) => prev ?? s.last_verify_result);
        setEvents(e.events ?? []);
        setNextBefore(e.next_before_seq ?? null);
        setState("ready");
      } catch {
        if (!cancelled) setState("error");
      }
    }, 250);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [query]);

  const loadMore = async () => {
    if (!nextBefore) return;
    setLoadingMore(true);
    try {
      const res = await apiFetch(`${apiBase()}/admin/audit-chain/events?${query(nextBefore)}`);
      if (!res.ok) throw new Error((await readError(res)).message);
      const e = await res.json();
      setEvents((prev) => [...prev, ...(e.events ?? [])]);
      setNextBefore(e.next_before_seq ?? null);
    } catch (err) {
      setToast({ message: String((err as Error).message || t(`${k}.errors.load_failed`)), variant: "error" });
    } finally {
      setLoadingMore(false);
    }
  };

  /** Recompute the whole chain on the server. */
  const verify = async () => {
    setVerifying(true);
    try {
      const res = await apiFetch(`${apiBase()}/admin/audit-chain/verify`, { method: "POST" });
      if (!res.ok) throw new Error((await readError(res)).message);
      setVerifyResult((await res.json()) as VerifyResult);
    } catch (err) {
      setToast({ message: String((err as Error).message || t(`${k}.errors.verify_failed`)), variant: "error" });
    } finally {
      setVerifying(false);
    }
  };

  /** Download the zip (events + head + stand-alone verifier). */
  const exportChain = async () => {
    setExporting(true);
    try {
      const res = await apiFetch(`${apiBase()}/admin/audit-chain/export`);
      if (!res.ok) throw new Error((await readError(res)).message);
      const name = /filename="([^"]+)"/.exec(res.headers.get("Content-Disposition") || "")?.[1] || "aion-audit-chain.zip";
      const href = URL.createObjectURL(await res.blob());
      const a = document.createElement("a");
      a.href = href;
      a.download = name;
      a.click();
      URL.revokeObjectURL(href);
    } catch (err) {
      setToast({ message: String((err as Error).message || t(`${k}.errors.export_failed`)), variant: "error" });
    } finally {
      setExporting(false);
    }
  };

  return (
    <div className="mx-auto w-full max-w-6xl px-4 py-8 sm:px-6">
      <header className="flex flex-wrap items-start gap-4">
        <div className="min-w-0 flex-1">
          <h1 className="text-2xl font-semibold tracking-[-0.02em]">{t(`${k}.title`)}</h1>
          <p className="mt-1 max-w-[68ch] text-sm text-muted-foreground">{t(`${k}.subtitle`)}</p>
        </div>
        <div className="flex flex-wrap gap-2">
          <button type="button" className={outlineBtn} onClick={() => void exportChain()} disabled={exporting || !status?.started}>
            {exporting ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden /> : <Download className="h-4 w-4" aria-hidden />}
            {t(`${k}.export`)}
          </button>
          <button type="button" className={solidBtn} onClick={() => void verify()} disabled={verifying || !status?.started}>
            {verifying ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden /> : <ShieldCheck className="h-4 w-4" aria-hidden />}
            {verifying ? t(`${k}.verifying`) : t(`${k}.verify`)}
          </button>
        </div>
      </header>

      <div className="mt-6 space-y-3">
        <IntegrityBanner status={status} result={verifyResult} />
        {status && status.write_failures.count > 0 && (
          <div className="flex items-start gap-3 rounded-2xl border border-warning/40 bg-warning/8 p-4 text-sm">
            <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0 text-warning" aria-hidden />
            <p>{t(`${k}.write_failures`, { count: status.write_failures.count, error: status.write_failures.last_error ?? "" })}</p>
          </div>
        )}
        {status?.sealed && status.sealed_key_id && (
          <p className="text-xs text-muted-foreground">
            {t(`${k}.sealed_note`)} <span className="font-mono">{status.sealed_key_id}</span>
          </p>
        )}
        {status?.genesis_key_on_server && <p className="text-xs text-warning">{t(`${k}.genesis_on_server`)}</p>}
      </div>

      {/* Filters */}
      <div className="mt-6 flex flex-wrap items-end gap-3">
        <div className="flex flex-wrap gap-1 rounded-xl bg-secondary/60 p-1" role="group" aria-label={t(`${k}.filters.operation`)}>
          {OPERATION_FILTERS.map((f) => (
            <button
              key={f.id}
              type="button"
              aria-pressed={opFilter === f.id}
              onClick={() => setOpFilter(f.id)}
              className={cn(
                "focus-ring rounded-lg px-3 py-1.5 text-sm font-medium transition-colors",
                opFilter === f.id ? "bg-card text-foreground shadow-sm" : "text-muted-foreground hover:text-foreground",
              )}
            >
              {t(`${k}.filters.${f.id}`)}
            </button>
          ))}
        </div>
        <input
          className={cn(inputCls, "w-48")}
          placeholder={t(`${k}.filters.actor`)}
          aria-label={t(`${k}.filters.actor`)}
          value={actor}
          onChange={(e) => setActor(e.target.value)}
        />
        <input
          className={cn(inputCls, "w-48")}
          placeholder={t(`${k}.filters.resource`)}
          aria-label={t(`${k}.filters.resource`)}
          value={resource}
          onChange={(e) => setResource(e.target.value)}
        />
      </div>

      <div className="mt-4">
        {state === "loading" && <Loader2 className="mx-auto h-5 w-5 animate-spin text-muted-foreground" aria-label={t(`${k}.loading`)} />}
        {state === "error" && <p className="text-sm text-destructive">{t(`${k}.errors.load_failed`)}</p>}
        {state === "ready" && events.length === 0 && (
          <div className="rounded-3xl border border-dashed border-border px-6 py-14 text-center">
            <h2 className="text-lg font-semibold">{t(`${k}.empty.title`)}</h2>
            <p className="mx-auto mt-1.5 max-w-[52ch] text-sm text-muted-foreground">{t(`${k}.empty.body`)}</p>
          </div>
        )}
        {state === "ready" && events.length > 0 && (
          <div className="overflow-hidden rounded-2xl border border-border bg-card">
            <table className="w-full text-left text-sm">
              <thead className="border-b border-border text-xs uppercase tracking-wider text-muted-foreground">
                <tr>
                  <th scope="col" className="w-16 px-4 py-2.5 font-medium">#</th>
                  <th scope="col" className="px-4 py-2.5 font-medium">{t(`${k}.cols.when`)}</th>
                  <th scope="col" className="px-4 py-2.5 font-medium">{t(`${k}.cols.who`)}</th>
                  <th scope="col" className="px-4 py-2.5 font-medium">{t(`${k}.cols.action`)}</th>
                  <th scope="col" className="px-4 py-2.5 font-medium">{t(`${k}.cols.resource`)}</th>
                </tr>
              </thead>
              <tbody>
                {events.map((ev) => {
                  const risk = ev.operation === RISK_OPERATION;
                  const expanded = open === ev.seq;
                  return (
                    <Fragment key={ev.seq}>
                      <tr
                        className={cn(
                          "cursor-pointer border-b border-border/60 last:border-0 hover:bg-secondary/40",
                          risk && "bg-warning/8",
                        )}
                        onClick={() => setOpen(expanded ? null : ev.seq)}
                      >
                        <td className="px-4 py-2.5 font-mono text-xs text-muted-foreground">
                          <button
                            type="button"
                            className="focus-ring inline-flex items-center gap-1 rounded"
                            aria-expanded={expanded}
                            aria-label={t(`${k}.toggle`, { seq: ev.seq })}
                            onClick={(e) => {
                              e.stopPropagation();
                              setOpen(expanded ? null : ev.seq);
                            }}
                          >
                            {expanded ? <ChevronDown className="h-3.5 w-3.5" aria-hidden /> : <ChevronRight className="h-3.5 w-3.5" aria-hidden />}
                            {ev.seq}
                          </button>
                        </td>
                        <td className="whitespace-nowrap px-4 py-2.5 text-muted-foreground">
                          {ev.occurred_at ? formatDate(ev.occurred_at) : "—"}
                        </td>
                        <td className="px-4 py-2.5">
                          <span className="block max-w-[22ch] truncate">{ev.actor}</span>
                          {ev.client_ip && <span className="block text-xs text-muted-foreground">{ev.client_ip}</span>}
                        </td>
                        <td className="px-4 py-2.5">
                          <span className={cn("inline-flex items-center gap-1.5", risk && "font-medium text-warning")}>
                            {risk && <AlertTriangle className="h-4 w-4 shrink-0" aria-hidden />}
                            {operationLabel(t, ev.operation)}
                          </span>
                        </td>
                        <td className="px-4 py-2.5 text-muted-foreground">
                          <span className="block max-w-[28ch] truncate">
                            {[ev.resource_type, ev.resource_id].filter(Boolean).join(" · ") || "—"}
                          </span>
                        </td>
                      </tr>
                      {expanded && (
                        <tr className="border-b border-border/60 bg-secondary/20 last:border-0">
                          <td colSpan={5}>
                            <EventDetail ev={ev} />
                          </td>
                        </tr>
                      )}
                    </Fragment>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
        {nextBefore && (
          <div className="mt-4 flex justify-center">
            <button type="button" className={outlineBtn} onClick={() => void loadMore()} disabled={loadingMore}>
              {loadingMore && <Loader2 className="h-4 w-4 animate-spin" aria-hidden />}
              {t(`${k}.load_more`)}
            </button>
          </div>
        )}
      </div>

      <PageToast toast={toast} onDismiss={() => setToast(null)} />
    </div>
  );
}
