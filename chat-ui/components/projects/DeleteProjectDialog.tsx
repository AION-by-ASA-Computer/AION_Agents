"use client";

/**
 * Confirmation before deleting a project (owner only, re-checked by the backend): the user types its name, because the
 * chats of every member go with it. Used by `ProjectsPanel` (poster menu) and `ProjectSettingsPanel`.
 */
import { useState } from "react";

import { DeleteDialog } from "@/components/poster/DeleteDialog";
import { deleteProject, type Project } from "@/lib/api/projects";
import { useStoredToken, useStoredUserId } from "@/lib/auth/use-stored-auth";
import { useT } from "@/lib/i18n/use-t";

/** @param onDeleted runs after the deletion; @param onClose the user gave up */
export function DeleteProjectDialog({ project, onClose, onDeleted }: { project: Project; onClose: () => void; onDeleted: () => void }) {
  const t = useT();
  const userId = useStoredUserId();
  const token = useStoredToken();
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
    <DeleteDialog
      name={project.name}
      text={t("projects_ws.delete_body")}
      confirmLabel={t("projects_ws.delete")}
      typeName
      busy={busy}
      error={error}
      onConfirm={() => void confirm()}
      onClose={onClose}
    />
  );
}
