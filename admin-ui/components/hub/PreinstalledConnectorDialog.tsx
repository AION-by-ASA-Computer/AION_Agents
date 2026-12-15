"use client";

/**
 * Simplified "Configure" dialog for preinstalled catalog connectors (Gmail, Microsoft 365).
 *
 * Preinstalled connectors (`preinstalled: true` in config_std/mcp_connector_catalog.yaml,
 * backend in src/mcp_preinstalled.py) have a fixed runtime and credential model
 * (one OAuth account per user), so the generic ConfigDialog fields (command, args,
 * connection type, env variables, credential schema) are hidden. The admin only:
 *   1. follows the step-by-step guide of the row's `setup_guide.provider`
 *      (`google` or `microsoft`; generic, works for any company account);
 *   2. for Microsoft, picks the account type (sign-in authority, `oauth_config.tenant`);
 *   3. pastes Client ID / Client secret of their own OAuth app;
 *   4. optionally adds OAuth scopes on top of the catalog ones (`extra_scopes`);
 *   5. chooses who can use the connector.
 * Saving goes through the same `hub.saveConfig()` as the full dialog.
 * See docs/mcp/gmail-setup.md and docs/mcp/microsoft-365.md.
 */

import { useState } from "react";
import {
  BookOpen,
  Briefcase,
  Building2,
  Check,
  CheckCircle2,
  ChevronDown,
  Copy,
  ExternalLink,
  EyeOff,
  KeyRound,
  Loader2,
  Lock,
  Plus,
  ShieldCheck,
  ToggleRight,
  TriangleAlert,
  User,
  X,
} from "lucide-react";
import { cn } from "@/lib/cn";
import { Dialog } from "@/components/profiles/Dialog";
import { ghostBtn, inputCls, outlineBtn, solidBtn } from "@/components/ui/classes";
import { defaultOAuthRedirectUri } from "@/lib/mcpOAuthSetup";
import { useCanWrite } from "@/lib/auth/admin-access";
import type { Hub } from "@/components/hub/useHub";
import { Shot, rich, type Mark } from "@/components/sso/MicrosoftSsoGuide";

type GuideApi = { name: string; url?: string };
type SetupGuide = { provider?: string; enable_apis?: GuideApi[] };

const AVAILABILITY: { id: "hidden" | "optional" | "required"; icon: typeof Lock }[] = [
  { id: "hidden", icon: EyeOff },
  { id: "optional", icon: ToggleRight },
  { id: "required", icon: Lock },
];

/** Google Cloud console pages linked by the guide (stable public URLs). */
const GOOGLE_LINKS = {
  project: "https://console.cloud.google.com/projectcreate",
  branding: "https://console.cloud.google.com/auth/branding",
  audience: "https://console.cloud.google.com/auth/audience",
  scopes: "https://console.cloud.google.com/auth/scopes",
  clients: "https://console.cloud.google.com/auth/clients/create",
};

/** Microsoft Entra admin center: list of app registrations (the guide starts here). */
const ENTRA_APPS_URL = "https://entra.microsoft.com/#view/Microsoft_AAD_RegisteredApps/ApplicationsListBlade";
const GRAPH_PREFIX = "https://graph.microsoft.com/";

/**
 * Microsoft account types offered to the admin, mapped to the sign-in authority
 * (`oauth_config.tenant`, applied by `with_microsoft_tenant` in the backend).
 * `common` is not offered: refresh tokens of personal accounts issued on it are
 * rejected, so personal accounts get their own `consumers` choice.
 */
type MsKind = "organizations" | "single" | "consumers";
const MS_KINDS: { id: MsKind; icon: typeof Lock }[] = [
  { id: "organizations", icon: Briefcase },
  { id: "single", icon: Building2 },
  { id: "consumers", icon: User },
];

/** Highlight boxes (in % of the image) over the Entra screenshots in public/. */
const REGISTER_MARKS: Mark[] = [
  { n: 2, x: 22.8, y: 34.2, w: 33.6, h: 3.6 },
  { n: 3, x: 22.8, y: 54.7, w: 50.5, h: 3.8 },
  { x: 22.8, y: 96.4, w: 7.4, h: 3.4 },
];
const ACCOUNTS_MARKS: Mark[] = [
  { x: 0.5, y: 25.8, w: 31.5, h: 20 },
  { x: 67.3, y: 1.3, w: 17.6, h: 20 },
  { n: 2, x: 34.8, y: 60, w: 61, h: 16.5 },
];
// API permissions page + "Request API permissions" panel: add (5), admin consent (6).
const PERMISSIONS_MARKS: Mark[] = [
  { x: 0.3, y: 48.9, w: 16.3, h: 4.5 },
  { n: 5, x: 17.8, y: 18.5, w: 11.7, h: 3.7 },
  { n: 6, x: 29.9, y: 18.5, w: 17.6, h: 3.7 },
  { x: 49.9, y: 11.4, w: 24, h: 11.7 },
  { x: 49.7, y: 45.3, w: 49.4, h: 3.5 },
];
const SECRET_MARKS: Mark[] = [
  { n: 4, x: 14.6, y: 37.6, w: 13.9, h: 3.8 },
  { x: 35.3, y: 37.6, w: 6, h: 2.8 },
  { x: 29.8, y: 46, w: 8.6, h: 4.2 },
  { x: 70.6, y: 95.4, w: 5.3, h: 3.4 },
];

/**
 * Google Cloud screenshots shared with the Google SSO guide (public/sso-guide), with the
 * boxes renumbered on the Gmail guide steps. Captions reuse `admin_users.sso_guide_google.c*`.
 */
const G_NEW_PROJECT: Mark[] = [{ n: 1, x: 2, y: 25.4, w: 30, h: 3.8 }, { x: 2, y: 44.3, w: 3.3, h: 3.3 }];
const G_APP_INFO: Mark[] = [{ n: 3, x: 19.6, y: 22.1, w: 27.1, h: 3.8 }, { x: 19.6, y: 30.7, w: 27.1, h: 4.2 }, { x: 19.6, y: 39.8, w: 3.8, h: 3.4 }];
const G_AUDIENCE: Mark[] = [{ x: 19.4, y: 27.8, w: 6.3, h: 2.9 }, { x: 19.4, y: 41, w: 6.3, h: 2.9 }, { x: 19.2, y: 65.5, w: 3.8, h: 3.3 }];
const G_CLIENTS: Mark[] = [{ n: 5, x: 21.9, y: 9, w: 6.7, h: 3.4 }];
const G_CLIENT_FORM: Mark[] = [{ x: 16.9, y: 20.6, w: 29.3, h: 4.1 }, { x: 16.9, y: 27, w: 29.3, h: 3.7 }, { x: 16.9, y: 72.1, w: 26.5, h: 3.7 }, { x: 16.9, y: 96.2, w: 3.2, h: 3.3 }];
const G_CREATED: Mark[] = [{ n: 6, x: 43.4, y: 29.8, w: 48.4, h: 9.7 }, { x: 43.4, y: 62, w: 48.4, h: 6.2 }];

const sectionCls = "flex flex-col gap-3 rounded-2xl border border-border/70 p-4";
const labelCls = "mb-1.5 block text-xs font-medium text-muted-foreground";
const linkCls = "focus-ring inline-flex items-center gap-1 rounded-md font-medium underline underline-offset-2 hover:opacity-80";

/** Small copy-to-clipboard button with a 2 s "Copied" state. */
function CopyBtn({ text, label, copiedLabel }: { text: string; label: string; copiedLabel: string }) {
  const [done, setDone] = useState(false);
  return (
    <button
      type="button"
      className={cn(ghostBtn, "h-8 shrink-0 px-2.5 text-xs")}
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(text);
          setDone(true);
          window.setTimeout(() => setDone(false), 2000);
        } catch {
          /* clipboard unavailable (http): the value stays selectable */
        }
      }}
    >
      {done ? <Check className="h-3.5 w-3.5" aria-hidden /> : <Copy className="h-3.5 w-3.5" aria-hidden />}
      <span role="status">{done ? copiedLabel : label}</span>
    </button>
  );
}

function ExtLink({ href, children }: { href: string; children: React.ReactNode }) {
  return (
    <a href={href} target="_blank" rel="noopener noreferrer" className={linkCls}>
      {children}
      <ExternalLink className="h-3 w-3 opacity-70" aria-hidden />
    </a>
  );
}

export function PreinstalledConnectorDialog({ hub, connector }: { hub: Hub; connector: Record<string, unknown> }) {
  const { t, editing, editingPolicy, oauthConfig } = hub;
  const k = "admin_hub.preinstalled";
  const canWrite = useCanWrite("mcp");
  const redirectUri = defaultOAuthRedirectUri();
  const [newScope, setNewScope] = useState("");
  // "My organization only" stays selected while its tenant field is still empty.
  const [singleChosen, setSingleChosen] = useState(false);

  const title = String(connector.title || connector.id || editing?.name || "");
  const oauthBlock = (connector.oauth || {}) as { scopes?: string[]; setup_doc_url?: string; admin_setup_hint?: string };
  const baseScopes = (oauthBlock.scopes || []).map(String);
  const guide = (connector.setup_guide || {}) as SetupGuide;
  const docUrl = String(oauthBlock.setup_doc_url || connector.official_doc_url || "");
  const extraScopes = oauthConfig.extra_scopes || [];
  const allScopes = [...baseScopes, ...extraScopes.filter((s) => !baseScopes.includes(s))];

  const configured = Boolean(oauthConfig.client_id && (oauthConfig.client_secret || oauthConfig.client_secret_set));
  // Open the guide by default until the connector has been configured once.
  const [guideOpen, setGuideOpen] = useState(!configured);

  if (!editing || !editingPolicy) return null;

  const availability: "hidden" | "optional" | "required" = !editingPolicy.enabled
    ? "hidden"
    : hub.userMayDisable
      ? "optional"
      : "required";

  const setOauth = (patch: Partial<typeof oauthConfig>) => hub.setOauthConfig((prev) => ({ ...prev, ...patch }));

  /** Add one or more scopes typed by the admin (space or comma separated). */
  const addScopes = () => {
    const parts = newScope
      .split(/[\s,]+/)
      .map((s) => s.trim())
      .filter(Boolean);
    if (parts.length === 0) return;
    const next = [...extraScopes];
    for (const p of parts) if (!baseScopes.includes(p) && !next.includes(p)) next.push(p);
    setOauth({ extra_scopes: next });
    setNewScope("");
  };


  const googleGuide = guide.provider === "google";
  const microsoftGuide = guide.provider === "microsoft";
  const providerKey = microsoftGuide ? `${k}.microsoft` : k;
  const ms = (key: string, vars?: Record<string, string>) => t(`${k}.microsoft.${key}`, vars);
  /** Google Cloud screenshot with the caption of the SSO guide (`cap` = c1..c9). */
  const gShot = (src: string, cap: string, marks: Mark[], className?: string) => {
    const text = t(`admin_users.sso_guide_google.${cap}`);
    return <Shot src={src} alt={text} caption={text} marks={marks} className={cn("mt-2", className)} />;
  };

  // Current Microsoft account type, derived from the stored authority.
  const tenant = (oauthConfig.tenant || "").trim();
  const msKind: MsKind =
    tenant === "consumers"
      ? "consumers"
      : singleChosen || (tenant !== "" && tenant !== "common" && tenant !== "organizations")
        ? "single"
        : "organizations";
  const tenantMissing = microsoftGuide && msKind === "single" && !tenant;
  const pickMsKind = (id: MsKind) => {
    setSingleChosen(id === "single");
    if (id !== "single") setOauth({ tenant: id });
    else if (tenant === "consumers" || tenant === "organizations" || tenant === "common") setOauth({ tenant: "" });
  };
  // Graph scopes as Entra lists them (without the resource prefix).
  const entraScopes = allScopes.map((s) => (s.startsWith(GRAPH_PREFIX) ? s.slice(GRAPH_PREFIX.length) : s));
  const step = (n: number, heading: string, body: React.ReactNode) => (
    <li className="flex gap-3">
      <span className="mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-foreground text-xs font-semibold text-background">
        {n}
      </span>
      <div className="min-w-0 flex-1 text-sm leading-relaxed">
        <p className="font-semibold">{heading}</p>
        <div className="mt-1 text-muted-foreground">{body}</div>
      </div>
    </li>
  );

  const scopesBox = (
    <div className="mt-2 rounded-xl bg-background/70 p-3">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <code className="min-w-0 flex-1 whitespace-pre-wrap break-all font-mono text-xs text-foreground">{allScopes.join("\n")}</code>
        <CopyBtn text={allScopes.join("\n")} label={t(`${k}.copy`)} copiedLabel={t(`${k}.copied`)} />
      </div>
    </div>
  );

  const redirectBox = (
    <div className="mt-2 flex flex-wrap items-center gap-2 rounded-xl bg-background/70 p-3">
      <code className="min-w-0 flex-1 break-all font-mono text-xs text-foreground">{redirectUri}</code>
      <CopyBtn text={redirectUri} label={t(`${k}.copy`)} copiedLabel={t(`${k}.copied`)} />
    </div>
  );

  return (
    <Dialog title={title} closeLabel={t(`${k}.cancel`)} onClose={hub.closeConfig} className="max-w-3xl">
      <div className="flex flex-col gap-5">
        <div className="-mt-1 flex flex-wrap items-center justify-between gap-3">
          <p className="text-sm text-muted-foreground">{t(`${k}.subtitle`, { name: title })}</p>
          <span
            className={cn(
              "inline-flex items-center gap-1.5 rounded-md px-2 py-0.5 text-xs font-medium",
              configured ? "bg-success/12 text-success" : "bg-warning/12 text-warning",
            )}
          >
            {configured ? <CheckCircle2 className="h-3.5 w-3.5" aria-hidden /> : <KeyRound className="h-3.5 w-3.5" aria-hidden />}
            {configured ? t(`${k}.status_configured`) : t(`${k}.status_todo`)}
          </span>
        </div>

        <div className="max-h-[60vh] overflow-y-auto pr-1">
          <fieldset disabled={!canWrite} className="flex min-w-0 flex-col gap-4">
            {/* Step-by-step guide: collapsible, open until the first configuration. */}
            <section className="rounded-2xl bg-secondary/60 p-4">
              <button
                type="button"
                aria-expanded={guideOpen}
                onClick={() => setGuideOpen((v) => !v)}
                className="focus-ring flex w-full items-center justify-between gap-2 rounded-md text-left text-sm font-semibold"
              >
                <span className="flex items-center gap-2">
                  <BookOpen className="h-4 w-4 text-muted-foreground" aria-hidden />
                  {t(`${k}.guide_title`)}
                </span>
                <ChevronDown className={cn("h-4 w-4 transition-transform", guideOpen && "rotate-180")} aria-hidden />
              </button>

              {guideOpen && (
                <div className="mt-4 flex flex-col gap-4">
                  <p className="text-sm leading-relaxed text-muted-foreground">{t(`${k}.guide_intro`, { name: title })}</p>
                  {googleGuide ? (
                    <ol className="flex flex-col gap-4">
                      {step(
                        1,
                        t(`${k}.google.s1_title`),
                        <>
                          {t(`${k}.google.s1_body`)} <ExtLink href={GOOGLE_LINKS.project}>{t(`${k}.open_console`)}</ExtLink>
                          {gShot("google-new-project.png", "c1", G_NEW_PROJECT)}
                        </>,
                      )}
                      {step(
                        2,
                        t(`${k}.google.s2_title`),
                        <>
                          {t(`${k}.google.s2_body`)}
                          <ul className="mt-1.5 flex flex-col gap-1">
                            {(guide.enable_apis || []).map((api) => (
                              <li key={api.name}>
                                • {api.url ? <ExtLink href={api.url}>{api.name}</ExtLink> : <span className="font-medium text-foreground">{api.name}</span>}
                              </li>
                            ))}
                          </ul>
                        </>,
                      )}
                      {step(
                        3,
                        t(`${k}.google.s3_title`),
                        <>
                          <p>
                            {t(`${k}.google.s3_body`)} <ExtLink href={GOOGLE_LINKS.branding}>{t(`${k}.open_console`)}</ExtLink>
                          </p>
                          {gShot("google-app-info.png", "c3", G_APP_INFO)}
                          <p className="mt-3">
                            {t(`${k}.google.s3_audience`)} <ExtLink href={GOOGLE_LINKS.audience}>{t(`${k}.google.audience_link`)}</ExtLink>
                          </p>
                          {gShot("google-audience.png", "c4", G_AUDIENCE)}
                        </>,
                      )}
                      {step(
                        4,
                        t(`${k}.google.s4_title`),
                        <>
                          {t(`${k}.google.s4_body`)} <ExtLink href={GOOGLE_LINKS.scopes}>{t(`${k}.open_console`)}</ExtLink>
                          {scopesBox}
                          <p className="mt-2 rounded-xl border border-dashed border-border px-3 py-2">
                            <span className="font-medium text-foreground">{t(`${k}.your_choice`)}</span> {t(`${k}.google.s4_custom`)}
                          </p>
                        </>,
                      )}
                      {step(
                        5,
                        t(`${k}.google.s5_title`),
                        <>
                          {t(`${k}.google.s5_body`)} <ExtLink href={GOOGLE_LINKS.clients}>{t(`${k}.open_console`)}</ExtLink>
                          {redirectBox}
                          {gShot("google-clients.png", "c7", G_CLIENTS)}
                          {gShot("google-create-client.png", "c8", G_CLIENT_FORM)}
                          <p className="mt-2 flex items-start gap-2 rounded-xl bg-warning/10 px-3 py-2 text-foreground">
                            <TriangleAlert className="mt-0.5 h-3.5 w-3.5 shrink-0 text-warning" aria-hidden />
                            <span>{t(`${k}.google.redirect_note`)}</span>
                          </p>
                        </>,
                      )}
                      {step(
                        6,
                        t(`${k}.google.s6_title`),
                        <>
                          {t(`${k}.google.s6_body`)}
                          {gShot("google-client-created.png", "c9", G_CREATED, "max-w-sm")}
                        </>,
                      )}
                      {step(7, t(`${k}.google.s7_title`), t(`${k}.google.s7_body`))}
                    </ol>
                  ) : microsoftGuide ? (
                    <ol className="flex flex-col gap-5">
                      {step(
                        1,
                        ms("s1_title"),
                        <>
                          <p>
                            {rich(ms("s1_body"))} <ExtLink href={ENTRA_APPS_URL}>{ms("open_entra")}</ExtLink>
                          </p>
                          <p className="mt-2 flex items-start gap-2 rounded-xl bg-warning/10 px-3 py-2 text-foreground">
                            <TriangleAlert className="mt-0.5 h-3.5 w-3.5 shrink-0 text-warning" aria-hidden />
                            <span>{rich(ms("s1_warn"))}</span>
                          </p>
                        </>,
                      )}
                      {step(
                        2,
                        ms("s2_title"),
                        <div className="flex flex-col gap-2">
                          <p>{rich(ms("s2_body", { kind: ms(`kind_${msKind}`), entra: ms(`entra_${msKind}`) }))}</p>
                          <Shot src="entra-register-app.png" alt={ms("alt_register")} caption={ms("cap_register")} marks={REGISTER_MARKS} />
                          <p>{rich(ms("s2_existing"))}</p>
                          <Shot
                            dir="ms365-guide"
                            src="entra-supported-accounts.png"
                            alt={ms("alt_accounts")}
                            caption={ms("cap_accounts")}
                            marks={ACCOUNTS_MARKS}
                          />
                          <p className="rounded-xl border border-dashed border-border px-3 py-2">{rich(ms("s2_manifest"))}</p>
                        </div>,
                      )}
                      {step(
                        3,
                        ms("s3_title"),
                        <>
                          {rich(ms("s3_body"))}
                          {redirectBox}
                        </>,
                      )}
                      {step(
                        4,
                        ms("s4_title"),
                        <div className="flex flex-col gap-2">
                          <p>{rich(ms("s4_body"))}</p>
                          <Shot src="entra-client-secret.png" alt={ms("alt_secret")} caption={ms("cap_secret")} marks={SECRET_MARKS} />
                        </div>,
                      )}
                      {step(
                        5,
                        ms("s5_title"),
                        <>
                          {rich(ms("s5_body"))}
                          <div className="mt-2 rounded-xl bg-background/70 p-3">
                            <div className="flex flex-wrap items-start justify-between gap-2">
                              <code className="min-w-0 flex-1 whitespace-pre-wrap break-all font-mono text-xs text-foreground">{entraScopes.join("\n")}</code>
                              <CopyBtn text={entraScopes.join("\n")} label={t(`${k}.copy`)} copiedLabel={t(`${k}.copied`)} />
                            </div>
                          </div>
                          <Shot
                            dir="ms365-guide"
                            src="entra-api-permissions.png"
                            alt={ms("alt_permissions")}
                            caption={ms("cap_permissions")}
                            marks={PERMISSIONS_MARKS}
                            className="mt-2"
                          />
                          <p className="mt-2 rounded-xl border border-dashed border-border px-3 py-2">
                            <span className="font-medium text-foreground">{t(`${k}.your_choice`)}</span> {ms("s5_custom")}
                          </p>
                        </>,
                      )}
                      {step(6, ms("s6_title"), rich(ms("s6_body")))}
                      {step(7, ms("s7_title"), rich(ms("s7_body")))}
                      <p className="text-xs text-muted-foreground">{ms("shots_note")}</p>
                    </ol>
                  ) : (
                    // Generic fallback for preinstalled connectors without provider-specific steps.
                    <div className="flex flex-col gap-2 text-sm text-muted-foreground">
                      {oauthBlock.admin_setup_hint ? <p>{oauthBlock.admin_setup_hint}</p> : null}
                      <p className="font-medium text-foreground">{t(`${k}.redirect`)}</p>
                      {redirectBox}
                    </div>
                  )}
                  {docUrl ? (
                    <p className="text-sm">
                      <ExtLink href={docUrl}>{t(`${k}.official_docs`)}</ExtLink>
                    </p>
                  ) : null}
                </div>
              )}
            </section>

            {/* Microsoft only: which accounts may sign in (authority of the OAuth endpoints). */}
            {microsoftGuide ? (
              <section className={sectionCls}>
                <div>
                  <h3 className="text-sm font-semibold">{ms("account_title")}</h3>
                  <p className="mt-1 text-xs leading-relaxed text-muted-foreground">{ms("account_hint")}</p>
                </div>
                <div className="grid gap-2 sm:grid-cols-3" role="radiogroup" aria-label={ms("account_title")}>
                  {MS_KINDS.map(({ id, icon: Icon }) => {
                    const selected = msKind === id;
                    return (
                      <button
                        key={id}
                        type="button"
                        role="radio"
                        aria-checked={selected}
                        onClick={() => pickMsKind(id)}
                        className={cn(
                          "focus-ring flex flex-col gap-1 rounded-2xl border p-3.5 text-left transition-colors",
                          selected ? "border-foreground bg-secondary" : "border-border hover:border-foreground/30",
                        )}
                      >
                        <span className="flex items-center gap-2 text-sm font-semibold">
                          <Icon className="h-4 w-4 text-muted-foreground" aria-hidden />
                          {ms(`kind_${id}`)}
                        </span>
                        <span className="text-xs text-muted-foreground">{ms(`kind_${id}_hint`)}</span>
                      </button>
                    );
                  })}
                </div>
                {msKind === "single" ? (
                  <label className="block">
                    <span className={labelCls}>{ms("tenant_label")}</span>
                    <input
                      type="text"
                      autoComplete="off"
                      value={oauthConfig.tenant || ""}
                      onChange={(e) => setOauth({ tenant: e.target.value.trim() })}
                      placeholder={ms("tenant_ph")}
                      aria-invalid={tenantMissing}
                      className={cn(inputCls, "font-mono")}
                    />
                    <span className={cn("mt-1 block text-xs", tenantMissing ? "text-warning" : "text-muted-foreground")}>
                      {tenantMissing ? ms("tenant_missing") : ms("tenant_hint")}
                    </span>
                  </label>
                ) : null}
              </section>
            ) : null}

            {/* OAuth client of the admin's own cloud project. */}
            <section className={sectionCls}>
              <h3 className="text-sm font-semibold">{t(`${k}.creds_title`)}</h3>
              <div>
                <span className={labelCls}>{t(`${k}.redirect`)}</span>
                {redirectBox}
              </div>
              <label className="block">
                <span className={labelCls}>{t(`${k}.client_id`)}</span>
                <input
                  type="text"
                  autoComplete="off"
                  value={oauthConfig.client_id}
                  onChange={(e) => setOauth({ client_id: e.target.value, client_id_source: "" })}
                  placeholder={t(`${providerKey}.client_id_ph`)}
                  className={cn(inputCls, "font-mono")}
                />
              </label>
              <label className="block">
                <span className={labelCls}>{t(`${k}.client_secret`)}</span>
                <input
                  type="password"
                  autoComplete="new-password"
                  value={oauthConfig.client_secret}
                  onChange={(e) => setOauth({ client_secret: e.target.value })}
                  placeholder={t(oauthConfig.client_secret_set ? `${k}.client_secret_saved_ph` : `${k}.client_secret_ph`)}
                  className={inputCls}
                />
              </label>
            </section>

            {/* Permissions: catalog scopes are fixed, the admin may add more. */}
            <section className={sectionCls}>
              <div>
                <h3 className="text-sm font-semibold">{t(`${k}.scopes_title`)}</h3>
                <p className="mt-1 text-xs leading-relaxed text-muted-foreground">{t(`${k}.scopes_hint`)}</p>
              </div>
              <ul className="flex flex-col gap-1.5">
                {baseScopes.map((s) => (
                  <li key={s} className="flex items-center gap-2 font-mono text-xs">
                    <Lock className="h-3 w-3 shrink-0 text-muted-foreground" aria-label={t(`${k}.scope_required`)} />
                    <span className="break-all">{s}</span>
                  </li>
                ))}
                {extraScopes.map((s) => (
                  <li key={s} className="flex items-center gap-2 font-mono text-xs">
                    <ShieldCheck className="h-3 w-3 shrink-0 text-success" aria-hidden />
                    <span className="min-w-0 flex-1 break-all">{s}</span>
                    <button
                      type="button"
                      className={cn(ghostBtn, "h-7 px-2")}
                      aria-label={t(`${k}.scope_remove`, { scope: s })}
                      onClick={() => setOauth({ extra_scopes: extraScopes.filter((x) => x !== s) })}
                    >
                      <X className="h-3.5 w-3.5" aria-hidden />
                    </button>
                  </li>
                ))}
              </ul>
              <div className="flex gap-2">
                <input
                  type="text"
                  value={newScope}
                  onChange={(e) => setNewScope(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") {
                      e.preventDefault();
                      addScopes();
                    }
                  }}
                  placeholder={t(`${providerKey}.scope_ph`)}
                  aria-label={t(`${k}.scope_add`)}
                  className={cn(inputCls, "font-mono text-xs")}
                />
                <button type="button" className={cn(outlineBtn, "shrink-0")} onClick={addScopes} disabled={!newScope.trim()}>
                  <Plus className="h-3.5 w-3.5" aria-hidden />
                  {t(`${k}.scope_add`)}
                </button>
              </div>
              <p className="text-xs text-muted-foreground">{t(`${k}.scopes_reconnect`)}</p>
            </section>

            {/* Who can use it: same three options as the full dialog. */}
            <fieldset className="flex flex-col gap-2">
              <legend className="mb-2 text-sm font-semibold">{t(`${k}.availability`)}</legend>
              <div className="grid gap-2 sm:grid-cols-3">
                {AVAILABILITY.map(({ id, icon: Icon }) => {
                  const selected = availability === id;
                  return (
                    <button
                      key={id}
                      type="button"
                      aria-pressed={selected}
                      onClick={() => {
                        hub.setEditingPolicy({ ...editingPolicy, enabled: id !== "hidden" });
                        if (id !== "hidden") hub.setUserMayDisable(id === "optional");
                      }}
                      className={cn(
                        "focus-ring flex flex-col gap-1 rounded-2xl border p-3.5 text-left transition-colors",
                        selected ? "border-foreground bg-secondary" : "border-border hover:border-foreground/30",
                      )}
                    >
                      <span className="flex items-center gap-2 text-sm font-semibold">
                        <Icon className="h-4 w-4 text-muted-foreground" aria-hidden />
                        {t(`admin_hub.config.availability_${id}`)}
                      </span>
                      <span className="text-xs text-muted-foreground">{t(`admin_hub.config.availability_${id}_hint`)}</span>
                    </button>
                  );
                })}
              </div>
              {availability !== "hidden" && !configured ? (
                <p className="text-xs text-warning" role="status">
                  {t(`${k}.enable_without_client`)}
                </p>
              ) : null}
            </fieldset>
          </fieldset>
        </div>

        <div className="flex justify-end gap-2 border-t border-border pt-4">
          <button type="button" className={ghostBtn} onClick={hub.closeConfig}>
            {t(`${k}.cancel`)}
          </button>
          {canWrite && (
            <button type="button" className={solidBtn} disabled={hub.busy || tenantMissing} onClick={() => void hub.saveConfig()}>
              {hub.busy && <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />}
              {hub.busy ? t(`${k}.saving`) : t(`${k}.save`)}
            </button>
          )}
        </div>
      </div>
    </Dialog>
  );
}
