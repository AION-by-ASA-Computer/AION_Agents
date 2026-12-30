"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { AlertTriangle, Check, Database, Loader2, Plus } from "lucide-react";
import { apiBase } from "@/lib/api";
import { apiFetch } from "@/lib/api/headers";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";
import { Dialog } from "@/components/profiles/Dialog";
import { SearchField } from "@/components/ui/SearchField";
import { ghostBtn, inputCls, outlineBtn, solidBtn } from "@/components/ui/classes";

/** Dataset row as returned by GET /admin/datasets (only the fields shown here). */
interface DatasetOption {
  id: string;
  name: string;
  description?: string | null;
  documents_count?: number | null;
  size_bytes?: number | null;
  generation?: {
    provider?: string;
    model?: string;
    status?: string;
    documents_done?: number;
    documents_failed?: number;
  } | null;
  active_generation?: number | null;
  show_original_documents?: boolean;
}

type Props = {
  /** Slug of the agent being edited (unused for unsaved drafts but kept for context). */
  slug: string;
  /** False for an unsaved draft: links are applied when the agent is saved. */
  persisted: boolean;
  readOnly?: boolean;
  selectedIds: string[];
  onChange: (ids: string[]) => void;
  citeOriginalSources: boolean;
  onCiteOriginalSourcesChange: (value: boolean) => void;
};

const k = "admin_profiles.datasets";

/** Readable text of a failed API response. */
async function errorOf(res: Response): Promise<string> {
  const body = await res.json().catch(() => ({}));
  const detail = body?.detail;
  if (typeof detail === "string") return detail;
  if (detail?.code) return String(detail.code);
  return `HTTP ${res.status}`;
}

/**
 * "Dataset" tab of the admin agent editor.
 *
 * Replaces the old per-agent document uploader: knowledge now lives in shared
 * library datasets (Dataset page) and an agent selects which ones it can search.
 * The selection is kept in the profile draft (dirty state) and persisted by the
 * page save with `PUT /admin/profiles/{slug}/datasets` after the profile POST.
 * Anyone who can use the agent can search its attached datasets, as the hint says.
 */
export function ProfileDatasetsSection({
  slug,
  persisted,
  readOnly,
  selectedIds,
  onChange,
  citeOriginalSources,
  onCiteOriginalSourcesChange,
}: Props) {
  const t = useT();
  // `slug` is part of the public props: the parent loads/saves links via GET/PUT /admin/profiles/{slug}/datasets.
  void slug;
  const [datasets, setDatasets] = useState<DatasetOption[] | null>(null);
  const [query, setQuery] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const [createName, setCreateName] = useState("");
  const [createDesc, setCreateDesc] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      const res = await apiFetch(`${apiBase()}/admin/datasets`);
      if (!res.ok) throw new Error(await errorOf(res));
      const data = (await res.json()) as DatasetOption[];
      setDatasets(Array.isArray(data) ? data : []);
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setDatasets([]);
    }
  }, []);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- fetch on mount
    void load();
  }, [load]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    const list = datasets ?? [];
    if (!q) return list;
    return list.filter(
      (d) =>
        d.name.toLowerCase().includes(q) ||
        (d.description || "").toLowerCase().includes(q) ||
        d.id.toLowerCase().includes(q),
    );
  }, [datasets, query]);

  /** Toggle a dataset preserving selection order (new ones appended). */
  const toggle = (id: string) => {
    if (readOnly) return;
    onChange(selectedIds.includes(id) ? selectedIds.filter((x) => x !== id) : [...selectedIds, id]);
  };

  const create = async (e: React.FormEvent) => {
    e.preventDefault();
    const name = createName.trim();
    if (!name) return;
    setBusy(true);
    setError(null);
    try {
      const res = await apiFetch(`${apiBase()}/admin/datasets`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name,
          description: createDesc.trim() || null,
          language: "it",
          users_can_download: true,
        }),
      });
      if (!res.ok) throw new Error(await errorOf(res));
      const ds = (await res.json()) as DatasetOption;
      setDatasets((prev) => [...(prev ?? []), ds]);
      onChange([...selectedIds, ds.id]);
      setCreating(false);
      setCreateName("");
      setCreateDesc("");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const hiddenOriginals = (datasets ?? []).filter(
    (d) => selectedIds.includes(d.id) && d.show_original_documents === false,
  );

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-start gap-3">
        <div className="min-w-0 flex-1">
          <p className="text-sm text-muted-foreground">{t(`${k}.hint`)}</p>
          <p className="mt-1 text-xs text-muted-foreground/80">
            {t(`${k}.selected`, { count: selectedIds.length })}
            {!persisted ? ` · ${t(`${k}.draft_note`)}` : ""}
          </p>
        </div>
        {!readOnly && (
          <button type="button" className={outlineBtn} onClick={() => setCreating(true)}>
            <Plus className="h-4 w-4" aria-hidden />
            {t(`${k}.create`)}
          </button>
        )}
      </div>

      <label className="flex items-start gap-3 rounded-2xl border border-border/70 bg-secondary/20 px-4 py-3 text-sm">
        <input
          type="checkbox"
          checked={citeOriginalSources}
          disabled={readOnly}
          onChange={(e) => onCiteOriginalSourcesChange(e.target.checked)}
          className="mt-0.5 h-4 w-4 accent-foreground"
        />
        <span className="min-w-0">
          <span className="block font-medium">{t(`${k}.cite_original_sources`)}</span>
          <span className="mt-0.5 block text-xs text-muted-foreground">
            {t(`${k}.cite_original_sources_hint`)}
          </span>
        </span>
      </label>

      {citeOriginalSources && hiddenOriginals.length > 0 ? (
        <p
          role="status"
          className="flex items-start gap-2 rounded-xl border border-amber-500/30 bg-amber-500/10 px-3.5 py-2.5 text-xs text-amber-900 dark:text-amber-200"
        >
          <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden />
          <span className="min-w-0 flex-1">
            {t(`${k}.cite_original_dataset_hidden`, {
              names: hiddenOriginals.map((d) => d.name).join(", "),
            })}
          </span>
        </p>
      ) : null}

      {datasets !== null && datasets.length > 0 && (
        <div className="max-w-sm">
          <SearchField
            value={query}
            onChange={setQuery}
            placeholder={t(`${k}.search`)}
            className="bg-background"
          />
        </div>
      )}

      {error && (
        <p className="rounded-xl border border-destructive/30 bg-destructive/10 px-3.5 py-2.5 text-sm text-destructive" role="alert">
          {t(`${k}.error`, { error })}
        </p>
      )}

      {datasets === null ? (
        <div className="flex items-center justify-center gap-2 py-10 text-sm text-muted-foreground" role="status">
          <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
          {t(`${k}.loading`)}
        </div>
      ) : datasets.length === 0 ? (
        <p className="rounded-2xl border border-dashed border-border px-6 py-10 text-center text-sm text-muted-foreground">
          {t(`${k}.empty`)}
        </p>
      ) : filtered.length === 0 ? (
        <p className="py-8 text-center text-sm text-muted-foreground">{t(`${k}.no_match`)}</p>
      ) : (
        <ul className="divide-y divide-border/60 overflow-hidden rounded-2xl border border-border/70">
          {filtered.map((d) => {
            const on = selectedIds.includes(d.id);
            const docs = d.documents_count ?? 0;
            const gen = d.generation;
            const indexText = gen
              ? `${gen.provider || "—"} · ${gen.model || "—"}`
              : t(`${k}.not_indexed`);
            return (
              <li key={d.id}>
                <label
                  className={cn(
                    "flex items-start gap-3 px-4 py-3 transition-colors",
                    readOnly ? "cursor-default" : "cursor-pointer hover:bg-secondary/40",
                  )}
                >
                  <input
                    type="checkbox"
                    checked={on}
                    disabled={readOnly}
                    onChange={() => toggle(d.id)}
                    className="sr-only"
                    aria-label={d.name}
                  />
                  <span
                    aria-hidden
                    className={cn(
                      "mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-md border transition-colors",
                      on ? "border-foreground bg-foreground text-background" : "border-border bg-background",
                    )}
                  >
                    {on && <Check className="h-3.5 w-3.5" />}
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="flex items-center gap-2">
                      <Database className="h-3.5 w-3.5 shrink-0 text-muted-foreground" aria-hidden />
                      <span className="truncate text-sm font-medium">{d.name}</span>
                    </span>
                    {d.description && (
                      <span className="mt-0.5 block line-clamp-2 text-xs text-muted-foreground">{d.description}</span>
                    )}
                    <span className="mt-0.5 block text-[11px] text-muted-foreground/80">
                      {t(`${k}.meta`, { count: docs, index: indexText })}
                    </span>
                  </span>
                </label>
              </li>
            );
          })}
        </ul>
      )}

      {!readOnly && (
        <p className="text-xs text-muted-foreground">{t(`${k}.upload_hint`)}</p>
      )}

      {creating && (
        <Dialog
          title={t(`${k}.create_title`)}
          closeLabel={t(`${k}.cancel`)}
          onClose={() => setCreating(false)}
          description={t(`${k}.create_hint`)}
        >
          <form onSubmit={(e) => void create(e)} className="flex flex-col gap-4">
            <label className="flex flex-col gap-1.5">
              <span className="text-sm font-medium">{t(`${k}.name`)}</span>
              <input
                required
                autoFocus
                value={createName}
                onChange={(e) => setCreateName(e.target.value)}
                placeholder={t(`${k}.name_ph`)}
                className={inputCls}
              />
            </label>
            <label className="flex flex-col gap-1.5">
              <span className="text-sm font-medium">{t(`${k}.description`)}</span>
              <textarea
                rows={3}
                value={createDesc}
                onChange={(e) => setCreateDesc(e.target.value)}
                placeholder={t(`${k}.description_ph`)}
                className={cn(inputCls, "resize-none")}
              />
            </label>
            {error && <p className="text-sm text-destructive">{t(`${k}.error`, { error })}</p>}
            <div className="flex justify-end gap-2">
              <button type="button" className={ghostBtn} onClick={() => setCreating(false)}>
                {t(`${k}.cancel`)}
              </button>
              <button type="submit" disabled={busy || !createName.trim()} className={solidBtn}>
                {busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden /> : <Plus className="h-3.5 w-3.5" aria-hidden />}
                {busy ? t(`${k}.creating`) : t(`${k}.create_submit`)}
              </button>
            </div>
          </form>
        </Dialog>
      )}
    </div>
  );
}
