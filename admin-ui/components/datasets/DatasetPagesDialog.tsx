"use client";

import { useCallback, useEffect, useState } from "react";
import { FileText, Loader2 } from "lucide-react";
import { apiBase } from "@/lib/api";
import { apiFetch } from "@/lib/api/headers";
import { useT } from "@/lib/i18n/use-t";
import { cn } from "@/lib/cn";
import { Dialog } from "@/components/profiles/Dialog";
import { apiErrorMessage, readApiError, type DatasetDocument, type DatasetDocumentPage } from "./types";

const k = "admin_datasets.pages";

/**
 * Extracted-pages preview of one document.
 *
 * Lists the page/part rows (`GET .../documents/{doc}/pages`) and loads the
 * text of the selected page (`GET .../pages/{n}`), showing page metadata
 * (kind, status, characters, section) and the raw extracted text.
 */
export function DatasetPagesDialog({
  datasetId,
  doc,
  onClose,
}: {
  datasetId: string;
  doc: DatasetDocument;
  onClose: () => void;
}) {
  const t = useT();
  const [pages, setPages] = useState<DatasetDocumentPage[] | null>(null);
  const [selected, setSelected] = useState<number | null>(null);
  const [text, setText] = useState<string | null>(null);
  const [loadingText, setLoadingText] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const base = `${apiBase()}/admin/datasets/${encodeURIComponent(datasetId)}/documents/${encodeURIComponent(doc.id)}`;

  const loadPages = useCallback(async () => {
    try {
      const res = await apiFetch(`${base}/pages`);
      if (!res.ok) throw await readApiError(res);
      const data = (await res.json()) as { pages?: DatasetDocumentPage[] };
      const list = Array.isArray(data.pages) ? data.pages : [];
      setPages(list);
      if (list.length > 0) setSelected((prev) => prev ?? list[0].page_no);
      setError(null);
    } catch (err) {
      setError(apiErrorMessage(t, err));
      setPages([]);
    }
  }, [base, t]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- fetch on mount
    void loadPages();
  }, [loadPages]);

  const loadText = useCallback(
    async (pageNo: number) => {
      setLoadingText(true);
      setText(null);
      try {
        const res = await apiFetch(`${base}/pages/${pageNo}`);
        if (!res.ok) throw await readApiError(res);
        const data = (await res.json()) as { page?: DatasetDocumentPage; text?: string };
        setText(data.text ?? "");
        setError(null);
      } catch (err) {
        setError(apiErrorMessage(t, err));
        setText("");
      } finally {
        setLoadingText(false);
      }
    },
    [base, t],
  );

  useEffect(() => {
    if (selected === null) return;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- fetch selected page
    void loadText(selected);
  }, [selected, loadText]);

  const current = pages?.find((p) => p.page_no === selected) ?? null;

  return (
    <Dialog
      title={t(`${k}.title`, { name: doc.original_name })}
      description={t(`${k}.subtitle`, { version: doc.version })}
      closeLabel={t(`${k}.close`)}
      onClose={onClose}
      className="max-w-5xl"
      fill
    >
      {error && (
        <p className="mb-3 shrink-0 rounded-xl border border-destructive/30 bg-destructive/10 px-3.5 py-2.5 text-sm text-destructive" role="alert">
          {error}
        </p>
      )}
      {pages === null ? (
        <div className="flex items-center justify-center gap-2 py-12 text-sm text-muted-foreground" role="status">
          <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
          {t(`${k}.loading`)}
        </div>
      ) : pages.length === 0 ? (
        <p className="py-12 text-center text-sm text-muted-foreground">{t(`${k}.empty`)}</p>
      ) : (
        <div className="grid min-h-0 flex-1 gap-4 md:grid-cols-[13rem_minmax(0,1fr)]">
          <ul className="min-h-0 overflow-y-auto rounded-xl border border-border/70 p-1" aria-label={t(`${k}.pages_aria`)}>
            {pages.map((p) => {
              const active = p.page_no === selected;
              return (
                <li key={p.page_no}>
                  <button
                    type="button"
                    onClick={() => setSelected(p.page_no)}
                    aria-current={active ? "true" : undefined}
                    className={cn(
                      "focus-ring flex w-full flex-col gap-0.5 rounded-lg px-2.5 py-2 text-left text-sm transition-colors",
                      active ? "bg-secondary font-medium text-foreground" : "text-muted-foreground hover:bg-secondary/50 hover:text-foreground",
                    )}
                  >
                    <span className="flex items-center justify-between gap-2">
                      <span>{t(`${k}.page_n`, { n: p.page_no })}</span>
                      <span className="text-[10px] uppercase text-muted-foreground/80">{p.status || p.kind || ""}</span>
                    </span>
                    {p.section && <span className="truncate text-[11px] text-muted-foreground">{p.section}</span>}
                    <span className="text-[11px] text-muted-foreground/80">{t(`${k}.chars`, { count: p.char_count ?? 0 })}</span>
                  </button>
                </li>
              );
            })}
          </ul>
          <div className="flex min-h-0 flex-col overflow-hidden rounded-xl border border-border/70">
            <div className="flex shrink-0 flex-wrap items-center gap-x-3 gap-y-1 border-b border-border/60 bg-secondary/40 px-3.5 py-2.5 text-xs text-muted-foreground">
              <FileText className="h-3.5 w-3.5" aria-hidden />
              {current ? (
                <>
                  <span className="font-medium text-foreground">{t(`${k}.page_n`, { n: current.page_no })}</span>
                  <span>{t(`${k}.status`, { status: current.status || "—" })}</span>
                  <span>{t(`${k}.kind`, { kind: current.kind || "—" })}</span>
                  <span>{t(`${k}.chars`, { count: current.char_count ?? 0 })}</span>
                  {current.section && <span className="truncate">{current.section}</span>}
                </>
              ) : null}
            </div>
            <div className="min-h-0 flex-1 overflow-auto p-4">
              {loadingText ? (
                <div className="flex items-center justify-center gap-2 py-10 text-sm text-muted-foreground" role="status">
                  <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
                  {t(`${k}.loading`)}
                </div>
              ) : (
                <pre className="whitespace-pre-wrap break-words font-sans text-sm leading-relaxed text-foreground">
                  {text || (selected !== null ? t(`${k}.no_text`) : "")}
                </pre>
              )}
            </div>
          </div>
        </div>
      )}
    </Dialog>
  );
}
