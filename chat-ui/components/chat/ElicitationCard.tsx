"use client";

/**
 * Approval request of a remote MCP server (form elicitation), e.g. Gmail asking
 * "allow the agent to read these emails?".
 *
 * Two shapes, same component in the normal and compact timeline views:
 * - pending: a card with the server's own Markdown message and one button per
 *   choice the server offered (labels verbatim: Google asks clients not to
 *   hardcode them). A click posts the answer; the waiting tool call resumes
 *   (`src/runtime/elicitation_wait_registry.py`).
 * - resolved: a one-line notice ("Permission granted / denied / no answer")
 *   that stays in the conversation. The backend timeline persists it without
 *   the message (`TimelineBuilder._apply_elicitation_event`), so it survives a
 *   reload; a persisted card still "pending" (stream cut) reads as unanswered.
 */

import { useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { Clock, Loader2, ShieldCheck, ShieldQuestion, ShieldX } from "lucide-react";

import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";
import { answerElicitation } from "@/lib/api/aion";
import { useStoredUserId } from "@/lib/auth/use-stored-auth";
import type { ElicitationSegment } from "@/lib/sse/types";

/** Server values that mean "don't allow" (Google: DENY_ONCE). */
function isDenyValue(value: string | null | undefined): boolean {
  return String(value || "").toUpperCase().startsWith("DENY");
}

/** "gmail" -> "Gmail": registry slugs are lowercase, the UI shows a name. */
function serverName(slug: string): string {
  const s = slug.replace(/[_-]+/g, " ").trim();
  return s ? s.charAt(0).toUpperCase() + s.slice(1) : slug;
}

type Outcome = "granted" | "denied" | "unanswered";

/** Final outcome of a card, or null while the user can still answer it. */
function outcomeOf(seg: ElicitationSegment, sentChoice: string | null): Outcome | null {
  const choice = seg.choice ?? sentChoice;
  if (seg.status === "pending") {
    if (sentChoice !== null) return isDenyValue(sentChoice) ? "denied" : "granted";
    // Restored from history with no live stream behind it: it can no longer be answered.
    return seg.options.length === 0 ? "unanswered" : null;
  }
  if (seg.status === "expired") return "unanswered";
  if (seg.status === "declined") return "denied";
  return isDenyValue(choice) ? "denied" : "granted";
}

const OUTCOME_STYLE: Record<Outcome, { icon: typeof ShieldCheck; tone: string; iconTone: string }> = {
  granted: {
    icon: ShieldCheck,
    tone: "border-emerald-600/25 bg-emerald-500/[0.06]",
    iconTone: "text-emerald-600 dark:text-emerald-400",
  },
  denied: {
    icon: ShieldX,
    tone: "border-destructive/25 bg-destructive/[0.05]",
    iconTone: "text-destructive",
  },
  unanswered: {
    icon: Clock,
    tone: "border-border/60 bg-muted/30",
    iconTone: "text-muted-foreground",
  },
};

type Props = {
  seg: ElicitationSegment;
  conversationId?: string;
  token?: string | null;
};

export function ElicitationCard({ seg, conversationId, token }: Props) {
  const t = useT();
  const userId = useStoredUserId();
  const [sending, setSending] = useState<string | null>(null);
  const [sentChoice, setSentChoice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const name = serverName(seg.server);
  const outcome = outcomeOf(seg, sentChoice);

  async function choose(value: string) {
    if (!conversationId || sending) return;
    setSending(value);
    setError(null);
    try {
      // "Don't allow" is also an `accept` carrying DENY_ONCE: that is how the
      // spec expresses an explicit denial (decline/cancel mean "dismissed").
      await answerElicitation(conversationId, seg.id, { action: "accept", choice: value }, userId, token);
      setSentChoice(value);
    } catch (e) {
      const code = e instanceof Error ? e.message : "";
      setError(
        code === "expired"
          ? t("chat.elicitation.error_expired")
          : code === "already_answered"
            ? t("chat.elicitation.error_answered")
            : t("chat.elicitation.error_generic"),
      );
    } finally {
      setSending(null);
    }
  }

  // Resolved: a single quiet line that keeps the decision visible in the chat.
  if (outcome) {
    const style = OUTCOME_STYLE[outcome];
    const Icon = style.icon;
    const choice = seg.choice ?? sentChoice;
    const choiceLabel =
      seg.choiceLabel || seg.options.find((o) => o.value === choice)?.label || null;
    return (
      <div
        className={cn(
          "inline-flex max-w-2xl flex-wrap items-center gap-x-2 gap-y-0.5 rounded-lg border px-2.5 py-1.5 text-[0.857em] leading-snug",
          style.tone,
        )}
        role="status"
      >
        <Icon className={cn("size-3.5 shrink-0", style.iconTone)} strokeWidth={2.2} aria-hidden />
        <span className="font-medium text-foreground">{t(`chat.elicitation.${outcome}`)}</span>
        <span className="flex min-w-0 items-center gap-1.5 text-muted-foreground">
          <span aria-hidden className="text-muted-foreground/50">·</span>
          <span>{name}</span>
          {seg.toolName ? (
            <>
              <span aria-hidden className="text-muted-foreground/50">·</span>
              <code className="truncate font-mono text-[0.92em]">{seg.toolName}</code>
            </>
          ) : null}
          {outcome === "granted" && choiceLabel ? (
            <>
              <span aria-hidden className="text-muted-foreground/50">·</span>
              <span>{choiceLabel}</span>
            </>
          ) : null}
        </span>
      </div>
    );
  }

  const allowOptions = seg.options.filter((o) => !isDenyValue(o.value));
  const denyOptions = seg.options.filter((o) => isDenyValue(o.value));

  return (
    <div
      className="max-w-2xl rounded-xl border border-amber-500/35 bg-amber-500/[0.04] text-[0.857em] shadow-[0_1px_2px_hsl(var(--foreground)/0.04),0_4px_14px_-6px_hsl(38_92%_50%/0.18)]"
      role="group"
      aria-label={t("chat.elicitation.heading", { server: name })}
    >
      <div className="flex items-center gap-3 px-3 pt-2.5">
        <span
          className="flex size-8 shrink-0 items-center justify-center rounded-full bg-amber-500/12 text-amber-700 ring-1 ring-amber-500/25 dark:text-amber-300"
          aria-hidden
        >
          <ShieldQuestion className="size-4" strokeWidth={1.9} />
        </span>
        <span className="min-w-0 flex-1">
          <span className="block font-semibold leading-snug text-foreground">
            {t("chat.elicitation.heading", { server: name })}
          </span>
          <span className="mt-0.5 flex min-w-0 items-center gap-1.5 leading-snug text-muted-foreground">
            <span className="shrink-0">{t("chat.elicitation.wants")}</span>
            <code className="truncate font-mono text-[0.92em] text-foreground/80">{seg.toolName}</code>
          </span>
        </span>
      </div>

      {seg.message ? (
        <div className="prose-chat mx-3 mt-2.5 max-h-56 overflow-y-auto rounded-lg bg-background/70 px-3 py-2 ring-1 ring-border/50">
          <ReactMarkdown remarkPlugins={[remarkGfm]}>{seg.message}</ReactMarkdown>
        </div>
      ) : null}

      <div className="flex flex-wrap items-center gap-2 px-3 pb-3 pt-3">
        {allowOptions.map((opt, i) => (
          <button
            key={opt.value}
            type="button"
            disabled={Boolean(sending) || !conversationId}
            onClick={() => void choose(opt.value)}
            className={cn(
              "focus-ring inline-flex h-8 items-center gap-1.5 rounded-lg px-3 font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-60",
              i === 0
                ? "bg-primary text-primary-foreground hover:bg-primary/90"
                : "border border-border bg-background text-foreground hover:bg-muted",
            )}
          >
            {sending === opt.value ? <Loader2 className="size-3.5 motion-safe:animate-spin" aria-hidden /> : null}
            {opt.label}
          </button>
        ))}
        {denyOptions.map((opt) => (
          <button
            key={opt.value}
            type="button"
            disabled={Boolean(sending) || !conversationId}
            onClick={() => void choose(opt.value)}
            className="focus-ring ml-auto inline-flex h-8 items-center gap-1.5 rounded-lg px-3 font-medium text-muted-foreground transition-colors hover:bg-destructive/10 hover:text-destructive disabled:cursor-not-allowed disabled:opacity-60"
          >
            {sending === opt.value ? <Loader2 className="size-3.5 motion-safe:animate-spin" aria-hidden /> : null}
            {opt.label}
          </button>
        ))}
      </div>

      <p className="border-t border-amber-500/20 px-3 py-2 text-[0.92em] leading-snug text-muted-foreground">
        {error ? (
          <span className="text-destructive" role="alert">
            {error}
          </span>
        ) : (
          t("chat.elicitation.batch_hint")
        )}
      </p>
    </div>
  );
}
