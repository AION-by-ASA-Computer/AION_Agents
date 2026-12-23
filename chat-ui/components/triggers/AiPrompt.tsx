"use client";

/**
 * "Write it in your own words": sends the sentence to the model and hands back
 * the draft it made. When the model needs an answer first, its question stays
 * here and the next sentence continues the same request. Nothing is saved.
 */

import { useRef, useState } from "react";
import { ArrowUp, Loader2, Sparkles } from "lucide-react";

import { useTriggerText } from "@/components/triggers/text";
import { Note } from "@/components/settings/ui";
import type { AiDraft, TriggerInput, TriggersApi } from "@/lib/triggers/api";
import { getLocale } from "@/lib/i18n/i18n-store";
import { useT } from "@/lib/i18n/use-t";
import { cn } from "@/lib/cn";

const TEXT_MAX = 2000;

export type MadeDraft = Exclude<AiDraft, { type: null }>;

export function AiPrompt({
  api,
  current,
  examples,
  placeholder,
  disabled,
  onDraft,
  onBusy,
}: {
  api: TriggersApi;
  /** The draft on screen, when the person asks to change it. */
  current?: TriggerInput;
  examples?: string[];
  placeholder: string;
  disabled?: boolean;
  onDraft: (made: MadeDraft) => void;
  onBusy?: (busy: boolean) => void;
}) {
  const t = useT();
  const { problem } = useTriggerText();
  const [text, setText] = useState("");
  /** What was said so far when the model asked something back. */
  const [said, setSaid] = useState<string[]>([]);
  const [question, setQuestion] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const box = useRef<HTMLTextAreaElement>(null);

  const send = async () => {
    const words = text.trim();
    if (!words || busy) return;
    const all = question ? [...said, `(${question})`, words] : [words];
    setBusy(true);
    onBusy?.(true);
    setError(null);
    try {
      const made = await api.draft({
        // The latest words matter most when it gets too long.
        text: all.join("\n").slice(-TEXT_MAX),
        language: getLocale(),
        timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
        ...(current && { current }),
      });
      setText("");
      if (made.type) {
        setSaid([]);
        setQuestion("");
        onDraft(made);
      } else {
        setSaid(all);
        setQuestion(made.message);
        box.current?.focus();
      }
    } catch (e) {
      setError(problem(e));
    } finally {
      setBusy(false);
      onBusy?.(false);
    }
  };

  return (
    <div className="flex flex-col gap-3">
      {question ? (
        <p role="status" className="flex items-start gap-2.5 rounded-2xl rounded-tl-md bg-secondary px-4 py-3 text-sm leading-relaxed">
          <Sparkles className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
          {question}
        </p>
      ) : null}
      <div className="flex items-end gap-2 rounded-2xl border border-border bg-background p-2 transition-colors focus-within:border-foreground/40">
        <textarea
          ref={box}
          rows={current ? 1 : 3}
          maxLength={TEXT_MAX}
          value={text}
          disabled={busy || disabled}
          aria-label={placeholder}
          placeholder={placeholder}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            // Enter sends, as in the chat; it must not submit the form around it.
            if (e.key !== "Enter" || e.shiftKey || e.nativeEvent.isComposing) return;
            e.preventDefault();
            void send();
          }}
          className="min-w-0 flex-1 resize-none bg-transparent px-2 py-1.5 text-sm outline-none [field-sizing:content] placeholder:text-muted-foreground/70 max-h-40"
        />
        <button
          type="button"
          aria-label={t("triggers.ai.send")}
          disabled={!text.trim() || busy || disabled}
          onClick={() => void send()}
          className="focus-ring flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-foreground text-background transition-opacity disabled:opacity-35"
        >
          {busy ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden /> : <ArrowUp className="h-4 w-4" aria-hidden />}
        </button>
      </div>
      <p role="status" className={cn("text-xs text-muted-foreground", !busy && "sr-only")}>
        {busy ? t("triggers.ai.working") : ""}
      </p>
      {error ? <Note tone="error">{error}</Note> : null}
      {examples && !busy && !question ? (
        <ul className="flex flex-wrap gap-2">
          {examples.map((example) => (
            <li key={example}>
              <button
                type="button"
                disabled={disabled}
                onClick={() => {
                  setText(example);
                  box.current?.focus();
                }}
                className="focus-ring rounded-xl border border-border px-3 py-1.5 text-left text-xs text-muted-foreground transition-colors hover:border-foreground/40 hover:text-foreground disabled:opacity-50"
              >
                {example}
              </button>
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}
