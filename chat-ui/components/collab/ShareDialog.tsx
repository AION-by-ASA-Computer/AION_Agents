"use client";

/**
 * Owner dialog for sharing a chat:
 * - visibility inside the project (`private` / visible to all project
 *   participants) when the chat lives in a project;
 * - public read-only link (create / copy / rotate / revoke, optional expiry).
 *
 * Only the chat owner can open it; the backend re-checks every call
 * (`src/api/chat_sharing.py`). Warnings explain that a public link exposes
 * the whole transcript (including collaborators' messages) and that files are
 * never included.
 */

import { useCallback, useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { Check, Copy, ExternalLink, Globe2, Link2, Loader2, RefreshCw, Trash2, Users, X } from "lucide-react";

import {
  createConversationShareLink,
  getConversationShareLink,
  revokeConversationShareLink,
  setConversationVisibility,
  type ShareLinkStatus,
} from "@/lib/api/aion";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";

export type ShareDialogConversation = {
  id: string;
  visibility?: "private" | "project";
  project?: { slug: string; name: string } | null;
  is_owner?: boolean;
};

export function ShareDialog({
  conversation,
  userId,
  token,
  onClose,
  onChanged,
}: {
  conversation: ShareDialogConversation;
  userId: string;
  token?: string | null;
  onClose: () => void;
  onChanged: () => void;
}) {
  const t = useT();
  const [visibility, setVisibility] = useState<"private" | "project">(
    conversation.visibility === "project" ? "project" : "private",
  );
  const [visBusy, setVisBusy] = useState(false);
  const [link, setLink] = useState<ShareLinkStatus>({ active: false });
  const [linkLoading, setLinkLoading] = useState(true);
  const [linkBusy, setLinkBusy] = useState(false);
  const [expiresDays, setExpiresDays] = useState<string>("0");
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);

  const absoluteUrl = useCallback((status: ShareLinkStatus) => {
    if (!status.path) return status.url || "";
    if (typeof window === "undefined") return status.path;
    return `${window.location.origin}${status.path}`;
  }, []);

  const loadLink = useCallback(async () => {
    setLinkLoading(true);
    try {
      setLink(await getConversationShareLink(conversation.id, userId, token));
    } catch {
      setLink({ active: false });
    } finally {
      setLinkLoading(false);
    }
  }, [conversation.id, userId, token]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- async fetch when the dialog opens
    void loadLink();
  }, [loadLink]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const changeVisibility = async (next: "private" | "project") => {
    if (next === visibility) return;
    if (
      next === "private" &&
      !window.confirm(
        t("collab.confirm_private") ||
          "Making the chat private revokes access for every project member. Continue?",
      )
    ) {
      return;
    }
    setVisBusy(true);
    setError(null);
    try {
      const res = await setConversationVisibility(conversation.id, next, userId, token);
      setVisibility(res.visibility === "project" ? "project" : "private");
      onChanged();
      window.dispatchEvent(new Event("aion-projects-changed"));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setVisBusy(false);
    }
  };

  const createOrRotate = async () => {
    setLinkBusy(true);
    setError(null);
    try {
      const days = Number(expiresDays) || 0;
      const status = await createConversationShareLink(
        conversation.id,
        days > 0 ? days : null,
        userId,
        token,
      );
      setLink(status);
      onChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLinkBusy(false);
    }
  };

  const revoke = async () => {
    if (
      !window.confirm(
        t("collab.confirm_revoke_link") ||
          "Revoke the public link? Anyone with it will lose access immediately.",
      )
    ) {
      return;
    }
    setLinkBusy(true);
    setError(null);
    try {
      await revokeConversationShareLink(conversation.id, userId, token);
      setLink({ active: false });
      onChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLinkBusy(false);
    }
  };

  const copy = async () => {
    const url = absoluteUrl(link);
    if (!url) return;
    try {
      await navigator.clipboard.writeText(url);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      setCopied(false);
    }
  };

  // Portal to <body>: the share button lives in the chat header, whose
  // backdrop-filter creates a containing block for position:fixed descendants.
  // Without the portal the modal was positioned relative to the header and
  // ended up outside the viewport. Render only on the client.
  if (typeof document === "undefined") return null;

  return createPortal(
    <div
      className="fixed inset-0 z-[999] flex items-center justify-center overflow-y-auto bg-black/50 p-4 backdrop-blur-sm"
      role="dialog"
      aria-modal="true"
      aria-label={t("collab.share_title") || "Share chat"}
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="max-h-[90vh] w-full max-w-lg overflow-y-auto rounded-2xl border border-border bg-background p-5 shadow-2xl">
        <div className="mb-4 flex items-start justify-between gap-4">
          <div>
            <h2 className="text-base font-semibold text-foreground">
              {t("collab.share_title") || "Share chat"}
            </h2>
            <p className="mt-0.5 text-xs text-muted-foreground">
              {t("collab.share_subtitle") ||
                "Choose who can see this chat and whether it has a public read-only link."}
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded-full p-1.5 text-muted-foreground hover:bg-muted hover:text-foreground"
            aria-label={t("btn.close") || "Close"}
          >
            <X className="h-4 w-4" aria-hidden />
          </button>
        </div>

        {error ? (
          <div className="mb-4 rounded-xl border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs text-destructive" role="alert">
            {error}
          </div>
        ) : null}

        {conversation.project ? (
          <section className="mb-5 space-y-2 rounded-xl border border-border/70 p-3">
            <h3 className="flex items-center gap-2 text-sm font-semibold text-foreground">
              <Users className="h-4 w-4 text-primary" aria-hidden />
              {t("collab.project_section") || "Visibilità nel progetto"}
            </h3>
            <p className="text-xs text-muted-foreground">
              {t("collab.project_section_hint") ||
                "A shared chat is visible to every current and future member of the project, with live updates."}
            </p>
            <div className="grid gap-2 sm:grid-cols-2">
              <button
                type="button"
                disabled={visBusy}
                onClick={() => void changeVisibility("private")}
                className={cn(
                  "rounded-xl border px-3 py-2 text-left text-xs transition",
                  visibility === "private"
                    ? "border-primary bg-primary/10 text-foreground"
                    : "border-border text-muted-foreground hover:bg-muted/50",
                )}
              >
                <span className="block font-semibold">🔒 {t("collab.visibility_private") || "Privata"}</span>
                <span className="mt-0.5 block text-[11px] text-muted-foreground">
                  {t("collab.visibility_private_hint") || "Solo tu puoi aprirla."}
                </span>
              </button>
              <button
                type="button"
                disabled={visBusy}
                onClick={() => void changeVisibility("project")}
                className={cn(
                  "rounded-xl border px-3 py-2 text-left text-xs transition",
                  visibility === "project"
                    ? "border-primary bg-primary/10 text-foreground"
                    : "border-border text-muted-foreground hover:bg-muted/50",
                )}
              >
                <span className="block font-semibold">👥 {t("collab.visibility_project") || "Condivisa nel progetto"}</span>
                <span className="mt-0.5 block text-[11px] text-muted-foreground">
                  {t("collab.visibility_project_hint") || "Tutti i membri vedono e collaborano in tempo reale."}
                </span>
              </button>
            </div>
            {visBusy ? (
              <p className="flex items-center gap-1.5 text-xs text-muted-foreground">
                <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />
                {t("collab.saving") || "Saving…"}
              </p>
            ) : null}
          </section>
        ) : null}

        <section className="space-y-3 rounded-xl border border-border/70 p-3">
          <h3 className="flex items-center gap-2 text-sm font-semibold text-foreground">
            <Globe2 className="h-4 w-4 text-primary" aria-hidden />
            {t("collab.public_section") || "Link pubblico (fuori dalla piattaforma)"}
          </h3>
          <p className="text-xs text-muted-foreground">
            {t("collab.public_hint") ||
              "Anyone with this link can read the chat without logging in, including messages written by collaborators. Files and internal details are never shown."}
          </p>

          {linkLoading ? (
            <p className="flex items-center gap-1.5 text-xs text-muted-foreground">
              <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />
              {t("collab.loading") || "Loading…"}
            </p>
          ) : link.active ? (
            <div className="space-y-2">
              <div className="flex items-center gap-2 rounded-xl border border-border bg-muted/30 px-2.5 py-2">
                <Link2 className="h-3.5 w-3.5 shrink-0 text-muted-foreground" aria-hidden />
                <input
                  readOnly
                  value={absoluteUrl(link)}
                  onFocus={(e) => e.currentTarget.select()}
                  aria-label={t("collab.public_link") || "Public link"}
                  className="min-w-0 flex-1 bg-transparent text-xs text-foreground outline-none"
                />
                <button
                  type="button"
                  onClick={() => void copy()}
                  className="inline-flex shrink-0 items-center gap-1 rounded-lg border border-border px-2 py-1 text-xs hover:bg-muted"
                >
                  {copied ? <Check className="h-3.5 w-3.5 text-emerald-600" aria-hidden /> : <Copy className="h-3.5 w-3.5" aria-hidden />}
                  {copied ? t("collab.copied") || "Copiato" : t("collab.copy") || "Copia"}
                </button>
                <a
                  href={link.path || "#"}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="shrink-0 rounded-lg p-1.5 text-muted-foreground hover:bg-muted hover:text-foreground"
                  title={t("collab.open_link") || "Apri"}
                >
                  <ExternalLink className="h-3.5 w-3.5" aria-hidden />
                </a>
              </div>
              <p className="text-[11px] text-muted-foreground">
                {link.expires_at
                  ? (t("collab.expires_at", { date: link.expires_at }) ||
                    `Scade il ${link.expires_at}`)
                  : t("collab.no_expiry") || "Nessuna scadenza"}
              </p>
              <div className="flex flex-wrap gap-2">
                <button
                  type="button"
                  disabled={linkBusy}
                  onClick={() => void createOrRotate()}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-border px-2.5 py-1.5 text-xs font-medium hover:bg-muted disabled:opacity-50"
                >
                  <RefreshCw className="h-3.5 w-3.5" aria-hidden />
                  {t("collab.rotate") || "Ruota link"}
                </button>
                <button
                  type="button"
                  disabled={linkBusy}
                  onClick={() => void revoke()}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-destructive/40 px-2.5 py-1.5 text-xs font-medium text-destructive hover:bg-destructive/10 disabled:opacity-50"
                >
                  <Trash2 className="h-3.5 w-3.5" aria-hidden />
                  {t("collab.revoke") || "Revoca"}
                </button>
              </div>
            </div>
          ) : (
            <div className="space-y-2">
              <label className="flex items-center gap-2 text-xs text-muted-foreground">
                <span>{t("collab.expiry_label") || "Scadenza"}</span>
                <select
                  value={expiresDays}
                  onChange={(e) => setExpiresDays(e.target.value)}
                  className="rounded-lg border border-border bg-background px-2 py-1 text-xs text-foreground"
                >
                  <option value="0">{t("collab.expiry_never") || "Mai"}</option>
                  <option value="1">1 {t("collab.days") || "giorno"}</option>
                  <option value="7">7 {t("collab.days_plural") || "giorni"}</option>
                  <option value="30">30 {t("collab.days_plural") || "giorni"}</option>
                </select>
              </label>
              <button
                type="button"
                disabled={linkBusy}
                onClick={() => void createOrRotate()}
                className="inline-flex items-center gap-1.5 rounded-xl bg-primary px-3 py-2 text-xs font-semibold text-primary-foreground hover:brightness-110 disabled:opacity-50"
              >
                {linkBusy ? <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden /> : <Link2 className="h-3.5 w-3.5" aria-hidden />}
                {t("collab.create_link") || "Crea link pubblico"}
              </button>
            </div>
          )}
        </section>
      </div>
    </div>,
    document.body,
  );
}
