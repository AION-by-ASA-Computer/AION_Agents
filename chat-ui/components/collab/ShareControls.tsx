"use client";

/**
 * Header controls for collaborative chats: visibility chip, presence avatars
 * and (owner only) the "Share" button opening `ShareDialog`.
 */

import { useState } from "react";
import { Eye, Share2, Users } from "lucide-react";

import type { CollabParticipant } from "@/lib/collab/use-conversation-events";
import type { ConversationCapabilities, ConversationSharingDetails } from "@/lib/api/aion";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";
import { ShareDialog } from "./ShareDialog";

type Details = (ConversationSharingDetails & {
  project?: { slug: string; name: string } | null;
}) | null;

function initials(name: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  if (!parts.length) return "?";
  return (parts[0][0] + (parts.length > 1 ? parts[parts.length - 1][0] : "")).toUpperCase();
}

export function ShareControls({
  conversationId,
  userId,
  token,
  details,
  capabilities,
  participants,
  projectParticipants,
  anonymousViewers = 0,
  onChanged,
}: {
  conversationId: string;
  userId: string;
  token?: string | null;
  details: Details;
  capabilities: ConversationCapabilities | null;
  participants: CollabParticipant[];
  /** Project-wide presence (every chat of the project); falls back to chat presence. */
  projectParticipants?: CollabParticipant[];
  anonymousViewers?: number;
  onChanged: () => void;
}) {
  const t = useT();
  const [open, setOpen] = useState(false);
  const isOwner = Boolean(capabilities?.is_owner ?? details?.is_owner);
  const shared = details?.visibility === "project";
  if (!details) return null;

  // Presence: one entry per distinct user; include the caller (marked "tu")
  // so the hover list shows everyone present in the project/chat.
  const byUser = new Map<string, string>();
  const presenceSource =
    projectParticipants && projectParticipants.length
      ? projectParticipants
      : participants;
  for (const p of presenceSource) {
    const id = p.user_id || "";
    if (!id) continue;
    if (!byUser.has(id)) byUser.set(id, p.display_name || id);
  }
  const people = Array.from(byUser.entries());
  // Show collaborators first, then the caller at the end.
  people.sort(([aid], [bid]) => Number(aid === userId) - Number(bid === userId));
  const shown = people.slice(0, 4);
  const extra = people.length - shown.length;
  const presenceLabel = `${t("collab.present_now") || "Presenti ora"} (${people.length})${
    anonymousViewers > 0 ? ` + ${anonymousViewers} anonimi` : ""
  }`;

  return (
    <div className="flex min-w-0 items-center gap-1.5">
      {shared ? (
        <span
          title={t("collab.shared_badge_title") || "Visible to every member of the project with live updates"}
          className="inline-flex items-center gap-1 rounded-full border border-primary/25 bg-primary/10 px-2 py-0.5 text-[11px] font-medium text-primary"
        >
          <Eye className="h-3 w-3" aria-hidden />
          <span className="hidden sm:inline">
            {t("collab.visibility_project") || "Condivisa nel progetto"}
          </span>
        </span>
      ) : null}
      {people.length > 0 || anonymousViewers > 0 ? (
        <div
          className="group/presence relative inline-flex items-center"
          tabIndex={0}
          role="group"
          aria-label={presenceLabel}
        >
          <span className="inline-flex cursor-default items-center gap-1.5 rounded-full border border-black/[0.08] bg-card/60 px-1.5 py-1 shadow-2xs backdrop-blur-xl transition-colors hover:bg-muted/60 dark:border-white/[0.08] dark:bg-card/40">
            <Users className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden />
            <span className="flex -space-x-2">
              {shown.map(([id, name]) => (
                <span
                  key={id}
                  className={cn(
                    "relative inline-flex h-7 w-7 items-center justify-center rounded-full border-2 border-background bg-primary/15 text-[11px] font-semibold text-primary shadow-2xs",
                    id === userId && "bg-primary/25",
                  )}
                  aria-label={id === userId ? `${name} (${t("collab.you") || "Tu"})` : name}
                >
                  {initials(name)}
                </span>
              ))}
              {extra > 0 ? (
                <span className="inline-flex h-7 min-w-7 items-center justify-center rounded-full border-2 border-background bg-muted px-1 text-[10px] font-semibold text-muted-foreground">
                  +{extra}
                </span>
              ) : null}
            </span>
            {anonymousViewers > 0 ? (
              <span className="pr-1 text-[11px] font-medium text-muted-foreground">
                {anonymousViewers}
              </span>
            ) : null}
          </span>

          {/* Hover / keyboard-focus card with the full list of people present. */}
          <div className="pointer-events-none invisible absolute right-0 top-full z-[120] w-max pt-2 opacity-0 transition-all duration-150 group-hover/presence:visible group-hover/presence:opacity-100 group-focus-within/presence:visible group-focus-within/presence:opacity-100">
            <div className="min-w-[12rem] max-w-[18rem] rounded-2xl border border-border bg-popover p-2.5 text-popover-foreground shadow-2xl">
              <p className="mb-1.5 px-1 text-[10px] font-semibold uppercase tracking-[0.12em] text-muted-foreground">
                {t("collab.present_now") || "Presenti ora"} · {people.length}
                {anonymousViewers > 0 ? ` + ${anonymousViewers}` : ""}
              </p>
              <ul className="space-y-1">
                {people.map(([id, name]) => (
                  <li key={id} className="flex items-center gap-2 rounded-lg px-1 py-0.5 text-xs">
                    <span
                      className={cn(
                        "inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-primary/15 text-[10px] font-semibold text-primary",
                        id === userId && "bg-primary/25",
                      )}
                      aria-hidden
                    >
                      {initials(name)}
                    </span>
                    <span className="min-w-0 flex-1 truncate font-medium">{name}</span>
                    {id === userId ? (
                      <span className="shrink-0 text-[10px] text-muted-foreground">
                        ({t("collab.you") || "Tu"})
                      </span>
                    ) : null}
                  </li>
                ))}
              </ul>
              {anonymousViewers > 0 ? (
                <p className="mt-1.5 border-t border-border/60 px-1 pt-1.5 text-[11px] text-muted-foreground">
                  + {anonymousViewers} {t("collab.anonymous_viewers") || "ospiti dal link pubblico"}
                </p>
              ) : null}
            </div>
          </div>
        </div>
      ) : null}
      {isOwner ? (
        <button
          type="button"
          onClick={() => setOpen(true)}
          className="focus-ring inline-flex shrink-0 items-center gap-1.5 rounded-full border border-black/[0.08] bg-card/60 px-2.5 py-1 text-[11px] font-medium text-muted-foreground shadow-2xs backdrop-blur-xl transition hover:bg-muted/60 hover:text-foreground dark:border-white/[0.08] dark:bg-card/40"
          title={t("collab.share_title") || "Condividi chat"}
          aria-label={t("collab.share_title") || "Condividi chat"}
        >
          <Share2 className="h-3.5 w-3.5" aria-hidden />
          <span className="hidden md:inline">{t("collab.share") || "Condividi"}</span>
        </button>
      ) : null}
      {open ? (
        <ShareDialog
          conversation={{
            id: conversationId,
            visibility: details.visibility,
            project: details.project ?? null,
            is_owner: isOwner,
          }}
          userId={userId}
          token={token}
          onClose={() => setOpen(false)}
          onChanged={onChanged}
        />
      ) : null}
    </div>
  );
}
