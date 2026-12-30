"use client";

/**
 * Editor of a skill written by the organisation (new or existing), as a page of the
 * Plugins section: name, tags, description, Markdown text, and the AI help of the
 * former Skill page. State and requests are in `useSkills`; skills of AION and of the
 * marketplaces are read-only and never get here.
 */
import { Loader2, Sparkles, Wand2 } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { BlockMarkdownEditor } from "@/components/BlockMarkdownEditor";
import { PageToast } from "@/components/PageToast";
import { skillSlug, useSkills } from "@/components/skills/useSkills";
import { inputCls, solidBtn } from "@/components/ui/classes";
import { LeaveDialog } from "@/components/ui/ConfirmDialogs";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";
import type { Target } from "./dialogs";
import { Bar, Current, Loading, PAGE, Spinner } from "./parts";

/**
 * @param name skill to edit; null for a new one
 * @param into plugin a new skill is added to; one of its own without
 * @param onSaved gets the name it was saved with (it can be renamed)
 */
export function SkillEditor({ name, into, onSaved, onClose }: { name: string | null; into?: Target; onSaved: (name: string) => void; onClose: () => void }) {
  const t = useT();
  const k = "admin_skills";
  const s = useSkills(name, into?.id);
  const { selected, save, dirty, busy } = s;
  const [prompt, setPrompt] = useState("");
  const [leaving, setLeaving] = useState(false);
  const [touched, setTouched] = useState(false);
  const canSave = !!selected && !busy && (dirty || !s.isPersisted);
  // A new skill is always "unsaved": ask only when something was typed.
  const unsaved = dirty && (s.isPersisted || touched);
  const renaming = s.isPersisted && !!selected && skillSlug(selected.name) !== s.persistedName;
  const update = (patch: Parameters<typeof s.update>[0]) => {
    setTouched(true);
    s.update(patch);
  };

  const submit = useCallback(async () => {
    const saved = await save();
    if (saved) onSaved(saved);
  }, [save, onSaved]);

  // Ctrl/Cmd+S saves the skill instead of the browser's "save page".
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && !e.altKey && e.key.toLowerCase() === "s") {
        e.preventDefault();
        if (canSave) void submit();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [canSave, submit]);

  // On a new skill the AI writes the first draft; afterwards it edits the current one.
  const drafting = !s.isPersisted && !touched;
  const askAi = async () => {
    if (await (drafting ? s.generate(prompt) : s.refine(prompt))) {
      setPrompt("");
      setTouched(true);
    }
  };
  const thinking = s.wizardLoading || s.refineLoading;

  const field = (key: "name" | "tags" | "description", className?: string) => (
    <label className={cn("flex flex-col gap-1.5", className)}>
      <span className="text-sm font-medium">{t(`${k}.editor.${key}`)}</span>
      <input
        type="text"
        value={selected?.[key] ?? ""}
        // An imported skill keeps the name its plugin gave it.
        readOnly={key === "name" && !!name?.includes("__")}
        onChange={(e) => update({ [key]: key === "name" ? e.target.value.toLowerCase().replace(/\s+/g, "_") : e.target.value })}
        placeholder={t(`${k}.editor.${key}_placeholder`)}
        className={cn(inputCls, key === "name" && "font-mono")}
      />
      {key === "name" && renaming ? <span className="text-xs text-muted-foreground">{t(`${k}.editor.name_hint`)}</span> : null}
    </label>
  );

  const close = () => (unsaved ? setLeaving(true) : onClose());
  return (
    <>
      <Bar
        onBack={close}
        actions={
          <>
            <button type="button" className="pl-btn" onClick={close}>
              {t("admin_plugins.cancel")}
            </button>
            <button type="button" className="pl-btn pri" onClick={() => void submit()} disabled={!canSave}>
              {busy ? <Spinner /> : null}
              {t(`${k}.editor.save`)}
            </button>
          </>
        }
      >
        <Current>{name ?? (into ? t("admin_plugins.into.title", { what: t("admin_plugins.add.skill"), name: into.name }) : t("admin_plugins.add.skill"))}</Current>
      </Bar>
      <div className={cn(PAGE, "flex flex-col gap-5 pb-20 pt-6")}>
        {!selected ? (
          <Loading>{t("admin_plugins.skill.loading")}</Loading>
        ) : (
          <>
            <form
              className="pl-panel flex flex-col gap-2 p-4 sm:flex-row"
              onSubmit={(e) => {
                e.preventDefault();
                void askAi();
              }}
            >
              <input
                type="text"
                value={prompt}
                onChange={(e) => setPrompt(e.target.value)}
                placeholder={t(drafting ? `${k}.wizard.placeholder` : `${k}.ai.placeholder`)}
                aria-label={t(drafting ? `${k}.wizard.title` : `${k}.ai.toggle`)}
                className={cn(inputCls, "flex-1")}
              />
              <button type="submit" className={cn(solidBtn, "h-auto min-h-9")} disabled={thinking || !prompt.trim()}>
                {thinking ? <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden /> : drafting ? <Wand2 className="h-3.5 w-3.5" aria-hidden /> : <Sparkles className="h-3.5 w-3.5" aria-hidden />}
                {t(drafting ? `${k}.wizard.generate` : `${k}.ai.apply`)}
              </button>
            </form>
            <div className="grid gap-4 @[720px]:grid-cols-2">
              {field("name")}
              {field("tags")}
              {field("description", "@[720px]:col-span-2")}
            </div>
            <div>
              <h2 className="mb-1.5 text-sm font-medium">{t(`${k}.editor.content`)}</h2>
              <BlockMarkdownEditor value={selected.content} onChange={(content) => update({ content })} height={560} placeholder={t(`${k}.editor.content_placeholder`)} allowTasks={false} />
            </div>
          </>
        )}
      </div>
      {leaving ? <LeaveDialog ns={`${k}.leave`} t={t} onStay={() => setLeaving(false)} onLeave={onClose} /> : null}
      <PageToast toast={s.toast} onDismiss={() => s.setToast(null)} />
    </>
  );
}
