"use client";

/**
 * Creation dialog of a project: name, colour and optional description beside the poster it will have. The slug is
 * derived by the backend and the caller becomes the owner. Look ported from AION Desktop, without its "Cartella" field:
 * here the project lives on the server. Used by `ProjectsPanel`.
 */
import { AlertTriangle } from "lucide-react";
import { useState } from "react";

import { ColorField } from "@/components/poster/ColorPicker";
import { colorFor } from "@/components/poster/look";
import { PosterDialog } from "@/components/poster/PosterDialog";
import { createProject, type Project } from "@/lib/api/projects";
import { useStoredToken, useStoredUserId } from "@/lib/auth/use-stored-auth";
import { useT } from "@/lib/i18n/use-t";
import type { CardColor } from "@/lib/look";
import { slugPreview } from "./project-ui";
import { ProjectSheets } from "./ProjectSheets";

/** What the form starts with when it comes from an example; an empty one starts blank. */
export type ProjectSeed = { name?: string; description?: string };

export function NewProjectDialog({ seed, onClose, onCreated }: { seed: ProjectSeed; onClose: () => void; onCreated: (project: Project) => void }) {
  const t = useT();
  const userId = useStoredUserId();
  const token = useStoredToken();
  const [name, setName] = useState(seed.name ?? "");
  const [description, setDescription] = useState(seed.description ?? "");
  /** Null until the user picks one: meanwhile the colour follows the name. */
  const [color, setColor] = useState<CardColor | null>(null);
  const shownColor = color ?? colorFor(slugPreview(name));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async () => {
    if (!name.trim() || busy) return;
    setBusy(true);
    setError(null);
    try {
      onCreated(await createProject(userId, { name: name.trim(), description: description.trim() || null, color: shownColor }, token));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setBusy(false);
    }
  };

  return (
    <PosterDialog
      label={t("projects_ws.new_title")}
      color={shownColor}
      dirty={name !== (seed.name ?? "") || description !== (seed.description ?? "") || color !== null}
      busy={busy}
      onClose={onClose}
      onSubmit={() => void submit()}
      poster={
        <>
          <ProjectSheets name={name} />
          <h2>{name.trim() || t("projects_ws.new_title")}</h2>
          <p>{description.trim() || t("projects_ws.new_subtitle")}</p>
        </>
      }
      footer={
        <button type="submit" className="ag-btn pri" disabled={busy || !name.trim()}>
          {busy ? t("projects_ws.creating") : t("projects_ws.create")}
        </button>
      }
    >
      <label className="ag-f">
        <b>{t("projects_ws.field_name")}</b>
        <input autoFocus className="ag-in" maxLength={256} value={name} onChange={(e) => setName(e.target.value)} />
      </label>
      <ColorField value={shownColor} onChange={setColor} />
      <label className="ag-f">
        <b>
          {t("projects_ws.field_description")} <span className="font-normal text-muted-foreground">({t("projects_ws.optional")})</span>
        </b>
        <textarea className="ag-in" rows={4} maxLength={4000} value={description} onChange={(e) => setDescription(e.target.value)} />
      </label>
      <p className="ag-hint" style={{ marginTop: 18 }}>
        {t("projects_ws.new_hint")}
      </p>
      {error ? (
        <p role="alert" className="ag-err">
          <AlertTriangle aria-hidden />
          {error}
        </p>
      ) : null}
    </PosterDialog>
  );
}
