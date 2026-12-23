"use client";

/**
 * Owner dialog for sharing a chat:
 * - visibility inside the project (`private` / visible to all project
 *   participants) when the chat lives in a project;
 * - public read-only link (create / copy / rotate / revoke, optional expiry).
 *
 * Uses the shared ModalShell (portal on body, polished header/body/footer).
 * Only the chat owner can open it; the backend re-checks every call
 * (`src/api/chat_sharing.py`). Warnings explain that a public link exposes
 * the whole transcript (including collaborators' messages) and that files are
 * never included.
 */

import { useCallback, useEffect, useState } from "react";
import {
  AlertCircle,
  Check,
  Copy,
  ExternalLink,
  Globe2,
  Link2,
  Loader2,
  Lock,
  RefreshCw,
  Share2,
  Trash2,
  Users,
} from "lucide-react";

import { ModalShell, secondaryBtn } from "@/components/my-profiles/ModalShell";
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

  const visibilityOptions = [
    {
      value: "private" as const,
      icon: <Lock className="h-4 w-4" aria-hidden />,
      title: t("collab.visibility_private") || "Privata",
      desc: t("collab.visibility_private_hint") || "Solo tu puoi aprirla.",
    },
    {
      value: "project" as const,
      icon: <Users className="h-4 w-4" aria-hidden />,
      title: t("collab.visibility_project") || "Condivisa nel progetto",
      desc:
        t("collab.visibility_project_hint") ||
        "Tutti i membri vedono e collaborano in tempo reale.",
    },
  ];

  return (
    <ModalShell
      wide
      icon={<Share2 className="h-5 w-5" aria-hidden />}
      title={t("collab.share_title") || "Condividi chat"}
      subtitle={
        t("collab.share_subtitle") ||
        "Scegli chi può vedere questa chat e se creare un link pubblico in sola lettura."
      }
      closeLabel={t("btn.close") || "Chiudi"}
      onClose={onClose}
      footer={
        <button type="button" className={secondaryBtn} onClick={onClose}>
          {t("btn.close") || "Chiudi"}
        </button>
      }
    >
      <div className="space-y-5">
        {error ? (
          <div
            className="flex items-start gap-2.5 rounded-2xl border border-destructive/30 bg-destructive/[0.07] px-4 py-3 text-xs text-destructive"
            role="alert"
          >
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
            <span>{error}</span>
          </div>
        ) : null}

        {conversation.project ? (
          <section className="rounded-3xl border border-border/70 bg-card/70 p-4 shadow-xs sm:p-5">
            <div className="mb-4 flex items-start gap-3">
              <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-2xl border border-primary/20 bg-primary/10 text-primary">
                <Users className="h-[18px] w-[18px]" aria-hidden />
              </span>
              <div className="min-w-0">
                <h3 className="text-sm font-semibold text-foreground">
                  {t("collab.project_section") || "Visibilità nel progetto"}
                </h3>
                <p className="mt-0.5 text-xs leading-relaxed text-muted-foreground">
                  {t("collab.project_section_hint") ||
                    "Una chat condivisa è visibile a tutti i membri attuali e futuri del progetto, con aggiornamenti in tempo reale."}
                </p>
              </div>
            </div>

            <div className="grid gap-2.5 sm:grid-cols-2">
              {visibilityOptions.map((opt) => {
                const active = visibility === opt.value;
                return (
                  <button
                    key={opt.value}
                    type="button"
                    disabled={visBusy}
                    aria-pressed={active}
                    onClick={() => void changeVisibility(opt.value)}
                    className={cn(
                      "group relative flex items-start gap-3 rounded-2xl border px-4 py-3.5 text-left transition-all duration-200 disabled:opacity-60",
                      active
                        ? "border-primary/60 bg-primary/[0.07] ring-1 ring-primary/25 shadow-xs"
                        : "border-border/70 bg-background/40 hover:border-border hover:bg-muted/40",
                    )}
                  >
                    <span
                      className={cn(
                        "flex h-9 w-9 shrink-0 items-center justify-center rounded-xl border transition-colors",
                        active
                          ? "border-primary/30 bg-primary/15 text-primary"
                          : "border-border/70 bg-muted/40 text-muted-foreground",
                      )}
                    >
                      {opt.icon}
                    </span>
                    <span className="min-w-0 flex-1">
                      <span className="flex items-center gap-2 text-xs font-semibold text-foreground">
                        {opt.title}
                        {active ? (
                          <span className="inline-flex h-4 w-4 items-center justify-center rounded-full bg-primary text-primary-foreground">
                            <Check className="h-2.5 w-2.5" aria-hidden />
                          </span>
                        ) : null}
                      </span>
                      <span className="mt-0.5 block text-[11px] leading-relaxed text-muted-foreground">
                        {opt.desc}
                      </span>
                    </span>
                  </button>
                );
              })}
            </div>

            {visBusy ? (
              <p className="mt-3 flex items-center gap-1.5 text-xs text-muted-foreground">
                <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />
                {t("collab.saving") || "Salvataggio…"}
              </p>
            ) : null}
          </section>
        ) : null}

        <section className="rounded-3xl border border-border/70 bg-card/70 p-4 shadow-xs sm:p-5">
          <div className="mb-4 flex items-start justify-between gap-3">
            <div className="flex min-w-0 items-start gap-3">
              <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-2xl border border-primary/20 bg-primary/10 text-primary">
                <Globe2 className="h-[18px] w-[18px]" aria-hidden />
              </span>
              <div className="min-w-0">
                <h3 className="text-sm font-semibold text-foreground">
                  {t("collab.public_section") || "Link pubblico (fuori dalla piattaforma)"}
                </h3>
                <p className="mt-0.5 text-xs leading-relaxed text-muted-foreground">
                  {t("collab.public_hint") ||
                    "Chiunque abbia il link può leggere la chat senza login, inclusi i messaggi degli altri collaboratori. File e dettagli interni non vengono mai mostrati."}
                </p>
              </div>
            </div>
            {!linkLoading ? (
              <span
                className={cn(
                  "inline-flex shrink-0 items-center gap-1 rounded-full border px-2.5 py-1 text-[10px] font-semibold",
                  link.active
                    ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300"
                    : "border-border/70 bg-muted/40 text-muted-foreground",
                )}
              >
                <span
                  className={cn(
                    "h-1.5 w-1.5 rounded-full",
                    link.active ? "bg-emerald-500" : "bg-muted-foreground/50",
                  )}
                  aria-hidden
                />
                {link.active ? (t("collab.link_active") || "Attivo") : (t("collab.link_inactive") || "Non attivo")}
              </span>
            ) : null}
          </div>

          {linkLoading ? (
            <div className="flex items-center justify-center gap-2 rounded-2xl border border-dashed border-border/70 bg-background/30 py-8 text-xs text-muted-foreground">
              <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
              {t("collab.loading") || "Caricamento…"}
            </div>
          ) : link.active ? (
            <div className="space-y-3">
              <div className="flex items-center gap-2 rounded-2xl border border-border/80 bg-background/70 p-1.5 pl-3 shadow-xs">
                <Link2 className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden />
                <input
                  readOnly
                  value={absoluteUrl(link)}
                  onFocus={(e) => e.currentTarget.select()}
                  aria-label={t("collab.public_link") || "Link pubblico"}
                  className="min-w-0 flex-1 bg-transparent text-xs text-foreground outline-none"
                />
                <button
                  type="button"
                  onClick={() => void copy()}
                  className={cn(
                    "focus-ring inline-flex shrink-0 items-center gap-1.5 rounded-xl px-2.5 py-1.5 text-xs font-semibold transition",
                    copied
                      ? "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300"
                      : "bg-primary/10 text-primary hover:bg-primary/15",
                  )}
                >
                  {copied ? <Check className="h-3.5 w-3.5" aria-hidden /> : <Copy className="h-3.5 w-3.5" aria-hidden />}
                  {copied ? (t("collab.copied") || "Copiato") : (t("collab.copy") || "Copia")}
                </button>
                <a
                  href={link.path || "#"}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="focus-ring shrink-0 rounded-xl border border-border/70 bg-background p-1.5 text-muted-foreground transition hover:bg-muted hover:text-foreground"
                  title={t("collab.open_link") || "Apri"}
                >
                  <ExternalLink className="h-3.5 w-3.5" aria-hidden />
                </a>
              </div>

              <div className="flex flex-wrap items-center justify-between gap-2">
                <p className="text-[11px] text-muted-foreground">
                  {link.expires_at
                    ? t("collab.expires_at", { date: link.expires_at }) ||
                      `Scade il ${link.expires_at}`
                    : t("collab.no_expiry") || "Nessuna scadenza"}
                </p>
                <div className="flex flex-wrap gap-2">
                  <button
                    type="button"
                    disabled={linkBusy}
                    onClick={() => void createOrRotate()}
                    className={secondaryBtn}
                  >
                    {linkBusy ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />
                    ) : (
                      <RefreshCw className="h-3.5 w-3.5" aria-hidden />
                    )}
                    {t("collab.rotate") || "Ruota link"}
                  </button>
                  <button
                    type="button"
                    disabled={linkBusy}
                    onClick={() => void revoke()}
                    className="focus-ring inline-flex items-center justify-center gap-1.5 rounded-xl border border-destructive/40 bg-destructive/[0.06] px-4 py-2 text-xs font-semibold text-destructive transition hover:bg-destructive/10 disabled:opacity-50"
                  >
                    <Trash2 className="h-3.5 w-3.5" aria-hidden />
                    {t("collab.revoke") || "Revoca"}
                  </button>
                </div>
              </div>
            </div>
          ) : (
            <div className="flex flex-col gap-3 rounded-2xl border border-dashed border-border/70 bg-background/30 p-4 sm:flex-row sm:items-end sm:justify-between">
              <label className="block space-y-1.5 text-xs text-muted-foreground">
                <span className="font-medium text-foreground">
                  {t("collab.expiry_label") || "Scadenza"}
                </span>
                <select
                  value={expiresDays}
                  onChange={(e) => setExpiresDays(e.target.value)}
                  className="block w-full min-w-40 rounded-xl border border-border/80 bg-background px-3 py-2 text-xs text-foreground outline-none focus:border-zinc-400 focus:ring-2 focus:ring-zinc-400/20 sm:w-auto"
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
                className="focus-ring inline-flex cursor-pointer items-center justify-center gap-2 rounded-xl bg-zinc-900 px-4 py-2.5 text-xs font-semibold text-white shadow-sm transition hover:bg-zinc-800 disabled:opacity-50 dark:bg-zinc-100 dark:text-zinc-900 dark:hover:bg-white"
              >
                {linkBusy ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />
                ) : (
                  <Link2 className="h-3.5 w-3.5" aria-hidden />
                )}
                {t("collab.create_link") || "Crea link pubblico"}
              </button>
            </div>
          )}
        </section>
      </div>
    </ModalShell>
  );
}
