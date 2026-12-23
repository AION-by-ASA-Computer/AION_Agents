"use client";

/**
 * Settings of a project workspace (owner / super-admin only), opened from the
 * gear button in the project page header.
 *
 * Two parts, as in the other AION settings dialogs:
 * - "Dettagli": name and description (`PATCH /v1/projects/<slug>`);
 * - "Zona pericolosa": delete the project. Deleting removes instructions,
 *   memory and every member's chats, so it opens a second confirmation where
 *   the owner types the project name (`DELETE /v1/projects/<slug>`).
 *
 * The danger zone is shown only to the owner / super-admin (`project.can_own`):
 * project admins edit the details but cannot delete the project. The backend
 * re-checks it (`403 project_owner_only` / `project_owner_required`).
 */

import { useState } from "react";
import { AlertTriangle, Settings2, Trash2 } from "lucide-react";

import { ModalShell } from "@/components/my-profiles/ModalShell";
import { deleteProject, updateProject, type Project } from "@/lib/api/projects";
import { useStoredToken, useStoredUserId } from "@/lib/auth/use-stored-auth";
import { useT } from "@/lib/i18n/use-t";
import { dangerBtn, fieldCls, primaryBtn, secondaryBtn } from "./project-ui";

/** Second step of the deletion: type the exact project name to enable "Elimina". */
function DeleteProjectDialog({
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
            className="focus-ring inline-flex cursor-pointer items-center gap-1.5 rounded-xl bg-destructive px-4 py-2 text-xs font-semibold text-white transition hover:brightness-110 disabled:cursor-not-allowed disabled:opacity-50 sm:text-sm"
            onClick={() => void confirm()}
          >
            <Trash2 className="h-3.5 w-3.5" aria-hidden />
            {busy ? t("projects_ws.deleting") : t("projects_ws.delete")}
          </button>
        </>
      }
    >
      <div className="space-y-4 text-sm">
        <p className="text-muted-foreground">{t("projects_ws.delete_body")}</p>
        <label className="block space-y-1.5">
          <span className="text-xs font-medium">{t("projects_ws.delete_confirm", { name: project.name })}</span>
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

export function ProjectSettingsDialog({
  project,
  onClose,
  onChanged,
  onDeleted,
}: {
  project: Project;
  onClose: () => void;
  /** Called with the updated project after a save. */
  onChanged: (p: Project) => void;
  /** Called once the project is deleted (the page navigates away). */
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
  const [error, setError] = useState<string | null>(null);
  const [deleting, setDeleting] = useState(false);

  const dirty =
    name.trim() !== project.name ||
    description.trim() !== (project.description ?? "").trim() ||
    defaultVisibility !== (project.default_chat_visibility === "project" ? "project" : "private");

  const save = async () => {
    setBusy(true);
    setError(null);
    try {
      onChanged(
        await updateProject(
          userId,
          project.slug,
          {
            name: name.trim(),
            description: description.trim() || null,
            default_chat_visibility: defaultVisibility,
          },
          token,
        ),
      );
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  if (deleting) {
    return <DeleteProjectDialog project={project} onClose={() => setDeleting(false)} onDeleted={onDeleted} />;
  }

  return (
    <ModalShell
      icon={<Settings2 className="h-5 w-5" aria-hidden />}
      title={t("projects_ws.settings")}
      subtitle={project.name}
      closeLabel={t("btn.cancel")}
      onClose={onClose}
      footer={
        <>
          <button type="button" className={secondaryBtn} onClick={onClose}>
            {t("btn.cancel")}
          </button>
          <button type="button" className={primaryBtn} disabled={busy || !name.trim() || !dirty} onClick={() => void save()}>
            {busy ? t("projects_ws.saving") : t("btn.save")}
          </button>
        </>
      }
    >
      <div className="space-y-6">
        <div className="space-y-4">
          <label className="block space-y-1.5">
            <span className="text-sm font-medium">{t("projects_ws.field_name")}</span>
            <input value={name} maxLength={256} onChange={(e) => setName(e.target.value)} className={fieldCls} />
          </label>
          <label className="block space-y-1.5">
            <span className="text-sm font-medium">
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
          <div className="rounded-2xl border border-border/70 p-3 space-y-2">
            <p className="text-sm font-medium">{t("collab.default_visibility") || "Visibilità nuove chat"}</p>
            <p className="text-xs text-muted-foreground">
              {t("collab.default_visibility_hint") ||
                "Si applica alle chat create da ora in poi. Il proprietario può cambiare la visibilità di ogni chat."}
            </p>
            <div className="grid gap-2 sm:grid-cols-2">
              <button
                type="button"
                onClick={() => setDefaultVisibility("private")}
                className={`rounded-xl border px-3 py-2 text-left text-xs ${
                  defaultVisibility === "private"
                    ? "border-primary bg-primary/10 text-foreground"
                    : "border-border text-muted-foreground hover:bg-muted/50"
                }`}
              >
                <span className="block font-semibold">🔒 {t("collab.visibility_private") || "Privata"}</span>
                <span className="mt-0.5 block text-[11px] text-muted-foreground">
                  {t("collab.visibility_private_hint") || "Solo il proprietario."}
                </span>
              </button>
              <button
                type="button"
                onClick={() => setDefaultVisibility("project")}
                className={`rounded-xl border px-3 py-2 text-left text-xs ${
                  defaultVisibility === "project"
                    ? "border-primary bg-primary/10 text-foreground"
                    : "border-border text-muted-foreground hover:bg-muted/50"
                }`}
              >
                <span className="block font-semibold">👥 {t("collab.visibility_project") || "Condivisa nel progetto"}</span>
                <span className="mt-0.5 block text-[11px] text-muted-foreground">
                  {t("collab.visibility_project_hint") || "Visibile a tutti i membri, in tempo reale."}
                </span>
              </button>
            </div>
          </div>
          {error ? <p className="text-xs text-destructive">{error}</p> : null}
        </div>

        {/* Danger zone: kept apart from the details, deletion needs a second
            confirmation; owner only (admins manage but cannot delete). */}
        {project.can_own ? (
        <section className="rounded-2xl border border-destructive/30 bg-destructive/5 p-4">
          <h3 className="flex items-center gap-2 text-sm font-semibold text-destructive">
            <AlertTriangle className="h-4 w-4" aria-hidden />
            {t("projects_ws.danger_zone")}
          </h3>
          <div className="mt-2 flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <p className="text-xs text-muted-foreground">{t("projects_ws.delete_hint")}</p>
            <button type="button" className={`${dangerBtn} shrink-0`} onClick={() => setDeleting(true)}>
              <Trash2 className="h-3.5 w-3.5" aria-hidden />
              {t("projects_ws.delete")}
            </button>
          </div>
        </section>
        ) : null}
      </div>
    </ModalShell>
  );
}
