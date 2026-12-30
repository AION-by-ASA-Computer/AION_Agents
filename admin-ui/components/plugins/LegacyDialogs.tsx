"use client";

/**
 * Dialogs of the former MCP Hub, still used by the servers installed before plugins
 * and by the connectors that ship with AION: settings and credentials, tools, wizard,
 * assistant, remote connector, upload of a custom MCP package. State is in `useHub`.
 */
import { Loader2 } from "lucide-react";
import { DynamicWizardModal } from "@/components/DynamicWizardModal";
import { ConfigDialog } from "@/components/hub/ConfigDialog";
import { CustomMcpUploadModal } from "@/components/hub/CustomMcpUploadModal";
import type { Hub } from "@/components/hub/useHub";
import { McpToolsManageModal } from "@/components/McpToolsManageModal";
import { PageToast } from "@/components/PageToast";
import { Dialog } from "@/components/profiles/Dialog";
import { RemoteMcpInstallModal } from "@/components/RemoteMcpInstallModal";
import { solidBtn } from "@/components/ui/classes";

/**
 * @param into      plugin an uploaded server is added to
 * @param onChanged servers were added or changed, the plugin list must be read again
 */
export function LegacyDialogs({ hub, into, onChanged }: { hub: Hub; into?: string; onChanged: () => void }) {
  const { t, k } = hub;
  const changed = (key: string, slug: string) => {
    hub.refreshAll();
    onChanged();
    hub.setToast({ message: t(key, { slug }), variant: "success" });
  };
  return (
    <>
      {hub.editing ? <ConfigDialog key={hub.editing.name} hub={hub} /> : null}
      {hub.adviseOpen ? (
        <Dialog title={t(`${k}.advisor.title`)} closeLabel={t(`${k}.advisor.close`)} onClose={() => hub.setAdviseOpen(false)} className="max-w-2xl">
          <div className="flex flex-col gap-4">
            {hub.adviseLoading ? (
              <p className="flex items-center gap-2 text-sm text-muted-foreground" role="status">
                <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
                {t(`${k}.advisor.loading`)}
              </p>
            ) : (
              <pre className="max-h-[50vh] overflow-y-auto whitespace-pre-wrap rounded-2xl bg-secondary/60 p-4 font-mono text-xs leading-relaxed">{hub.adviseResult || t(`${k}.advisor.empty`)}</pre>
            )}
            <div className="flex justify-end">
              <button type="button" className={solidBtn} onClick={() => hub.setAdviseOpen(false)}>
                {t(`${k}.advisor.close`)}
              </button>
            </div>
          </div>
        </Dialog>
      ) : null}
      <RemoteMcpInstallModal
        open={hub.remoteOpen}
        onClose={() => hub.setRemoteOpen(false)}
        presets={hub.featured}
        initialUrl={hub.remoteSeed.url || ""}
        initialDisplayName={hub.remoteSeed.displayName || ""}
        initialConnectorId={hub.remoteSeed.connectorId || ""}
        installing={hub.installingId === "remote:manual"}
        onInstallStart={hub.installRemoteStart}
        onInstallEnd={hub.installRemoteEnd}
        onInstalled={(slug) => changed(`${k}.toast.remote_installed`, slug)}
      />
      <DynamicWizardModal open={hub.wizardOpen} target={hub.wizardTarget} onClose={hub.closeWizard} onInstalled={(slug) => changed(`${k}.toast.wizard_installed`, slug)} />
      <McpToolsManageModal serverSlug={hub.manageToolsSlug} open={Boolean(hub.manageToolsSlug)} onClose={() => hub.setManageToolsSlug(null)} onSaved={hub.refreshAll} />
      <CustomMcpUploadModal
        open={hub.customUploadOpen}
        onClose={() => hub.setCustomUploadOpen(false)}
        config={hub.customConfig}
        plugin={into}
        onInstalled={(slug, config) => {
          changed(`${k}.custom_upload.installed_toast`, slug);
          // Next step of an upload: its credentials and availability.
          void hub.openConfig(slug, config);
        }}
      />
      <PageToast toast={hub.toast} onDismiss={() => hub.setToast(null)} />
    </>
  );
}
