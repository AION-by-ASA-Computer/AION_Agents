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

  // Presence: one chip per distinct named user (not the caller), plus anonymous count.
  const byUser = new Map<string, string>();
  const presenceSource =
    projectParticipants && projectParticipants.length
      ? projectParticipants
      : participants;
  for (const p of presenceSource) {
    const id = p.user_id || "";
    if (!id || id === userId) continue;
    if (!byUser.has(id)) byUser.set(id, p.display_name || id);
  }
  const others = Array.from(byUser.entries());
  const shown = others.slice(0, 4);
  const extra = others.length - shown.length;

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
      {others.length > 0 || anonymousViewers > 0 ? (
        <span
          className="inline-flex items-center gap-1"
          title={others.map(([, name]) => name).join(", ")}
        >
          <Users className="h-3 w-3 text-muted-foreground" aria-hidden />
          <span className="flex -space-x-1.5">
            {shown.map(([id, name]) => (
              <span
                key={id}
                className={cn(
                  "inline-flex h-5 w-5 items-center justify-center rounded-full border border-background bg-primary/15 text-[9px] font-semibold text-primary",
                )}
                aria-label={name}
              >
                {initials(name)}
              </span>
            ))}
            {extra > 0 ? (
              <span className="inline-flex h-5 min-w-5 items-center justify-center rounded-full border border-background bg-muted px-1 text-[9px] font-semibold text-muted-foreground">
                +{extra}
              </span>
            ) : null}
          </span>
          {anonymousViewers > 0 ? (
            <span className="text-[10px] text-muted-foreground">{anonymousViewers}</span>
          ) : null}
        </span>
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
