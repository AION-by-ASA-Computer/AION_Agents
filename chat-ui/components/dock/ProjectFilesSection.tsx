"use client";

/**
 * "File di progetto" section of the chat's right panel ("File" tab,
 * `ArtifactsPanel`), shown only inside a project chat.
 *
 * Uses the same browser as the project page `DocumentsSection` (`dock`
 * variant): folder tree, multi-file / folder upload, conflict resolution,
 * preview, retry, rename, move, delete, download and 3-second polling while
 * a file is being processed. Permissions come from `can_manage_files` in the
 * list response (owner / admin / maintainer); every write is re-checked by
 * the backend.
 */

import { DocumentsSection } from "@/components/projects/DocumentsSection";

export function ProjectFilesSection({
  projectSlug,
  projectName,
}: {
  /** Project of the current chat (`conversations.project_id`). */
  projectSlug: string;
  projectName: string;
}) {
  return (
    <DocumentsSection
      variant="dock"
      project={{ slug: projectSlug, name: projectName }}
    />
  );
}
