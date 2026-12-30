"use client";

/**
 * The MCP servers of a plugin: what each one runs or calls, and its actions.
 *
 * Servers installed before plugins keep the dialogs of the former MCP Hub (settings,
 * credentials, tools, wizard, assistant), opened through `useHub`; those of a plugin
 * are configured on this page, so they only offer the check, the tools and, for a
 * service that wants it, the organisation's own OAuth client.
 */
import { Activity, CircleAlert, Globe, KeyRound, MessageSquare, Settings2, Terminal, Wand2, Wrench } from "lucide-react";
import { useState, type ReactNode } from "react";
import { McpOAuthAdminSetupPanel } from "@/components/McpOAuthAdminSetupPanel";
import type { Hub } from "@/components/hub/useHub";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";
import { unsupportedText, type PluginDetail, type ServerItem, type Translate } from "./api";
import { Section, Spinner, Target } from "./parts";

/** Icon, name and kind of a server; also used by the previews. */
export function ServerHead({ server, children }: { server: Pick<ServerItem, "name" | "transport" | "target" | "unsupported"> & { env?: string[]; headers?: string[] }; children?: ReactNode }) {
  const t = useT();
  const local = server.transport === "stdio";
  const Icon = local ? Terminal : Globe;
  return (
    <>
      <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-2">
        <Icon className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden />
        <span className="min-w-0 text-[15px] font-semibold tracking-[-0.01em] [overflow-wrap:anywhere]">{server.name}</span>
        <span className="text-xs text-muted-foreground">{t(`admin_plugins.servers.${local ? "local" : "remote"}`)}</span>
        {children ? <span className="ml-auto flex flex-wrap items-center gap-1.5">{children}</span> : null}
      </div>
      {server.target ? <Target text={server.target} /> : null}
      {/* Previews only: variables and headers can change what runs or what is sent. */}
      {server.env?.map((line) => <Target key={`env:${line}`} text={`env ${line}`} />)}
      {server.headers?.map((line) => <Target key={`header:${line}`} text={`header ${line}`} />)}
      {server.unsupported ? (
        <p className="mt-2 flex items-start gap-1.5 text-xs text-amber-800 dark:text-amber-200">
          <CircleAlert className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden />
          {t("admin_plugins.servers.unsupported", { reason: unsupportedText(server.unsupported, t) })}
        </p>
      ) : null}
    </>
  );
}

/** Client id and secret of the organisation, for services that do not let AION register itself. */
function OAuthClient({ slug, name, hub, t }: { slug: string; name: string; hub: Hub; t: Translate }) {
  const [open, setOpen] = useState(false);
  const stored = hub.integrationBySlug[slug]?.oauth_config ?? {};
  const [patch, setPatch] = useState<Record<string, unknown>>({});
  const value = {
    provider: "generic",
    authorization_server: "",
    token_url: "",
    client_id: "",
    client_secret: "",
    scopes: [] as string[],
    ...stored,
    ...patch,
  };
  if (!open) {
    return (
      <button type="button" onClick={() => setOpen(true)} className="pl-btn mt-3">
        <KeyRound aria-hidden />
        {t("admin_plugins.servers.oauth_client")}
      </button>
    );
  }
  return (
    <div className="mt-4 flex flex-col items-start gap-3">
      <div className="w-full">
        <McpOAuthAdminSetupPanel connector={{ auth_type: "oauth2", title: name }} oauthConfig={value} onChange={(p) => setPatch((x) => ({ ...x, ...p }))} />
      </div>
      <button
        type="button"
        className="pl-btn pri"
        disabled={hub.busy || Object.keys(patch).length === 0}
        onClick={async () => {
          if (await hub.saveOauthClient(slug, value)) setPatch({});
        }}
      >
        {t("admin_plugins.settings.save")}
      </button>
    </div>
  );
}

function ServerRow({ server, plugin, hub }: { server: ServerItem; plugin: PluginDetail; hub: Hub }) {
  const t = useT();
  const slug = server.slug;
  const row = hub.rows.find((r) => r.name === slug);
  const own = server.kind === "plugin";
  const system = server.kind === "system";
  const probing = hub.probingSlug === slug;
  const remote = server.transport !== "stdio";
  if (!slug || !plugin.manageable || server.always_on) {
    return (
      <li className="px-5 py-4">
        <ServerHead server={server}>{server.always_on ? <span className="text-xs text-muted-foreground">{t("admin_plugins.servers.always_on")}</span> : null}</ServerHead>
      </li>
    );
  }
  return (
    <li className="px-5 py-4">
      <ServerHead server={server}>
        {server.linked ? <span className="text-xs text-muted-foreground">{t("admin_plugins.linked")}</span> : null}
        {own || !row ? null : (
          <button type="button" className="pl-btn" onClick={() => void hub.openConfig(slug, row.config as Record<string, unknown>)}>
            <Settings2 aria-hidden />
            {t("admin_plugins.set_up")}
          </button>
        )}
        {system ? null : (
          <>
            <button type="button" className="pl-btn" disabled={probing} onClick={() => void hub.probe(slug)}>
              {probing ? <Spinner /> : <Activity aria-hidden />}
              {t("admin_plugins.servers.check")}
            </button>
            <button type="button" className="pl-btn" onClick={() => hub.setManageToolsSlug(slug)}>
              <Wrench aria-hidden />
              {t("admin_plugins.servers.tools")}
            </button>
          </>
        )}
        {own || system || remote ? null : (
          <button type="button" className="pl-btn sq" title={t("admin_hub.menu.wizard")} aria-label={t("admin_hub.menu.wizard")} onClick={() => hub.openWizardFor(slug)}>
            <Wand2 aria-hidden />
          </button>
        )}
        {own ? null : (
          <button type="button" className="pl-btn sq" title={t("admin_hub.menu.advisor")} aria-label={t("admin_hub.menu.advisor")} onClick={() => hub.openAdvisorFor(slug)}>
            <MessageSquare aria-hidden />
          </button>
        )}
      </ServerHead>
      {row?.issues?.length ? <p className={cn("mt-2 text-xs text-amber-800 dark:text-amber-200")}>{row.issues[0].message}</p> : null}
      {own && Object.values(plugin.auth ?? {}).includes("oauth2") && plugin.auth?.[server.name] === "oauth2" ? <OAuthClient slug={slug} name={server.name} hub={hub} t={t} /> : null}
    </li>
  );
}

export function ServerList({ plugin, hub }: { plugin: PluginDetail; hub: Hub }) {
  const t = useT();
  if (plugin.servers.length === 0) return null;
  return (
    <Section title={t("admin_plugins.servers.title")} count={plugin.servers.length} lead={t("admin_plugins.servers.lead")}>
      <ul className="pl-panel divide-y divide-border">
        {plugin.servers.map((s) => (
          // The sign-in of a server is in the plugin it was installed with.
          <ServerRow key={s.slug ?? s.name} server={s} plugin={plugin.contents?.find((c) => s.slug && c.mcp_servers.includes(s.slug)) ?? plugin} hub={hub} />
        ))}
      </ul>
    </Section>
  );
}
