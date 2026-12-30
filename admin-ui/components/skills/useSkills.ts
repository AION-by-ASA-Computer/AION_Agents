"use client";

/**
 * State and requests of the skill editor (`components/plugins/SkillEditor.tsx`): one
 * skill of the organisation, stored in AION's skill registry (`/admin/skills*`).
 */

import { useCallback, useEffect, useState } from "react";
import { apiFetch } from "@/lib/api/headers";
import { apiBase } from "@/lib/api";
import type { ToastState } from "@/components/PageToast";
import { useT } from "@/lib/i18n/use-t";

/** The skill open in the editor. `tags` is raw text so commas can be typed freely. */
export type SkillDraft = {
  name: string;
  description: string;
  tags: string;
  content: string;
  /** Frontmatter the editor doesn't expose — sent back untouched. */
  extra: Record<string, unknown>;
};

export const skillSlug = (name: string) => name.trim().toLowerCase().replace(/\s+/g, "_");

const parseTags = (text: string) => text.split(",").map((x) => x.trim()).filter(Boolean);

function fromApi(data: { name?: string; content?: string; description?: string; tags?: unknown; status?: string; metadata?: Record<string, unknown> }): SkillDraft {
  const meta = data.metadata ?? {};
  const tags = Array.isArray(data.tags) ? data.tags : Array.isArray(meta.tags) ? (meta.tags as string[]) : [];
  return {
    name: data.name || "",
    description: String(data.description ?? meta.description ?? ""),
    tags: tags.join(", "),
    content: data.content || "",
    extra: {},
  };
}

const snapshot = (d: SkillDraft | null) => (d ? JSON.stringify(d) : null);

async function errorDetail(res: Response): Promise<string> {
  const err = await res.json().catch(() => ({}));
  // Refusals with a code (`{code, message}`) carry their text too.
  return typeof err?.detail === "string" ? err.detail : (err?.detail?.message ?? `HTTP ${res.status}`);
}

function download(blob: Blob, filename: string) {
  const url = window.URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.URL.revokeObjectURL(url);
}

/** Saves a skill as a `.md` file on the user's computer. */
export async function downloadSkill(name: string) {
  const res = await apiFetch(`${apiBase()}/admin/skills/${encodeURIComponent(name)}/export`);
  if (!res.ok) throw new Error(await errorDetail(res));
  download(await res.blob(), `${name}.md`);
}

/**
 * @param initial name of the skill to edit; null starts a new one
 * @param plugin  plugin a new skill is added to; it gets its own without
 */
export function useSkills(initial: string | null, plugin?: string) {
  const t = useT();
  const k = "admin_skills.toast";
  const [selected, setSelected] = useState<SkillDraft | null>(null);
  /** Name of the stored skill being edited; null while the open skill is a new draft. */
  const [persistedName, setPersistedName] = useState<string | null>(null);
  const [saved, setSaved] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [toast, setToast] = useState<ToastState>(null);
  const [wizardLoading, setWizardLoading] = useState(false);
  const [refineLoading, setRefineLoading] = useState(false);
  const fail = useCallback((key: string, e: unknown) => {
    setToast({ message: t(`${k}.${key}`, { error: e instanceof Error ? e.message : String(e) }), variant: "error" });
  }, [t]);

  const load = (draft: SkillDraft, persisted: string | null, asSaved: boolean) => {
    setSelected(draft);
    setPersistedName(persisted);
    setSaved(asSaved ? snapshot(draft) : null);
  };

  const isPersisted = persistedName !== null;
  const dirty = !!selected && snapshot(selected) !== saved;

  // Once per editor: the page mounts a new one for another skill.
  useEffect(() => {
    let live = true;
    void (async () => {
      if (initial === null) {
        load({ name: "", description: "", tags: "", content: t("admin_skills.editor.template"), extra: {} }, null, false);
        return;
      }
      try {
        const res = await apiFetch(`${apiBase()}/admin/skills/${encodeURIComponent(initial)}`);
        if (!res.ok) throw new Error(await errorDetail(res));
        const draft = fromApi(await res.json());
        if (live) load(draft, draft.name, true);
      } catch (e) {
        if (live) fail("load_error", e);
      }
    })();
    return () => {
      live = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const update = (patch: Partial<SkillDraft>) => setSelected((s) => (s ? { ...s, ...patch } : s));

  /** Saves (and renames) the skill; returns the name it now has, or null. */
  const save = useCallback(async (): Promise<string | null> => {
    if (!selected) return null;
    const name = skillSlug(selected.name);
    if (!name) {
      setToast({ message: t(`${k}.name_required`), variant: "error" });
      return null;
    }
    setBusy(true);
    let renamedIn: string[] | null = null;
    try {
      if (persistedName && persistedName !== name) {
        const rn = await apiFetch(`${apiBase()}/admin/skills/${encodeURIComponent(persistedName)}/rename`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ new_name: name }),
        });
        if (!rn.ok) throw new Error(await errorDetail(rn));
        renamedIn = ((await rn.json()).profiles as string[]) ?? [];
        setPersistedName(name);
      }
      const res = await apiFetch(`${apiBase()}/admin/skills`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name,
          content: selected.content,
          metadata: { ...selected.extra, description: selected.description, tags: parseTags(selected.tags) },
          plugin: persistedName === null ? plugin : undefined,
        }),
      });
      if (!res.ok) throw new Error(await errorDetail(res));
      const next = { ...selected, name };
      load(next, name, true);
      setToast({
        message: renamedIn?.length
          ? t(`${k}.renamed`, { name, profiles: renamedIn.join(", ") })
          : t(`${k}.saved`),
        variant: "success",
      });
      return name;
    } catch (e) {
      fail("save_error", e);
      return null;
    } finally {
      setBusy(false);
    }
  }, [selected, persistedName, plugin, fail, t]);

  const generate = async (prompt: string) => {
    if (!prompt.trim()) return false;
    setWizardLoading(true);
    try {
      const res = await apiFetch(`${apiBase()}/admin/skills/wizard-generate`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ prompt }),
      });
      if (!res.ok) throw new Error(await errorDetail(res));
      const data = await res.json();
      const draft = fromApi({ ...data, name: data.name || "custom_skill" });
      load(draft, null, false);
      setToast({ message: t(`${k}.generated`, { name: draft.name }), variant: "success" });
      return true;
    } catch (e) {
      fail("generate_error", e);
      return false;
    } finally {
      setWizardLoading(false);
    }
  };

  const refine = async (prompt: string) => {
    if (!selected || !prompt.trim()) return false;
    setRefineLoading(true);
    try {
      const res = await apiFetch(`${apiBase()}/admin/skills/wizard-refine`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          prompt,
          current_skill: {
            name: selected.name,
            content: selected.content,
            metadata: { ...selected.extra, description: selected.description, tags: parseTags(selected.tags) },
          },
        }),
      });
      if (!res.ok) throw new Error(await errorDetail(res));
      const data = await res.json();
      const next = fromApi({
        name: persistedName ?? (data.name || selected.name),
        content: data.content || selected.content,
        description: data.description || selected.description,
        tags: Array.isArray(data.tags) ? data.tags : parseTags(selected.tags),
      });
      setSelected(next);
      setToast({ message: t(`${k}.refined`), variant: "success" });
      return true;
    } catch (e) {
      fail("refine_error", e);
      return false;
    } finally {
      setRefineLoading(false);
    }
  };

  return { selected, isPersisted, persistedName, dirty, busy, toast, setToast, wizardLoading, refineLoading, update, save, generate, refine };
}
