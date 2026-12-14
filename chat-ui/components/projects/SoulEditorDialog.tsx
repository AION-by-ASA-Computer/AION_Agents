"use client";

/**
 * Full-size editor of the project instructions (`SOUL.md`), opened from the
 * "Istruzioni del progetto" section of the project page.
 *
 * The instructions are a real document (the agent reads them in every chat
 * of the project), so they get a document-sized dialog instead of a small
 * textarea: a "Scrivi" tab with a large Markdown source editor and an
 * "Anteprima" tab rendered as a document (`SoulMarkdown`: headings, lists,
 * quotes, code blocks).
 *
 * - Owner (`canEdit`): write / preview, character counter against the tenant
 *   limit (`max_chars` from `GET /v1/projects/<slug>/soul`), Ctrl/Cmd+S saves
 *   (`PUT .../soul`), closing with unsaved changes asks to discard first.
 * - Members: read-only preview.
 *
 * The backend re-checks ownership and length (`403 project_owner_only`,
 * `project_soul_too_long`).
 */

import { useEffect, useRef, useState } from "react";
import { Eye, FileText, PencilLine, Save } from "lucide-react";

import { ModalShell } from "@/components/my-profiles/ModalShell";
import { ProjectsError, putSoul } from "@/lib/api/projects";
import { useStoredToken, useStoredUserId } from "@/lib/auth/use-stored-auth";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";
import { primaryBtn, secondaryBtn } from "./project-ui";
import { SoulMarkdown } from "./SoulMarkdown";

type Tab = "write" | "preview";

export function SoulEditorDialog({
  slug,
  initial,
  maxChars,
  canEdit,
  onClose,
  onSaved,
}: {
  slug: string;
  /** Saved SOUL.md content when the dialog opens. */
  initial: string;
  maxChars: number;
  /** Owner / super-admin: editing allowed. Otherwise read-only preview. */
  canEdit: boolean;
  onClose: () => void;
  /** Called with the stored content after a successful save. */
  onSaved: (content: string) => void;
}) {
  const t = useT();
  const userId = useStoredUserId();
  const token = useStoredToken();
  const [content, setContent] = useState(initial);
  const [saved, setSaved] = useState(initial);
  // Owners start in the editor (empty instructions: nothing to preview yet);
  // members can only read.
  const [tab, setTab] = useState<Tab>(canEdit ? "write" : "preview");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [confirmDiscard, setConfirmDiscard] = useState(false);
  const textareaRef = useRef<HTMLTextAreaElement>(null);

  const dirty = canEdit && content !== saved;
  const tooLong = content.length > maxChars;

  // Closing never silently drops edits: with unsaved changes the footer asks first.
  const requestClose = () => {
    if (dirty) setConfirmDiscard(true);
    else onClose();
  };

  const save = async () => {
    if (!canEdit || busy || tooLong || !dirty) return;
    setBusy(true);
    setError(null);
    try {
      const out = await putSoul(userId, slug, content, token);
      setSaved(out.content);
      setContent(out.content);
      onSaved(out.content);
    } catch (err) {
      setError(
        err instanceof ProjectsError && err.code === "project_soul_too_long"
          ? t("projects_ws.soul_too_long", { max: err.limit ?? maxChars })
          : err instanceof Error
            ? err.message
            : String(err),
      );
    } finally {
      setBusy(false);
    }
  };

  // Keyboard: Ctrl/Cmd+S saves, Escape closes (through the unsaved-changes guard).
  // A ref keeps the listener stable while still calling the latest handlers.
  const handlers = useRef({ save, requestClose });
  useEffect(() => {
    handlers.current = { save, requestClose };
  });
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
        e.preventDefault();
        void handlers.current.save();
      } else if (e.key === "Escape") {
        e.preventDefault();
        handlers.current.requestClose();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  useEffect(() => {
    if (tab === "write") textareaRef.current?.focus();
  }, [tab]);

  const tabs = canEdit ? (
    <div role="tablist" aria-label={t("projects_ws.instructions")} className="flex rounded-xl border border-border/80 bg-background p-0.5 dark:border-white/10 dark:bg-zinc-900">
      {(
        [
          ["write", PencilLine, t("projects_ws.soul_tab_write")],
          ["preview", Eye, t("projects_ws.soul_tab_preview")],
        ] as const
      ).map(([id, Icon, label]) => (
        <button
          key={id}
          type="button"
          role="tab"
          aria-selected={tab === id}
          onClick={() => setTab(id)}
          className={cn(
            "focus-ring inline-flex cursor-pointer items-center gap-1.5 rounded-[10px] px-3 py-1.5 text-xs font-semibold transition",
            tab === id
              ? "bg-zinc-900 text-white shadow-sm dark:bg-zinc-100 dark:text-zinc-900"
              : "text-muted-foreground hover:text-foreground",
          )}
        >
          <Icon className="h-3.5 w-3.5" aria-hidden />
          {label}
        </button>
      ))}
    </div>
  ) : null;

  const footer = confirmDiscard ? (
    <div className="flex w-full flex-wrap items-center justify-end gap-3">
      <p className="mr-auto text-xs font-medium text-foreground">{t("projects_ws.soul_discard_q")}</p>
      <button type="button" className={secondaryBtn} onClick={() => setConfirmDiscard(false)}>
        {t("projects_ws.soul_keep")}
      </button>
      <button
        type="button"
        className="focus-ring inline-flex cursor-pointer items-center rounded-xl bg-destructive px-4 py-2 text-xs font-semibold text-white transition hover:brightness-110"
        onClick={onClose}
      >
        {t("projects_ws.soul_discard")}
      </button>
    </div>
  ) : (
    <div className="flex w-full flex-wrap items-center justify-end gap-3">
      {canEdit ? (
        <p className="mr-auto flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-muted-foreground">
          <span className={cn("tabular-nums", tooLong && "font-semibold text-destructive")}>
            {content.length.toLocaleString()} / {maxChars.toLocaleString()}
          </span>
          <span aria-live="polite" className={dirty ? "text-amber-700 dark:text-amber-300" : undefined}>
            {dirty ? t("projects_ws.soul_unsaved") : t("projects_ws.soul_saved")}
          </span>
          <span className="hidden sm:inline">{t("projects_ws.soul_shortcut")}</span>
        </p>
      ) : (
        <p className="mr-auto text-[11px] text-muted-foreground">{t("projects_ws.soul_readonly")}</p>
      )}
      {error ? <p className="basis-full text-right text-xs text-destructive sm:basis-auto">{error}</p> : null}
      <button type="button" className={secondaryBtn} onClick={requestClose}>
        {canEdit ? t("btn.cancel") : t("projects_ws.close")}
      </button>
      {canEdit ? (
        <button type="button" className={primaryBtn} disabled={busy || tooLong || !dirty} onClick={() => void save()}>
          <Save className="h-3.5 w-3.5" aria-hidden />
          {busy ? t("projects_ws.saving") : t("btn.save")}
        </button>
      ) : null}
    </div>
  );

  return (
    <ModalShell
      full
      icon={<FileText className="h-5 w-5" aria-hidden />}
      title={t("projects_ws.instructions")}
      subtitle={t("projects_ws.soul_subtitle")}
      closeLabel={t("projects_ws.close")}
      onClose={requestClose}
      headerExtra={tabs}
      bodyClassName="flex flex-col"
      footer={footer}
    >
      {/* On phones the tabs move from the header into the body. */}
      {tabs ? <div className="border-b border-border/60 px-4 py-2 sm:hidden dark:border-white/10">{tabs}</div> : null}
      {tab === "write" && canEdit ? (
        <textarea
          ref={textareaRef}
          value={content}
          onChange={(e) => setContent(e.target.value)}
          spellCheck
          placeholder={t("projects_ws.instructions_placeholder")}
          aria-label={t("projects_ws.instructions")}
          className="min-h-0 w-full flex-1 resize-none bg-transparent px-6 py-5 font-mono text-[13px] leading-relaxed text-foreground outline-none placeholder:text-muted-foreground/70 sm:px-10 sm:py-8"
        />
      ) : (
        <div className="min-h-0 flex-1 overflow-y-auto px-6 py-5 sm:px-10 sm:py-8">
          {content.trim() ? (
            <SoulMarkdown content={content} className="mx-auto max-w-[72ch]" />
          ) : (
            <p className="mx-auto max-w-[72ch] text-sm text-muted-foreground">{t("projects_ws.soul_preview_empty")}</p>
          )}
        </div>
      )}
    </ModalShell>
  );
}
