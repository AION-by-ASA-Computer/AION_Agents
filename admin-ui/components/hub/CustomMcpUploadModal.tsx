"use client";

import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import {
  AlertCircle,
  AlertTriangle,
  BookOpen,
  CheckCircle2,
  Circle,
  Loader2,
  Package,
  Plus,
  RotateCcw,
  Trash2,
  Upload,
  XCircle,
} from "lucide-react";
import { Dialog } from "@/components/profiles/Dialog";
import { CustomMcpGuideDialog } from "@/components/hub/CustomMcpGuideDialog";
import { ghostBtn, inputCls, outlineBtn, solidBtn } from "@/components/ui/classes";
import { apiBase } from "@/lib/api";
import { apiFetch } from "@/lib/api/headers";
import { cn } from "@/lib/cn";
import { getLocale } from "@/lib/i18n/i18n-store";
import { useT } from "@/lib/i18n/use-t";

export type CustomMcpConfig = {
  enabled: boolean;
  force_disabled: boolean;
  sandbox_available: boolean;
  container_runtime: string;
  allow_unsandboxed: boolean;
  max_upload_mb: number;
  max_files: number;
  runtimes: string[];
};

type CredentialField = {
  key: string;
  label: string;
  secret: boolean;
  required: boolean;
  description?: string;
};

type StagedManifest = {
  aion_mcp: number;
  slug: string;
  name: string;
  description: string;
  version: string;
  runtime?: string;
  entrypoint?: string;
  credentials?: {
    mode: "none" | "org_shared" | "per_user";
    fields?: CredentialField[];
  };
  env?: Record<string, string>;
};

/** One known vulnerability of an installed package (OSV record). */
type Vulnerability = {
  id: string;
  package: string;
  version: string;
  summary: string;
  aliases: string[];
  severity: string;
  /** Package published to attack (OSV "MAL-" record): not blocked, shown first. */
  malicious?: boolean;
  fixed: string[];
  url: string;
};

/**
 * Result of the dependency check run by the verification. "vulnerable" and "unknown"
 * (database unreachable) make the disclaimer mandatory before activation.
 */
type VulnerabilityScan = {
  status: "clean" | "vulnerable" | "unknown" | "no_packages";
  scanned_at: string;
  source: string;
  packages: { name: string; version: string }[];
  vulnerabilities: Vulnerability[];
  error: string | null;
};

type StagedUpload = {
  upload_id: string;
  created_at: string;
  uploaded_by: string;
  source_kind: "py" | "zip";
  original_filename: string;
  sha256: string;
  size: number;
  files: { path: string; size: number }[];
  manifest: StagedManifest | null;
  manifest_source: "package" | "form" | null;
  entrypoint: string | null;
  suggested_slug: string;
  /** verifying = analysis (dependency list + vulnerabilities, nothing installed); installing = after the Install click. */
  status: "invalid" | "needs_manifest" | "verifying" | "verify_failed" | "ready" | "installing" | "install_failed";
  errors: string[];
  warnings: string[];
  env_used: string[];
  env_check: { undeclared?: string[]; unused?: string[] };
  requirements: string[];
  /** Verification inside the jail: dependency build + probe (src/mcp_custom/verify.py). */
  build: {
    status?: "pending" | "running" | "ok" | "failed" | "installing" | "install_failed";
    step?: "resolve" | "vulnerabilities" | "dependencies" | "probe" | "activate" | null;
    isolated?: boolean;
    error?: string | null;
    log?: string;
    tools?: { name: string; description: string }[];
    deps_key?: string | null;
    duration_s?: number;
    /** Known-vulnerability check of the installed packages (src/mcp_custom/vulnscan.py). */
    vulnerabilities?: VulnerabilityScan | null;
  };
  /** Where the dependency list came from; null when the package has none (warned). */
  requirements_file?: string | null;
  /** No requirements.txt: ``requirements`` was deduced from the imports (fallback). */
  requirements_inferred?: boolean;
  review_notes: { line?: number; kind: string; message: string }[];
  readme: string | null;
  update_of: { slug: string; current_version: string; same_version: boolean } | null;
};

type Props = {
  open: boolean;
  onClose: () => void;
  /**
   * Called after a successful activation with the server slug and its registry entry
   * (``config`` from ``POST /activate``). The Hub opens the standard configuration
   * dialog with it, never the zero-install wizard: that wizard re-installs servers as
   * npx/uvx packages and would overwrite the custom entry.
   */
  onInstalled: (slug: string, config: Record<string, unknown>) => void;
  config: CustomMcpConfig | null;
  /** Plugin the server is added to; it gets its own without. */
  plugin?: string;
};

const labelCls = "text-sm font-medium";

export function CustomMcpUploadModal({ open, onClose, onInstalled, config, plugin }: Props) {
  if (!open) return null;
  return <CustomMcpUploadForm onClose={onClose} onInstalled={onInstalled} config={config} plugin={plugin} />;
}

function CustomMcpUploadForm({ onClose, onInstalled, config, plugin }: Omit<Props, "open">) {
  const t = useT();
  const k = "admin_hub.custom_upload";
  const fileInputRef = useRef<HTMLInputElement>(null);
  const fileInputId = useId();

  const [dragOver, setDragOver] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [activating, setActivating] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [staged, setStaged] = useState<StagedUpload | null>(null);
  const [replaceSameVersion, setReplaceSameVersion] = useState(false);
  // Disclaimer ticked by the admin: required by the backend when the dependency check
  // found vulnerabilities or could not run (409 vulnerability_acceptance_required).
  const [acceptVulns, setAcceptVulns] = useState(false);

  // Form fields when manifest is missing (needs_manifest)
  const [formSlug, setFormSlug] = useState("");
  const [formName, setFormName] = useState("");
  const [formDesc, setFormDesc] = useState("");
  const [formVersion, setFormVersion] = useState("1.0.0");
  const [formCredMode, setFormCredMode] = useState<"none" | "org_shared" | "per_user">("none");
  const [formFields, setFormFields] = useState<CredentialField[]>([]);
  const [savingManifest, setSavingManifest] = useState(false);

  const maxMb = config?.max_upload_mb ?? 20;
  // Developer guide (how to prepare server.py + aion-mcp.yaml). Shown instead of this
  // dialog while open, so the two modals are never stacked.
  const [guideOpen, setGuideOpen] = useState(false);
  const [retrying, setRetrying] = useState(false);

  // While the package is analysed, then installed (up to a few minutes each), poll the
  // upload state; the backend updates it as each step finishes. When the install has
  // activated the server the poll answers {status: "installed", result} and the Hub
  // opens the server's configuration.
  const polling = staged?.status === "verifying" || staged?.status === "installing";
  const stagedId = staged?.upload_id;
  useEffect(() => {
    if (!polling || !stagedId) return;
    const timer = setInterval(async () => {
      try {
        const res = await apiFetch(`${apiBase()}/admin/mcp-custom/uploads/${stagedId}`);
        if (!res.ok) return;
        const data = await res.json();
        if (data.status === "installed") {
          clearInterval(timer);
          onInstalled(data.result.server_slug, (data.result.config || {}) as Record<string, unknown>);
          onClose();
          return;
        }
        setStaged(data as StagedUpload);
      } catch {
        /* transient error: the next tick retries */
      }
    }, 2000);
    return () => clearInterval(timer);
  }, [polling, stagedId, onInstalled, onClose]);

  /** Run the verification again after a failure (e.g. a package index was unreachable). */
  const handleRetryVerify = async () => {
    if (!staged) return;
    setRetrying(true);
    setError(null);
    // A new check may find different vulnerabilities: the admin accepts them again.
    setAcceptVulns(false);
    try {
      const res = await apiFetch(`${apiBase()}/admin/mcp-custom/uploads/${staged.upload_id}/verify`, { method: "POST" });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      setStaged((await res.json()) as StagedUpload);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setRetrying(false);
    }
  };

  const handleFile = async (file: File) => {
    if (!file) return;
    if (file.size > maxMb * 1024 * 1024) {
      setError(`Il file supera il limite massimo di ${maxMb} MB.`);
      return;
    }
    setError(null);
    setUploading(true);
    try {
      const formData = new FormData();
      formData.append("file", file);
      if (plugin) formData.append("plugin", plugin);
      const res = await apiFetch(`${apiBase()}/admin/mcp-custom/uploads`, {
        method: "POST",
        body: formData,
      });
      if (!res.ok) {
        let msg = `HTTP ${res.status}`;
        try {
          const body = await res.json();
          if (body?.detail?.message) msg = body.detail.message;
          else if (body?.detail) msg = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
        } catch {
          // non-JSON response
        }
        throw new Error(msg);
      }
      const data: StagedUpload = await res.json();
      setStaged(data);
      if (data.status === "needs_manifest") {
        setFormSlug(data.suggested_slug || "");
        setFormName(data.suggested_slug ? data.suggested_slug.replace(/_/g, " ").toUpperCase() : "");
        setFormDesc("Server MCP personalizzato caricato internamente");
        setFormVersion("1.0.0");
        setFormCredMode("none");
        setFormFields([]);
      }
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setUploading(false);
    }
  };

  const handleSaveManifest = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!staged) return;
    setSavingManifest(true);
    setError(null);
    try {
      const payload = {
        aion_mcp: 1,
        slug: formSlug.trim(),
        name: formName.trim(),
        description: formDesc.trim(),
        version: formVersion.trim(),
        runtime: "python",
        entrypoint: staged.entrypoint || "server.py",
        credentials: {
          mode: formCredMode,
          fields: formCredMode !== "none" ? formFields : [],
        },
      };
      const res = await apiFetch(`${apiBase()}/admin/mcp-custom/uploads/${staged.upload_id}/manifest`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!res.ok) {
        let msg = `HTTP ${res.status}`;
        try {
          const body = await res.json();
          if (body?.detail?.errors) msg = body.detail.errors.join(", ");
          else if (body?.detail?.message) msg = body.detail.message;
        } catch {
          // non-JSON
        }
        throw new Error(msg);
      }
      const updated: StagedUpload = await res.json();
      setStaged(updated);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSavingManifest(false);
    }
  };

  const handleActivate = async () => {
    if (!staged) return;
    setActivating(true);
    setError(null);
    try {
      const res = await apiFetch(`${apiBase()}/admin/mcp-custom/uploads/${staged.upload_id}/activate`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        // The disclaimer text as shown, and its language, go into the audit event of
        // the acceptance (with its SHA-256): evidence of what the admin read.
        body: JSON.stringify({
          replace_same_version: replaceSameVersion,
          accept_vulnerabilities: acceptVulns,
          disclaimer_text: acceptVulns ? t("admin_hub.custom_upload.vuln_disclaimer") : null,
          disclaimer_locale: acceptVulns ? getLocale() : null,
        }),
      });
      if (!res.ok) {
        let msg = `HTTP ${res.status}`;
        try {
          const body = await res.json();
          if (body?.detail?.message) msg = body.detail.message;
          else if (body?.detail) msg = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
        } catch {
          // non-JSON
        }
        throw new Error(msg);
      }
      // The install runs in the background: the poll above follows it to the end.
      setStaged((await res.json()) as StagedUpload);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setActivating(false);
    }
  };

  const handleDiscard = async () => {
    if (staged) {
      try {
        await apiFetch(`${apiBase()}/admin/mcp-custom/uploads/${staged.upload_id}`, { method: "DELETE" });
      } catch {
        // silent cleanup
      }
    }
    setStaged(null);
    setError(null);
  };

  const addCredField = () => {
    setFormFields((prev) => [
      ...prev,
      {
        key: "",
        label: "",
        secret: true,
        required: true,
      },
    ]);
  };

  const removeCredField = (index: number) => {
    setFormFields((prev) => prev.filter((_, i) => i !== index));
  };

  const updateCredField = (index: number, patch: Partial<CredentialField>) => {
    setFormFields((prev) => prev.map((f, i) => (i === index ? { ...f, ...patch } : f)));
  };

  if (guideOpen) return <CustomMcpGuideDialog onClose={() => setGuideOpen(false)} />;

  // Closing the dialog discards an upload that was not installed. During the install
  // it only closes: the install goes on and the server appears in the Hub when active.
  const close = () => {
    if (staged && staged.status !== "installing") void handleDiscard();
    onClose();
  };

  // ── Step 1: drop zone (nothing uploaded yet) ──────────────────────────────
  if (!staged) {
    return (
      <Dialog
        title={t(`${k}.title`)}
        description={t(`${k}.subtitle`)}
        icon={<Upload />}
        closeLabel={t(`${k}.close`)}
        onClose={close}
        className="max-w-xl"
      >
        <div className="flex flex-col gap-4 pt-2">
          {error && <ErrorBanner message={error} />}
          <div
            onDragOver={(e) => {
              e.preventDefault();
              setDragOver(true);
            }}
            onDragLeave={() => setDragOver(false)}
            onDrop={(e) => {
              e.preventDefault();
              setDragOver(false);
              const file = e.dataTransfer.files?.[0];
              if (file) void handleFile(file);
            }}
            onClick={() => fileInputRef.current?.click()}
            onKeyDown={(e) => {
              if (e.key === "Enter" || e.key === " ") {
                e.preventDefault();
                fileInputRef.current?.click();
              }
            }}
            role="button"
            tabIndex={0}
            aria-label={t(`${k}.drop_prompt`)}
            className={cn(
              "focus-ring flex cursor-pointer flex-col items-center justify-center rounded-2xl border-2 border-dashed px-6 py-10 text-center transition-colors",
              dragOver ? "border-foreground bg-secondary/60" : "border-border hover:border-foreground/30 hover:bg-secondary/30",
              uploading && "pointer-events-none opacity-60",
            )}
          >
            <input
              id={fileInputId}
              ref={fileInputRef}
              type="file"
              accept=".zip,.py"
              className="hidden"
              onChange={(e) => {
                const file = e.target.files?.[0];
                if (file) void handleFile(file);
              }}
            />
            {uploading ? (
              <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" aria-hidden />
            ) : (
              <Upload className="h-6 w-6 text-muted-foreground" aria-hidden />
            )}
            <p className="mt-3 text-sm font-medium">{uploading ? t(`${k}.uploading`) : t(`${k}.drop_prompt`)}</p>
            <p className="mt-1 text-xs text-muted-foreground">{t(`${k}.drop_hint`, { maxMb })}</p>
          </div>
          <div className="flex items-center justify-between">
            <button type="button" className={cn(ghostBtn, "-ml-3")} onClick={() => setGuideOpen(true)}>
              <BookOpen className="h-4 w-4" aria-hidden />
              {t(`${k}.guide_btn`)}
            </button>
            <button type="button" className={ghostBtn} onClick={onClose}>
              {t(`${k}.discard_btn`)}
            </button>
          </div>
        </div>
      </Dialog>
    );
  }

  // ── Step 2: review. One checklist row per phase of the verification, in the
  // order the backend runs them (src/mcp_custom/verify.py). Details appear under
  // a row only when they need the admin's attention.
  const b = staged.build ?? {};
  const scan = b.vulnerabilities ?? null;
  const ready = staged.status === "ready";
  const failed = staged.status === "verify_failed";
  const installing = staged.status === "installing";
  const installFailed = staged.status === "install_failed";
  // The disclaimer is asked at the Install click (and again for a retry after a failure).
  const mustAccept = (ready || installFailed) && needsVulnAcceptance(scan);
  // The requirements.txt warning is replaced by the localized notice in the libraries row.
  const otherWarnings = staged.warnings.filter((w) => !w.startsWith("requirements.txt is missing"));

  const pkgState: RowState = staged.status === "invalid" ? "failed" : staged.status === "needs_manifest" ? "warn" : "done";
  const libsRaw = mergeStates(phaseState(staged, "resolve"), phaseState(staged, "vulnerabilities"));
  const libsState: RowState = libsRaw === "done" && needsVulnAcceptance(scan) ? "warn" : libsRaw;
  const installState = phaseState(staged, "dependencies");
  const probeState = mergeStates(phaseState(staged, "probe"), phaseState(staged, "activate"));
  const installedCount = scan?.packages.length ?? staged.requirements.length;
  const vulnCount = scan?.vulnerabilities.length ?? 0;

  const libsSummary = (() => {
    if (libsState === "pending") return t(`${k}.state_waiting`);
    if (libsState === "running") return b.step === "resolve" ? t(`${k}.verify_step_resolve`) : t(`${k}.verify_step_vulns`);
    if (libsState === "failed") return t(`${k}.libs_failed`);
    if (!scan) return t(`${k}.vuln_short_not_checked`);
    if (scan.status === "no_packages") return t(`${k}.vuln_short_none`);
    if (scan.status === "clean") return t(`${k}.vuln_short_clean`);
    if (scan.status === "unknown") return t(`${k}.vuln_short_unknown`);
    return t(`${k}.vuln_short_found`, { count: vulnCount });
  })();

  /** Error message and log of the phase that failed, shown under that row. */
  const failureDetail = (
    <div className="flex flex-col gap-1.5">
      <p className="text-xs text-destructive">{b.error}</p>
      {b.log && <LogDetails label={t(`${k}.verify_log`)} log={b.log} />}
    </div>
  );

  return (
    <Dialog
      title={staged.manifest?.name || staged.original_filename}
      description={
        staged.manifest ? (
          <span className="font-mono text-xs">
            {staged.manifest.slug} · v{staged.manifest.version}
            {staged.update_of && ` · ${t(`${k}.update_of`, { version: staged.update_of.current_version })}`}
          </span>
        ) : (
          staged.original_filename
        )
      }
      icon={<Package />}
      closeLabel={t(`${k}.close`)}
      onClose={close}
      className="max-w-2xl"
    >
      <div className="flex flex-col gap-4 pt-2">
        {error && <ErrorBanner message={error} />}

        <ol className="flex max-h-[58vh] flex-col divide-y divide-border overflow-y-auto rounded-2xl border border-border px-4 py-1">
          {/* 1. Package content: structure, manifest, environment variables */}
          <CheckRow
            state={pkgState}
            title={t(`${k}.row_package`)}
            summary={
              pkgState === "failed"
                ? t(`${k}.pkg_invalid`)
                : pkgState === "warn"
                  ? t(`${k}.pkg_needs_manifest`)
                  : t(`${k}.pkg_ok`, { count: staged.files.length })
            }
          >
            {staged.errors.length > 0 && (
              <ul className="flex list-inside list-disc flex-col gap-0.5 text-xs text-destructive">
                {staged.errors.map((err) => (
                  <li key={err}>{err}</li>
                ))}
              </ul>
            )}
            {otherWarnings.length > 0 && (
              <ul className="flex list-inside list-disc flex-col gap-0.5 text-xs text-warning">
                {otherWarnings.map((w) => (
                  <li key={w}>{w}</li>
                ))}
              </ul>
            )}
            {staged.status === "needs_manifest" && (
              <form onSubmit={handleSaveManifest} className="flex flex-col gap-3 pt-1">
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <label className="flex flex-col gap-1">
                    <span className={labelCls}>{t(`${k}.name`)}</span>
                    <input type="text" value={formName} onChange={(e) => setFormName(e.target.value)} placeholder="CRM Interno" required className={inputCls} />
                  </label>
                  <label className="flex flex-col gap-1">
                    <span className={labelCls}>{t(`${k}.slug`)}</span>
                    <input
                      type="text"
                      value={formSlug}
                      onChange={(e) => setFormSlug(e.target.value.toLowerCase())}
                      placeholder="crm_interno"
                      required
                      pattern="^[a-z][a-z0-9_]{2,40}$"
                      title={t(`${k}.slug_hint`)}
                      className={cn(inputCls, "font-mono")}
                    />
                  </label>
                </div>
                <label className="flex flex-col gap-1">
                  <span className={labelCls}>{t(`${k}.description`)}</span>
                  <input type="text" value={formDesc} onChange={(e) => setFormDesc(e.target.value)} required className={inputCls} />
                </label>
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <label className="flex flex-col gap-1">
                    <span className={labelCls}>{t(`${k}.version`)}</span>
                    <input type="text" value={formVersion} onChange={(e) => setFormVersion(e.target.value)} required placeholder="1.0.0" className={cn(inputCls, "font-mono")} />
                  </label>
                  <label className="flex flex-col gap-1">
                    <span className={labelCls}>{t(`${k}.cred_mode`)}</span>
                    <select
                      value={formCredMode}
                      onChange={(e) => setFormCredMode(e.target.value as "none" | "org_shared" | "per_user")}
                      className={inputCls}
                    >
                      <option value="none">{t(`${k}.cred_none`)}</option>
                      <option value="org_shared">{t(`${k}.cred_org_shared`)}</option>
                      <option value="per_user">{t(`${k}.cred_per_user`)}</option>
                    </select>
                  </label>
                </div>
                {formCredMode !== "none" && (
                  <div className="flex flex-col gap-2">
                    <span className={labelCls}>{t(`${k}.cred_fields`)}</span>
                    {formFields.map((f, idx) => (
                      <div key={idx} className="flex items-center gap-2">
                        <input
                          type="text"
                          placeholder={t(`${k}.field_key`)}
                          aria-label={t(`${k}.field_key`)}
                          value={f.key}
                          onChange={(e) => updateCredField(idx, { key: e.target.value.toUpperCase() })}
                          className={cn(inputCls, "flex-1 font-mono uppercase")}
                        />
                        <input
                          type="text"
                          placeholder={t(`${k}.field_label`)}
                          aria-label={t(`${k}.field_label`)}
                          value={f.label}
                          onChange={(e) => updateCredField(idx, { label: e.target.value })}
                          className={cn(inputCls, "flex-1")}
                        />
                        <button
                          type="button"
                          onClick={() => removeCredField(idx)}
                          aria-label={t(`${k}.remove_field`)}
                          className="focus-ring grid h-9 w-9 shrink-0 place-items-center rounded-xl text-muted-foreground transition-colors hover:bg-secondary hover:text-destructive"
                        >
                          <Trash2 className="h-4 w-4" aria-hidden />
                        </button>
                      </div>
                    ))}
                    <button type="button" onClick={addCredField} className={cn(ghostBtn, "-ml-3 self-start")}>
                      <Plus className="h-4 w-4" aria-hidden /> {t(`${k}.add_cred_field`)}
                    </button>
                  </div>
                )}
                <button type="submit" disabled={savingManifest} className={cn(solidBtn, "self-end")}>
                  {savingManifest && <Loader2 className="h-4 w-4 animate-spin" aria-hidden />}
                  {t(`${k}.save_manifest`)}
                </button>
              </form>
            )}
            {staged.files.length > 0 && (
              <details className="group text-xs text-muted-foreground">
                <summary className="cursor-pointer select-none hover:text-foreground">{t(`${k}.files_in_package`, { count: staged.files.length })}</summary>
                <ul className="mt-1.5 flex max-h-32 flex-col overflow-y-auto font-mono text-[11px]">
                  {staged.files.map((f) => (
                    <li key={f.path} className="flex justify-between gap-4 py-0.5">
                      <span className="truncate">{f.path}</span>
                      <span className="shrink-0 tabular-nums">{(f.size / 1024).toFixed(1)} KB</span>
                    </li>
                  ))}
                </ul>
              </details>
            )}
          </CheckRow>

          {/* 2. Libraries: full list resolved by pip, checked against OSV BEFORE installing */}
          <CheckRow state={libsState} title={t(`${k}.row_libs`)} summary={libsSummary}>
            {staged.requirements_inferred ? (
              <p className="text-xs text-warning">{t(`${k}.req_inferred`, { libs: staged.requirements.join(", ") })}</p>
            ) : staged.requirements.length > 0 ? (
              <p className="text-xs text-muted-foreground">
                {t(`${k}.req_declared`)} <span className="font-mono text-foreground">{staged.requirements.join(", ")}</span>
              </p>
            ) : null}
            {libsState === "failed" && failureDetail}
            {scan && (scan.status === "vulnerable" || scan.status === "unknown") && <VulnerabilityList scan={scan} />}
          </CheckRow>

          {/* 3. Install inside the build jail, pinned to the checked versions: only after
              the Install click (and the disclaimer, when required). */}
          <CheckRow
            state={installState}
            title={t(`${k}.row_install`)}
            summary={
              installState === "running"
                ? t(`${k}.verify_step_deps`)
                : installState === "failed"
                  ? t(`${k}.step_failed`)
                  : installState === "done"
                    ? staged.requirements.length > 0
                      ? t(`${k}.install_done`, { count: installedCount })
                      : t(`${k}.install_none`)
                    : ready || installFailed
                      ? t(`${k}.after_install_click`)
                      : t(`${k}.state_waiting`)
            }
          >
            {installState === "failed" && failureDetail}
          </CheckRow>

          {/* 4. Test start in the runtime jail: MCP handshake + list_tools */}
          <CheckRow
            state={probeState}
            title={t(`${k}.row_probe`)}
            summary={
              probeState === "running"
                ? b.step === "activate"
                  ? t(`${k}.step_activate`)
                  : t(`${k}.verify_step_probe`)
                : probeState === "failed"
                  ? t(`${k}.step_failed`)
                  : probeState === "done"
                    ? t(`${k}.probe_tools`, { count: b.tools?.length ?? 0 })
                    : ready || installFailed
                      ? t(`${k}.after_install_click`)
                      : t(`${k}.state_waiting`)
            }
          >
            {probeState === "failed" && failureDetail}
            {(b.tools?.length ?? 0) > 0 && (
              <ul className="flex flex-col gap-1 text-xs">
                {(b.tools ?? []).map((tool) => (
                  <li key={tool.name} className="flex flex-wrap gap-x-2">
                    <code className="font-mono font-medium text-foreground">{tool.name}</code>
                    {tool.description && <span className="text-muted-foreground">{tool.description}</span>}
                  </li>
                ))}
              </ul>
            )}
          </CheckRow>
        </ol>

        {/* Only the exception is worth a line: running without the container jail. */}
        {config && !config.sandbox_available && (
          <p className="flex items-start gap-2 text-xs text-warning">
            <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden />
            {t(`${k}.unsandboxed_warning`)}
          </p>
        )}

        {staged.update_of?.same_version && (
          <label className="flex items-start gap-2.5 text-sm">
            <input
              type="checkbox"
              checked={replaceSameVersion}
              onChange={(e) => setReplaceSameVersion(e.target.checked)}
              className="mt-0.5 h-4 w-4 shrink-0 accent-foreground"
            />
            <span>{t(`${k}.same_version_confirm`, { version: staged.manifest?.version || "" })}</span>
          </label>
        )}

        {/* Mandatory acceptance of responsibility when vulnerabilities were found or not checked. */}
        {mustAccept && (
          <label className="flex items-start gap-3 rounded-2xl border border-destructive/35 bg-destructive/8 p-4 text-sm leading-relaxed">
            <input
              type="checkbox"
              checked={acceptVulns}
              onChange={(e) => setAcceptVulns(e.target.checked)}
              className="mt-1 h-4 w-4 shrink-0 accent-destructive"
            />
            <span>{t(`${k}.vuln_disclaimer`)}</span>
          </label>
        )}

        <div className="flex items-center justify-between gap-3 border-t border-border pt-4">
          <button type="button" onClick={close} className={cn(ghostBtn, "-ml-3")}>
            {t(`${k}.discard_btn`)}
          </button>
          {failed && (
            <button type="button" onClick={() => void handleRetryVerify()} disabled={retrying} className={outlineBtn}>
              {retrying ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden /> : <RotateCcw className="h-4 w-4" aria-hidden />}
              {t(`${k}.verify_retry`)}
            </button>
          )}
          {(ready || installFailed || installing) && (
            <button
              type="button"
              onClick={handleActivate}
              disabled={
                activating ||
                installing ||
                (staged.update_of?.same_version && !replaceSameVersion) ||
                (mustAccept && !acceptVulns)
              }
              className={solidBtn}
            >
              {(activating || installing) && <Loader2 className="h-4 w-4 animate-spin" aria-hidden />}
              {activating || installing
                ? t(`${k}.activating`)
                : installFailed
                  ? t(`${k}.install_retry`)
                  : t(`${k}.activate_btn`)}
            </button>
          )}
        </div>
      </div>
    </Dialog>
  );
}
/**
 * True when activating needs the admin's explicit risk acceptance: the dependency
 * check found known vulnerabilities, could not run, or never ran (upload verified by
 * an older AION). Mirrors ``vulnscan.requires_acceptance`` on the backend, which
 * enforces the same rule (the button state here is only a convenience).
 */
function needsVulnAcceptance(scan: VulnerabilityScan | null | undefined): boolean {
  if (!scan) return true;
  return scan.status === "vulnerable" || scan.status === "unknown";
}

/** Order of the severity labels published by OSV/GitHub advisories, worst first. */
const SEVERITY_RANK: Record<string, number> = { MALICIOUS: -1, CRITICAL: 0, HIGH: 1, MODERATE: 2, MEDIUM: 2, LOW: 3, UNKNOWN: 4 };

/** Visual state of one verification phase in the checklist. */
type RowState = "done" | "running" | "failed" | "warn" | "pending";

/** Backend phases, in execution order (src/mcp_custom/verify.py): the first two are the
 * automatic analysis, the others run only after the Install click. */
const PHASES = ["resolve", "vulnerabilities", "dependencies", "probe", "activate"] as const;
type Phase = (typeof PHASES)[number];

/**
 * State of one backend phase, derived from ``build.status`` + ``build.step``.
 * Analysis (``running``/``failed``/``ok``) covers resolve + vulnerabilities; the
 * install (``installing``/``install_failed``) covers the rest. Within a running stage
 * the phases before ``step`` are done, the current one runs (or failed, ``step`` stays
 * on the failed phase), later ones wait.
 */
function phaseState(staged: StagedUpload, phase: Phase): RowState {
  if (staged.status === "invalid" || staged.status === "needs_manifest") return "pending";
  const b = staged.build ?? {};
  const analysis = phase === "resolve" || phase === "vulnerabilities";
  const inStage = (status: "running" | "failed" | "installing" | "install_failed", fallback: Phase): RowState => {
    const current = PHASES.indexOf((b.step as Phase) ?? fallback);
    const idx = PHASES.indexOf(phase);
    if (idx < current) return "done";
    if (idx > current) return "pending";
    return status === "failed" || status === "install_failed" ? "failed" : "running";
  };
  if (b.status === "ok") return analysis ? "done" : "pending";
  if (b.status === "installing" || b.status === "install_failed") {
    return analysis ? "done" : inStage(b.status, "dependencies");
  }
  if (b.status === "running" || b.status === "failed") {
    return analysis ? inStage(b.status, "resolve") : "pending";
  }
  return "pending";
}

/** One row covering two backend phases (resolution + vulnerability check). */
function mergeStates(a: RowState, b: RowState): RowState {
  if (a === "failed" || b === "failed") return "failed";
  if (a === "running" || b === "running") return "running";
  if (a === "done" && b === "done") return "done";
  return "pending";
}

const STATE_TONE: Record<RowState, string> = {
  done: "text-muted-foreground",
  running: "text-muted-foreground",
  failed: "text-destructive",
  warn: "text-warning",
  pending: "text-muted-foreground/70",
};

/** Leading icon of a checklist row; the state is also announced as text. */
function StateIcon({ state }: { state: RowState }) {
  const t = useT();
  const cls = "h-[18px] w-[18px]";
  return (
    <span className="flex h-5 items-center" title={t(`admin_hub.custom_upload.state_${state}`)}>
      {state === "done" && <CheckCircle2 className={cn(cls, "text-success")} aria-hidden />}
      {state === "running" && <Loader2 className={cn(cls, "animate-spin text-foreground")} aria-hidden />}
      {state === "failed" && <XCircle className={cn(cls, "text-destructive")} aria-hidden />}
      {state === "warn" && <AlertTriangle className={cn(cls, "text-warning")} aria-hidden />}
      {state === "pending" && <Circle className={cn(cls, "text-muted-foreground/40")} aria-hidden />}
      <span className="sr-only">{t(`admin_hub.custom_upload.state_${state}`)}</span>
    </span>
  );
}

/**
 * One phase of the verification: status icon, title, one-line outcome on the right
 * and, below, the details that need the admin (errors, lists, the manifest form).
 */
function CheckRow({ state, title, summary, children }: { state: RowState; title: string; summary: string; children?: ReactNode }) {
  return (
    <li className="grid grid-cols-[1.25rem_minmax(0,1fr)] gap-x-3 py-3.5">
      <StateIcon state={state} />
      <div className="flex min-w-0 flex-col gap-2.5">
        <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-0.5">
          <p className={cn("text-sm font-medium", state === "pending" ? "text-muted-foreground" : "text-foreground")}>{title}</p>
          <p className={cn("text-xs", STATE_TONE[state])}>{summary}</p>
        </div>
        {children}
      </div>
    </li>
  );
}

/** Error of the upload request itself (not of the verification), shown above everything. */
function ErrorBanner({ message }: { message: string }) {
  return (
    <p role="alert" className="flex items-start gap-2.5 rounded-xl bg-destructive/10 px-3.5 py-2.5 text-sm text-destructive">
      <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
      <span className="flex-1 whitespace-pre-line">{message}</span>
    </p>
  );
}

/** Collapsible output of the build / probe containers. */
function LogDetails({ label, log }: { label: string; log: string }) {
  return (
    <details className="text-xs text-muted-foreground">
      <summary className="cursor-pointer select-none hover:text-foreground">{label}</summary>
      <pre className="mt-1.5 max-h-48 overflow-auto whitespace-pre-wrap rounded-lg bg-background p-2.5 font-mono text-[10.5px] leading-relaxed">{log}</pre>
    </details>
  );
}

/**
 * Findings of the dependency check, under the "Libraries" row: a one-line headline,
 * the malicious packages (never blocked, but impossible to miss) and the advisories
 * sorted by severity, each with its fixed version. Shown for "vulnerable" and
 * "unknown" results; the disclaimer itself sits above the footer.
 */
function VulnerabilityList({ scan }: { scan: VulnerabilityScan }) {
  const t = useT();
  const k = "admin_hub.custom_upload";
  const vulns = [...scan.vulnerabilities].sort(
    (a, b) => (SEVERITY_RANK[a.severity] ?? 4) - (SEVERITY_RANK[b.severity] ?? 4),
  );
  const affected = new Set(vulns.map((v) => `${v.package}==${v.version}`)).size;
  const malicious = [...new Set(vulns.filter((v) => v.malicious).map((v) => `${v.package} ${v.version}`))];

  if (scan.status === "unknown") {
    return (
      <div className="flex flex-col gap-1 text-xs">
        <p className="text-warning">{t(`${k}.vuln_unknown`)}</p>
        {scan.error && <p className="font-mono text-[11px] text-muted-foreground">{scan.error}</p>}
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-2 text-xs">
      <p className="text-muted-foreground">{t(`${k}.vuln_found`, { count: vulns.length, packages: affected, total: scan.packages.length })}</p>
      {malicious.length > 0 && (
        <p className="flex items-start gap-2 rounded-lg bg-destructive px-3 py-2 font-medium text-destructive-foreground">
          <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden />
          {t(`${k}.vuln_malicious`, { packages: malicious.join(", ") })}
        </p>
      )}
      <ul className="flex max-h-64 flex-col divide-y divide-border/70 overflow-y-auto rounded-xl border border-border">
        {vulns.map((v) => (
          <li key={`${v.package}-${v.id}`} className="grid grid-cols-[5.5rem_minmax(0,1fr)] gap-x-3 px-3 py-2">
            <span
              className={cn(
                "h-fit w-fit rounded px-1.5 py-0.5 text-[10px] font-semibold tracking-wide",
                v.malicious || v.severity === "CRITICAL" || v.severity === "HIGH"
                  ? "bg-destructive text-destructive-foreground"
                  : v.severity === "MODERATE" || v.severity === "MEDIUM"
                    ? "bg-warning/20 text-warning"
                    : "bg-secondary text-muted-foreground",
              )}
            >
              {v.malicious ? t(`${k}.vuln_malicious_badge`) : v.severity}
            </span>
            <div className="flex min-w-0 flex-col gap-0.5">
              <p className="flex flex-wrap items-baseline gap-x-2">
                <code className="font-mono font-medium text-foreground">
                  {v.package} {v.version}
                </code>
                <a href={v.url} target="_blank" rel="noreferrer" className="font-mono text-[11px] text-muted-foreground underline underline-offset-2 hover:text-foreground">
                  {v.aliases.find((a) => a.startsWith("CVE-")) ?? v.id}
                </a>
              </p>
              {v.summary && <p className="text-muted-foreground">{v.summary}</p>}
              <p className="text-muted-foreground">
                {v.fixed.length > 0 ? t(`${k}.vuln_fixed_in`, { versions: v.fixed.join(", ") }) : t(`${k}.vuln_no_fix`)}
              </p>
            </div>
          </li>
        ))}
      </ul>
    </div>
  );
}
