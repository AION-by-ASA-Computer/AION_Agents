"use client";

/**
 * Project settings shown inside the right-hand dock panel (project page tab
 * and project chats). There is no modal: owner/admins edit name, description,
 * default visibility of new chats, and (owner only) delete the project with a
 * confirmation modal. Every write is re-checked by the backend.
 */

import { useCallback, useEffect, useState } from "react";
import { AlertTriangle, Check, Loader2, Save, Settings2, Trash2 } from "lucide-react";

import { ModalShell } from "@/components/my-profiles/ModalShell";
import { deleteProject, updateProject, type Project } from "@/lib/api/projects";
import { useStoredToken, useStoredUserId } from "@/lib/auth/use-stored-auth";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";
import { dangerBtn, fieldCls, primaryBtn, secondaryBtn, sectionCls } from "./project-ui";

/** Destructive confirmation modal (type the exact project name to enable). */
export function DeleteProjectDialog({
  project,
  onClose,
  onDeleted,
}: {
  project: Project;
  onClose: () => void;
  onDeleted: () => void;
}) {
  const t = useT();
  const userId = useStoredUserId();
  const token = useStoredToken();
  const [typed, setTyped] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const confirm = async () => {
    setBusy(true);
    setError(null);
    try {
      await deleteProject(userId, project.slug, token);
      onDeleted();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setBusy(false);
    }
  };

  return (
    <ModalShell
      danger
      icon={<Trash2 className="h-5 w-5" aria-hidden />}
      title={t("projects_ws.delete_title")}
      subtitle={project.name}
      closeLabel={t("btn.cancel")}
      onClose={onClose}
      footer={
        <>
          <button type="button" className={secondaryBtn} onClick={onClose}>
            {t("btn.cancel")}
          </button>
          <button
            type="button"
            disabled={busy || typed.trim() !== project.name.trim()}
            className="focus-ring inline-flex cursor-pointer items-center justify-center gap-1.5 rounded-xl bg-destructive px-4 py-2 text-xs font-semibold text-white transition hover:brightness-110 disabled:cursor-not-allowed disabled:opacity-50 sm:text-sm"
            onClick={() => void confirm()}
          >
            {busy ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />
            ) : (
              <Trash2 className="h-3.5 w-3.5" aria-hidden />
            )}
            {busy ? t("projects_ws.deleting") : t("projects_ws.delete")}
          </button>
        </>
      }
    >
      <div className="space-y-4 text-sm">
        <div className="rounded-2xl border border-destructive/25 bg-destructive/5 p-4 text-muted-foreground">
          {t("projects_ws.delete_body")}
        </div>
        <label className="block space-y-2">
          <span className="text-xs font-medium text-foreground">
            {t("projects_ws.delete_confirm", { name: project.name })}
          </span>
          <input
            autoFocus
            value={typed}
            onChange={(e) => setTyped(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && typed.trim() === project.name.trim()) void confirm();
            }}
            className={fieldCls}
          />
        </label>
        {error ? <p className="text-xs text-destructive">{error}</p> : null}
      </div>
    </ModalShell>
  );
}

export function ProjectSettingsPanel({
  project,
  onChanged,
  onDeleted,
}: {
  project: Project;
  onChanged: (project: Project) => void;
  onDeleted: () => void;
}) {
  const t = useT();
  const userId = useStoredUserId();
  const token = useStoredToken();
  const [name, setName] = useState(project.name);
  const [description, setDescription] = useState(project.description ?? "");
  const [defaultVisibility, setDefaultVisibility] = useState<"private" | "project">(
    project.default_chat_visibility === "project" ? "project" : "private",
  );
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [deleting, setDeleting] = useState(false);

  // Reload local fields when the project is refreshed from the server.
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- sync form with refreshed project
    setName(project.name);
    setDescription(project.description ?? "");
    setDefaultVisibility(project.default_chat_visibility === "project" ? "project" : "private");
  }, [project.id, project.name, project.description, project.default_chat_visibility]);

  const dirty =
    name.trim() !== project.name ||
    description.trim() !== (project.description ?? "").trim() ||
    defaultVisibility !== (project.default_chat_visibility === "project" ? "project" : "private");

  const save = useCallback(async () => {
    if (!dirty || busy) return;
    setBusy(true);
    setError(null);
    setSaved(false);
    try {
      const updated = await updateProject(
        userId,
        project.slug,
        {
          name: name.trim(),
          description: description.trim() || null,
          default_chat_visibility: defaultVisibility,
        },
        token,
      );
      onChanged(updated);
      setSaved(true);
      window.setTimeout(() => setSaved(false), 2200);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }, [busy, defaultVisibility, description, dirty, name, onChanged, project.slug, token, userId]);

  if (!project.can_manage) {
    return (
      <div className="p-4 text-xs text-muted-foreground">
        {t("projects_ws.settings_requires_permission") ||
          "Solo il proprietario e gli admin del progetto possono modificare queste impostazioni."}
      </div>
    );
  }

  return (
    <div className="space-y-4 p-4">
      <div className="flex items-start gap-3">
        <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-2xl border border-primary/20 bg-primary/10 text-primary">
          <Settings2 className="h-[18px] w-[18px]" aria-hidden />
        </span>
        <div className="min-w-0">
          <h2 className="text-sm font-semibold tracking-tight text-foreground">
            {t("projects_ws.settings")}
          </h2>
          <p className="mt-0.5 text-xs leading-relaxed text-muted-foreground">
            {t("projects_ws.settings_panel_hint") ||
              "Dettagli del progetto e comportamento delle nuove chat. I membri si gestiscono dalla scheda accanto."}
          </p>
        </div>
      </div>

      <section className={cn(sectionCls, "space-y-4 p-4")}>
        <div>
          <h3 className="text-xs font-semibold uppercase tracking-[0.1em] text-muted-foreground">
            {t("projects_ws.settings_details") || "Dettagli"}
          </h3>
        </div>
        <label className="block space-y-1.5">
          <span className="text-xs font-medium text-foreground">{t("projects_ws.field_name")}</span>
          <input
            value={name}
            maxLength={256}
            onChange={(e) => setName(e.target.value)}
            className={fieldCls}
          />
        </label>
        <label className="block space-y-1.5">
          <span className="text-xs font-medium text-foreground">
            {t("projects_ws.field_description")}{" "}
            <span className="font-normal text-muted-foreground">· {t("projects_ws.optional")}</span>
          </span>
          <textarea
            rows={3}
            value={description}
            maxLength={4000}
            onChange={(e) => setDescription(e.target.value)}
            className={`${fieldCls} resize-none`}
          />
        </label>
      </section>

      <section className={cn(sectionCls, "space-y-3 p-4")}>
        <div>
          <h3 className="text-xs font-semibold uppercase tracking-[0.1em] text-muted-foreground">
            {t("projects_ws.settings_chats") || "Nuove chat"}
          </h3>
          <p className="mt-1 text-xs leading-relaxed text-muted-foreground">
            {t("collab.default_visibility_hint") ||
              "Si applica alle chat create da ora in poi. Il proprietario può cambiare la visibilità di ogni chat."}
          </p>
        </div>
        <div className="grid gap-2">
          {(
            [
              {
                value: "private" as const,
                title: `🔒 ${t("collab.visibility_private") || "Privata"}`,
                desc: t("collab.visibility_private_hint") || "Solo il proprietario può aprirla.",
              },
              {
                value: "project" as const,
                title: `👥 ${t("collab.visibility_project") || "Condivisa nel progetto"}`,
                desc:
                  t("collab.visibility_project_hint") ||
                  "Visibile a tutti i membri, in tempo reale.",
              },
            ]
          ).map((opt) => {
            const active = defaultVisibility === opt.value;
            return (
              <button
                key={opt.value}
                type="button"
                onClick={() => setDefaultVisibility(opt.value)}
                className={cn(
                  "flex items-start gap-3 rounded-xl border px-3 py-2.5 text-left transition",
                  active
                    ? "border-primary/60 bg-primary/[0.07] ring-1 ring-primary/25"
                    : "border-border/70 bg-background/40 hover:bg-muted/50",
                )}
                aria-pressed={active}
              >
                <span
                  className={cn(
                    "mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded-full border",
                    active
                      ? "border-primary bg-primary text-primary-foreground"
                      : "border-muted-foreground/40",
                  )}
                  aria-hidden
                >
                  {active ? <Check className="h-3 w-3" /> : null}
                </span>
                <span className="min-w-0">
                  <span className="block text-xs font-semibold text-foreground">{opt.title}</span>
                  <span className="mt-0.5 block text-[11px] leading-relaxed text-muted-foreground">
                    {opt.desc}
                  </span>
                </span>
              </button>
            );
          })}
        </div>
      </section>

      {error ? (
        <p role="alert" className="rounded-xl border border-destructive/30 bg-destructive/5 px-3 py-2 text-xs text-destructive">
          {error}
        </p>
      ) : null}

      <div className="flex items-center justify-end gap-2">
        {saved ? (
          <span className="inline-flex items-center gap-1 text-xs font-medium text-emerald-600 dark:text-emerald-400">
            <Check className="h-3.5 w-3.5" aria-hidden />
            {t("projects_ws.saved") || "Salvato"}
          </span>
        ) : null}
        <button
          type="button"
          disabled={busy || !name.trim() || !dirty}
          onClick={() => void save()}
          className={primaryBtn}
        >
          {busy ? (
            <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />
          ) : (
            <Save className="h-3.5 w-3.5" aria-hidden />
          )}
          {busy ? t("projects_ws.saving") : t("btn.save")}
        </button>
      </div>

      {project.can_own ? (
        <section className="rounded-2xl border border-destructive/30 bg-destructive/[0.04] p-4">
          <h3 className="flex items-center gap-2 text-sm font-semibold text-destructive">
            <AlertTriangle className="h-4 w-4" aria-hidden />
            {t("projects_ws.danger_zone")}
          </h3>
          <p className="mt-1.5 text-xs leading-relaxed text-muted-foreground">
            {t("projects_ws.delete_hint")}
          </p>
          <button
            type="button"
            className={`${dangerBtn} mt-3`}
            onClick={() => setDeleting(true)}
          >
            <Trash2 className="h-3.5 w-3.5" aria-hidden />
            {t("projects_ws.delete")}
          </button>
        </section>
      ) : null}

      {deleting ? (
        <DeleteProjectDialog
          project={project}
          onClose={() => setDeleting(false)}
          onDeleted={onDeleted}
        />
      ) : null}
    </div>
  );
}
