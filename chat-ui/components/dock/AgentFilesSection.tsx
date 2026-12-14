"use client";

/**
 * "File dell'agente" section of the chat's right panel ("File" tab,
 * `ArtifactsPanel`): the knowledge documents an admin attached to the chat's
 * agent (admin-ui → Agents → Documents, backend `src/agent_documents.py`).
 *
 * Read-only for users: name, size and extraction state (spinner while a
 * document is being analysed, list polled meanwhile) and a download button
 * for the original. Upload, retry and delete stay in the admin panel.
 *
 * Rendered for every chat; it shows nothing when the agent has no documents
 * or the API answers 404 (personal agent, agent not usable), so chats of
 * agents without knowledge documents keep the panel as before. Styled like
 * `ProjectFilesSection` so the blocks read as one panel.
 */

import { useCallback, useEffect, useState } from "react";
import { BookOpen, ChevronDown, ChevronRight, DownloadIcon, Loader2 } from "lucide-react";

import { getFileIconConfig } from "@/components/dock/ArtifactsPanel";
import { docMeta, errorText, POLL_MS } from "@/components/projects/DocumentsSection";
import {
  downloadAgentDocument,
  listAgentDocuments,
  type AgentDocument,
} from "@/lib/api/agent-documents";
import { useStoredToken, useStoredUserId } from "@/lib/auth/use-stored-auth";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";

export function AgentFilesSection({
  agentSlug,
  agentName,
}: {
  /** Slug of the chat's current agent (profile). */
  agentSlug: string;
  /** Display name of the agent, shown on the folder box. */
  agentName: string;
}) {
  const t = useT();
  const userId = useStoredUserId();
  const token = useStoredToken();

  const [docs, setDocs] = useState<AgentDocument[]>([]);
  const [expanded, setExpanded] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    if (!userId || !agentSlug) return;
    try {
      setDocs((await listAgentDocuments(userId, agentSlug, token)).documents);
    } catch {
      // 404 = no documents to show for this agent (or not usable): hide.
      setDocs([]);
    }
  }, [userId, token, agentSlug]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- fetch on mount / agent change
    void load();
  }, [load]);

  // Poll while extractions run, so the spinner turns into pages / errors.
  const processing = docs.some((d) => d.status === "processing");
  useEffect(() => {
    if (!processing) return;
    const id = window.setInterval(() => void load(), POLL_MS);
    return () => window.clearInterval(id);
  }, [processing, load]);

  const download = async (d: AgentDocument) => {
    try {
      const blob = await downloadAgentDocument(userId, agentSlug, d.id, token);
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = d.name;
      a.click();
      // Let the browser start the download before freeing the object URL.
      window.setTimeout(() => URL.revokeObjectURL(url), 10_000);
    } catch (err) {
      setError(errorText(t, err, d.name));
    }
  };

  if (docs.length === 0) return null;

  return (
    <div className="mt-6 space-y-2">
      {/* Section header: same style as "File di sessione" / "File di progetto". */}
      <div className="mb-3 flex items-center border-b border-border/15 px-1 py-1 pb-2">
        <h3 className="flex min-w-0 select-none items-center gap-1.5 text-[0.786em] font-bold uppercase tracking-wider text-muted-foreground/60">
          <BookOpen size={12} className="shrink-0" aria-hidden />
          <span className="truncate">{t("artifacts.agent_files")}</span>
        </h3>
      </div>

      <div className="overflow-hidden rounded-xl border border-border/50 bg-card/40 shadow-2xs dark:border-white/10 dark:bg-zinc-900/40">
        <button
          type="button"
          onClick={() => setExpanded((v) => !v)}
          className="flex w-full cursor-pointer select-none items-center justify-between px-3 py-2 text-xs font-semibold text-foreground transition-colors hover:bg-muted/40"
          title={t("artifacts.agent_files_hint")}
        >
          <div className="flex min-w-0 items-center gap-2">
            {expanded ? (
              <ChevronDown size={14} className="shrink-0 text-muted-foreground/75" aria-hidden />
            ) : (
              <ChevronRight size={14} className="shrink-0 text-muted-foreground/75" aria-hidden />
            )}
            <div className="flex shrink-0 items-center justify-center rounded border border-violet-500/30 bg-violet-500/10 p-1 dark:bg-violet-500/20">
              <BookOpen size={13} className="text-violet-500 dark:text-violet-400" aria-hidden />
            </div>
            <span className="truncate">{agentName}</span>
          </div>
          <span className="rounded-full border border-border/30 bg-muted/65 px-1.5 py-0.5 text-[0.714em] text-muted-foreground">
            {docs.length}
          </span>
        </button>

        {expanded ? (
          <div className="space-y-1 border-t border-border/35 bg-card/10 p-2">
            {docs.map((d) => {
              const meta = docMeta(t, d);
              const icon = getFileIconConfig({ title: d.name, typeLabel: d.mime || "file" });
              return (
                <div
                  key={d.id}
                  className="group relative flex items-center justify-between rounded-md px-2.5 py-1.5 pl-8 text-xs text-muted-foreground transition-all duration-150 hover:bg-card/65 hover:text-foreground"
                >
                  <div className="flex min-w-0 flex-1 items-center gap-2.5">
                    <div className={cn("flex shrink-0 items-center justify-center rounded p-1", icon.bgClass)}>
                      {d.status === "processing" ? (
                        <Loader2 size={13} className={cn("animate-spin", icon.iconClass)} aria-hidden />
                      ) : (
                        <icon.icon size={13} className={icon.iconClass} aria-hidden />
                      )}
                    </div>
                    <div className="min-w-0 flex-1 pr-2">
                      <span className="block truncate text-xs font-medium text-foreground/85 group-hover:text-foreground">
                        {d.name}
                      </span>
                      <span
                        className={cn(
                          "block truncate text-[0.714em]",
                          meta.warn ? "text-amber-600 dark:text-amber-400" : "text-muted-foreground/60",
                        )}
                        title={meta.text}
                      >
                        {meta.text}
                      </span>
                    </div>
                  </div>
                  <div className="flex shrink-0 items-center gap-0.5 opacity-0 transition-opacity group-hover:opacity-100 focus-within:opacity-100">
                    <button
                      type="button"
                      onClick={() => void download(d)}
                      className="focus-ring rounded p-1 text-muted-foreground hover:bg-muted hover:text-foreground"
                      title={t("projects_ws.docs_download")}
                      aria-label={t("projects_ws.docs_download")}
                    >
                      <DownloadIcon size={13} aria-hidden />
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        ) : null}
      </div>

      {error ? <p className="px-1 text-[0.786em] text-destructive">{error}</p> : null}
    </div>
  );
}
