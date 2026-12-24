"use client";

/**
 * "What's new" modal of the chat (mounted by MainShell): after an update, shows
 * the highlights of the installed version once per browser. Administrator-only
 * upgrade notes are left to the admin panel. Admins can turn it off
 * (admin-ui -> Settings -> Chat).
 * API: GET /release-notes/current (src/api/release_notes.py).
 */

import { useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { apiBase } from "@/lib/config";
import { jsonHeaders } from "@/lib/api/aion";
import { useStoredToken, useStoredUserId } from "@/lib/auth/use-stored-auth";
import { getLocale } from "@/lib/i18n/i18n-store";
import { useT } from "@/lib/i18n/use-t";

const SEEN_KEY = "aion_chat_whats_new_seen";

type Notes = { version: string; title: string; intro: string; highlights: string; url: string };

export function WhatsNewModal() {
  const t = useT();
  const userId = useStoredUserId();
  const token = useStoredToken();
  const ref = useRef<HTMLDialogElement>(null);
  const [notes, setNotes] = useState<Notes | null>(null);

  useEffect(() => {
    let active = true;
    // Notes exist in Italian and English only; other UI languages get English.
    const lang = getLocale() === "it" ? "it" : "en";
    fetch(`${apiBase()}/release-notes/current?lang=${lang}`, { headers: jsonHeaders(userId, token) })
      .then((r) => (r.ok ? (r.json() as Promise<{ version: string; notes: Notes | null; show_in_chat?: boolean }>) : null))
      .then((data) => {
        if (active && data?.notes && data.show_in_chat !== false && localStorage.getItem(SEEN_KEY) !== data.version) setNotes(data.notes);
      })
      .catch(() => {
        // Offline or storage blocked: no modal.
      });
    return () => {
      active = false;
    };
  }, [userId, token]);

  // Native modal dialog: focus trap, Escape and inert background from the browser.
  useEffect(() => {
    const el = ref.current;
    if (notes && el && !el.open) el.showModal();
  }, [notes]);

  if (!notes) return null;

  const close = () => {
    try {
      localStorage.setItem(SEEN_KEY, notes.version);
    } catch {
      // Storage blocked: it may show again on the next load.
    }
    setNotes(null);
  };

  return (
    <dialog
      ref={ref}
      onClose={close}
      aria-labelledby="whats-new-title"
      className="m-auto w-[calc(100%-2rem)] max-w-xl rounded-3xl border border-border bg-card p-6 text-foreground shadow-xl backdrop:bg-black/55"
    >
      <h2 id="whats-new-title" className="text-lg font-semibold">
        {t("whats_new.title", { version: notes.version })}
      </h2>
      {notes.title && <p className="mt-1 text-sm text-muted-foreground">{notes.title}</p>}
      <div className="prose-chat mt-4 [&_ul]:list-disc [&_ul]:pl-5 max-h-[min(55dvh,28rem)] overflow-y-auto pr-1 text-sm">
        <ReactMarkdown remarkPlugins={[remarkGfm]}>
          {[notes.intro, notes.highlights].filter(Boolean).join("\n\n")}
        </ReactMarkdown>
      </div>
      <div className="mt-5 flex items-center justify-between gap-3">
        <a
          href={notes.url}
          target="_blank"
          rel="noopener noreferrer"
          className="text-xs text-muted-foreground underline underline-offset-2 hover:text-foreground"
        >
          {t("whats_new.all_changes")}
        </a>
        <button
          type="button"
          onClick={close}
          className="rounded-xl bg-primary px-4 py-2 text-sm font-medium text-primary-foreground"
        >
          {t("whats_new.got_it")}
        </button>
      </div>
    </dialog>
  );
}
