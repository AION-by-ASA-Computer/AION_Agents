"use client";

import { memo, useState, useRef, useEffect, useCallback, useMemo } from "react";
import { Document, Page, pdfjs } from "react-pdf";
import { ChevronLeft, ChevronRight, ZoomIn, ZoomOut, RotateCcw } from "lucide-react";

import "react-pdf/dist/Page/AnnotationLayer.css";
import "react-pdf/dist/Page/TextLayer.css";

import { buildHighlightRegex, extractHighlightTerms, highlightHtml } from "@/lib/datasetHighlights";

// Local PDF.js worker served from chat-ui/public (no CDN dependency; works offline).
pdfjs.GlobalWorkerOptions.workerSrc = "/pdf.worker.min.mjs";

// Continuous-scroll PDF viewer (Knowledge Hub + dataset citations).
// Pages are rasterized once at a fixed width and scaled with CSS `zoom`:
// resizing the dock or changing zoom only updates a CSS property, never the
// react-pdf canvas, so there is no redraw/flicker while dragging the divider.
const ZOOM_MIN = 0.6;
const ZOOM_MAX = 3.0;
const ZOOM_STEP = 0.15;
const ZOOM_DEFAULT = 1.0;
const HIGHLIGHT_MS = 3000;
const RENDER_WIDTH = 900;
// Placeholder height (A4 ratio) while a page is outside the viewport window.
const ESTIMATED_PAGE_HEIGHT = Math.round(RENDER_WIDTH * 1.414);

type TextRenderer = (props: { str: string; [key: string]: unknown }) => string;

interface KhubPdfViewerProps {
  src: string;
  /** Initial page (1-based); citations open directly on the cited page. */
  initialPage?: number;
  /** Most relevant passage text; meaningful words are highlighted briefly. */
  highlightText?: string;
  /** Called whenever the visible page changes (header / parent label). */
  onPageChange?: (page: number, total: number) => void;
  /** Page requested by a new citation click (even if the PDF is already open). */
  jumpPage?: number;
  /** Changes on every citation click to trigger the scroll. */
  jumpToken?: number;
}

const PdfPage = memo(function PdfPage({
  page,
  customTextRenderer,
}: {
  page: number;
  customTextRenderer?: TextRenderer;
}) {
  return (
    <Page
      pageNumber={page}
      width={RENDER_WIDTH}
      renderTextLayer
      renderAnnotationLayer
      customTextRenderer={customTextRenderer}
      className="shadow-md rounded-sm overflow-hidden"
    />
  );
});

export function KhubPdfViewer({
  src,
  initialPage = 1,
  highlightText = "",
  onPageChange,
  jumpPage,
  jumpToken = 0,
}: KhubPdfViewerProps) {
  const [numPages, setNumPages] = useState<number>(0);
  const [pageNumber, setPageNumber] = useState<number>(() => Math.max(1, initialPage));
  // Only pages near the viewport are rasterized; far pages stay as sized
  // placeholders so large PDFs do not mount hundreds of canvases at once.
  const [renderedPages, setRenderedPages] = useState<Set<number>>(() => new Set([1]));
  const [zoomScale, setZoomScale] = useState<number>(ZOOM_DEFAULT);
  const [highlightVisible, setHighlightVisible] = useState<boolean>(true);
  const shellRef = useRef<HTMLDivElement>(null);
  const containerRef = useRef<HTMLDivElement>(null);
  const pagesOuterRef = useRef<HTMLDivElement>(null);
  const pagesInnerRef = useRef<HTMLDivElement>(null);
  const pageRefs = useRef<Map<number, HTMLDivElement>>(new Map());
  const baseWidthRef = useRef<number>(0);
  const zoomScaleRef = useRef<number>(ZOOM_DEFAULT);

  // Apply zoom/width directly to the DOM: no React state update on resize, so
  // dragging the right dock divider does not re-render the PDF tree.
  const applyZoom = useCallback(() => {
    const base = baseWidthRef.current;
    const outer = pagesOuterRef.current;
    const inner = pagesInnerRef.current;
    if (!outer || !inner || base <= 0) return;
    const displayWidth = Math.max(120, Math.round(base * zoomScaleRef.current));
    outer.style.width = `${Math.max(base, displayWidth)}px`;
    inner.style.width = `${RENDER_WIDTH}px`;
    inner.style.zoom = String(displayWidth / RENDER_WIDTH);
  }, []);

  useEffect(() => {
    zoomScaleRef.current = zoomScale;
    applyZoom();
  }, [zoomScale, applyZoom]);

  // Measure the outer shell (not the scroll container): scrollbar visibility
  // and zoom-induced overflow cannot feed back into the width and cause flicker.
  useEffect(() => {
    const el = shellRef.current;
    if (!el) return;
    let raf = 0;
    const measure = () => {
      cancelAnimationFrame(raf);
      raf = requestAnimationFrame(() => {
        const next = Math.max(0, Math.floor(el.getBoundingClientRect().width) - 48);
        if (Math.abs(next - baseWidthRef.current) <= 1) return;
        baseWidthRef.current = next;
        applyZoom();
      });
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => {
      cancelAnimationFrame(raf);
      observer.disconnect();
    };
  }, [applyZoom]);

  // Reset pagina when the PDF source changes.
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- reset view when the PDF source changes
    setPageNumber(Math.max(1, initialPage));
    setNumPages(0);
    setZoomScale(ZOOM_DEFAULT);
    setRenderedPages(new Set([Math.max(1, initialPage)]));
    pageRefs.current.clear();
  }, [src, initialPage]);

  useEffect(() => {
    if (numPages > 0) applyZoom();
  }, [numPages, applyZoom]);

  // Highlight the cited passage briefly, then remove it automatically.
  const highlightRegex = useMemo(
    () => buildHighlightRegex(extractHighlightTerms(highlightText)),
    [highlightText],
  );
  useEffect(() => {
    if (!highlightRegex) {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- no citation passage to highlight
      setHighlightVisible(false);
      return;
    }
    setHighlightVisible(true);
    const id = window.setTimeout(() => setHighlightVisible(false), HIGHLIGHT_MS);
    return () => window.clearTimeout(id);
  }, [highlightRegex, src]);
  const activeHighlightRegex = highlightVisible ? highlightRegex : null;
  const renderTextItem = useCallback(
    ({ str }: { str: string }) => highlightHtml(str, activeHighlightRegex),
    [activeHighlightRegex],
  ) as TextRenderer;

  const scrollToPage = useCallback((page: number, smooth = true) => {
    const container = containerRef.current;
    const el = pageRefs.current.get(page);
    if (!container || !el) return;
    const top =
      el.getBoundingClientRect().top -
      container.getBoundingClientRect().top +
      container.scrollTop -
      12;
    container.scrollTo({ top: Math.max(0, top), behavior: smooth ? "smooth" : "auto" });
  }, []);

  const clampPage = useCallback(
    (page: number) => Math.min(Math.max(1, page), Math.max(1, numPages)),
    [numPages],
  );

  const onDocumentLoadSuccess = useCallback(
    ({ numPages: total }: { numPages: number }) => {
      setNumPages(total);
      const target = Math.min(Math.max(1, initialPage), Math.max(1, total));
      setPageNumber(target);
      setRenderedPages(
        new Set(
          [target - 1, target, target + 1].filter((p) => p >= 1 && p <= total),
        ),
      );
      window.setTimeout(() => scrollToPage(target, false), 50);
    },
    [initialPage, scrollToPage],
  );

  useEffect(() => {
    if (numPages <= 0) return;
    const target = Math.min(Math.max(1, initialPage), numPages);
    const id = window.setTimeout(() => scrollToPage(target, false), 80);
    return () => window.clearTimeout(id);
  }, [numPages, initialPage, scrollToPage]);

  // A citation clicked while the viewer is already open must scroll to the
  // requested page without reloading the PDF.
  useEffect(() => {
    if (!jumpToken || numPages <= 0) return;
    const target = Math.min(Math.max(1, jumpPage ?? initialPage), numPages);
    // eslint-disable-next-line react-hooks/set-state-in-effect -- explicit jump requested by a citation click
    setPageNumber(target);
    setRenderedPages((prev) => {
      const next = new Set(prev);
      for (const p of [target - 1, target, target + 1]) {
        if (p >= 1 && p <= numPages) next.add(p);
      }
      return next;
    });
    const id = window.setTimeout(() => scrollToPage(target, false), 30);
    return () => window.clearTimeout(id);
  }, [jumpToken, jumpPage, initialPage, numPages, scrollToPage]);

  // Keep the visible page in sync while scrolling continuously.
  const handleScroll = useCallback(() => {
    const container = containerRef.current;
    if (!container) return;
    const currentTop = container.scrollTop;
    const containerTop = container.getBoundingClientRect().top;
    let visible = 1;
    pageRefs.current.forEach((el, page) => {
      const offset =
        el.getBoundingClientRect().top - containerTop + container.scrollTop;
      if (offset - 100 <= currentTop) visible = page;
    });
    setPageNumber((prev) => (prev === visible ? prev : visible));
  }, []);

  // Lazily render pages as they approach the scroll viewport.
  useEffect(() => {
    if (numPages <= 0) return;
    const root = containerRef.current;
    if (!root || typeof IntersectionObserver === "undefined") return;
    const observer = new IntersectionObserver(
      (entries) => {
        let changed = false;
        setRenderedPages((prev) => {
          const next = new Set(prev);
          for (const entry of entries) {
            const page = Number((entry.target as HTMLElement).dataset.pageNumber);
            if (!Number.isFinite(page)) continue;
            if (entry.isIntersecting) {
              if (!next.has(page)) {
                next.add(page);
                changed = true;
              }
            } else if (next.has(page) && Math.abs(page - pageNumber) > 2) {
              next.delete(page);
              changed = true;
            }
          }
          return changed ? next : prev;
        });
      },
      { root, rootMargin: "1200px 0px" },
    );
    pageRefs.current.forEach((el) => observer.observe(el));
    return () => observer.disconnect();
  }, [numPages, pageNumber]);

  useEffect(() => {
    if (numPages > 0) onPageChange?.(pageNumber, numPages);
  }, [pageNumber, numPages, onPageChange]);

  const goToPage = useCallback(
    (page: number) => {
      const target = clampPage(page);
      setPageNumber(target);
      scrollToPage(target, true);
    },
    [clampPage, scrollToPage],
  );

  const goToPrevPage = useCallback(() => goToPage(pageNumber - 1), [goToPage, pageNumber]);
  const goToNextPage = useCallback(() => goToPage(pageNumber + 1), [goToPage, pageNumber]);

  const handlePageInput = useCallback(
    (e: React.ChangeEvent<HTMLInputElement>) => {
      const val = parseInt(e.target.value, 10);
      if (!isNaN(val) && val >= 1 && val <= numPages) {
        setPageNumber(val);
        scrollToPage(val, true);
      }
    },
    [numPages, scrollToPage]
  );

  const zoomIn = useCallback(() => {
    setZoomScale((prev) => Math.min(ZOOM_MAX, parseFloat((prev + ZOOM_STEP).toFixed(2))));
  }, []);
  const zoomOut = useCallback(() => {
    setZoomScale((prev) => Math.max(ZOOM_MIN, parseFloat((prev - ZOOM_STEP).toFixed(2))));
  }, []);
  const zoomReset = useCallback(() => setZoomScale(ZOOM_DEFAULT), []);

  // Keyboard shortcuts: Ctrl/Cmd + = (zoom in), − (zoom out), 0 (reset)
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (!e.ctrlKey && !e.metaKey) return;
      if (e.key === "=" || e.key === "+") {
        e.preventDefault();
        zoomIn();
      } else if (e.key === "-") {
        e.preventDefault();
        zoomOut();
      } else if (e.key === "0") {
        e.preventDefault();
        zoomReset();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [zoomIn, zoomOut, zoomReset]);

  return (
    <div ref={shellRef} className="flex flex-col h-full w-full min-h-0 min-w-0">
      {/* Toolbar: navigazione pagine + separatore + controlli zoom */}
      {numPages > 0 && (
        <div className="shrink-0 flex flex-wrap items-center justify-center gap-x-2 gap-y-1 border-b border-t border-border bg-card/80 py-2 px-3 select-none">
          <button
            type="button"
            onClick={goToPrevPage}
            disabled={pageNumber <= 1}
            className="flex shrink-0 items-center justify-center w-7 h-7 rounded-md text-muted-foreground hover:bg-muted hover:text-foreground disabled:opacity-30 disabled:cursor-not-allowed transition-colors"
            aria-label="Pagina precedente"
          >
            <ChevronLeft size={16} />
          </button>

          <div className="flex shrink-0 items-center gap-1.5 text-xs text-muted-foreground">
            <input
              type="number"
              min={1}
              max={numPages}
              value={pageNumber}
              onChange={handlePageInput}
              className="w-10 rounded-md border border-border bg-background px-1.5 py-0.5 text-center text-xs text-foreground focus:outline-none focus:ring-1 focus:ring-primary [appearance:textfield] [&::-webkit-inner-spin-button]:appearance-none [&::-webkit-outer-spin-button]:appearance-none"
              aria-label="Numero pagina"
            />
            <span>/</span>
            <span className="font-medium text-foreground">{numPages}</span>
          </div>

          <button
            type="button"
            onClick={goToNextPage}
            disabled={pageNumber >= numPages}
            className="flex shrink-0 items-center justify-center w-7 h-7 rounded-md text-muted-foreground hover:bg-muted hover:text-foreground disabled:opacity-30 disabled:cursor-not-allowed transition-colors"
            aria-label="Pagina successiva"
          >
            <ChevronRight size={16} />
          </button>

          <div className="w-px h-5 shrink-0 bg-border mx-1" aria-hidden />

          <button
            type="button"
            onClick={zoomOut}
            disabled={zoomScale <= ZOOM_MIN}
            className="flex shrink-0 items-center justify-center w-7 h-7 rounded-md text-muted-foreground hover:bg-muted hover:text-foreground disabled:opacity-30 disabled:cursor-not-allowed transition-colors"
            aria-label="Riduci zoom (Ctrl −)"
            title="Riduci zoom (Ctrl −)"
          >
            <ZoomOut size={14} />
          </button>

          <button
            type="button"
            onClick={zoomReset}
            className="min-w-[3rem] shrink-0 rounded-md border border-border bg-background px-2 py-0.5 text-center text-xs text-foreground hover:bg-muted transition-colors"
            aria-label="Reset zoom (Ctrl 0)"
            title="Reset zoom (Ctrl 0)"
          >
            {Math.round(zoomScale * 100)}%
          </button>

          <button
            type="button"
            onClick={zoomIn}
            disabled={zoomScale >= ZOOM_MAX}
            className="flex shrink-0 items-center justify-center w-7 h-7 rounded-md text-muted-foreground hover:bg-muted hover:text-foreground disabled:opacity-30 disabled:cursor-not-allowed transition-colors"
            aria-label="Aumenta zoom (Ctrl +)"
            title="Aumenta zoom (Ctrl +)"
          >
            <ZoomIn size={14} />
          </button>

          <button
            type="button"
            onClick={zoomReset}
            disabled={zoomScale === ZOOM_DEFAULT}
            className="flex shrink-0 items-center justify-center w-7 h-7 rounded-md text-muted-foreground hover:bg-muted hover:text-foreground disabled:opacity-30 disabled:cursor-not-allowed transition-colors"
            aria-label="Reset zoom (Ctrl 0)"
            title="Reset zoom (Ctrl 0)"
          >
            <RotateCcw size={13} />
          </button>
        </div>
      )}

      {/* Area documento — scorrimento continuo verticale di tutte le pagine */}
      <div
        ref={containerRef}
        onScroll={handleScroll}
        className="flex-1 min-h-0 overflow-y-scroll overflow-x-auto bg-muted/10 px-6 py-4"
      >
        <Document
          file={src}
          onLoadSuccess={onDocumentLoadSuccess}
          loading={
            <div className="flex flex-col items-center justify-center gap-3 py-12 text-muted-foreground">
              <span className="text-xs font-medium animate-pulse">Caricamento documento…</span>
            </div>
          }
          error={
            <div className="flex flex-col items-center justify-center gap-2 py-12 text-destructive">
              <span className="text-sm font-semibold">Impossibile caricare il PDF</span>
              <span className="text-xs text-muted-foreground">
                Verifica che il file sia un PDF valido o riprova più tardi.
              </span>
            </div>
          }
          noData={
            <div className="flex flex-col items-center justify-center gap-2 py-12 text-muted-foreground">
              <span className="text-xs">Nessun documento da visualizzare.</span>
            </div>
          }
        >
          {numPages > 0 ? (
            <div
              ref={pagesOuterRef}
              className="mx-auto flex flex-col items-center pb-8"
              style={{ width: "100%" }}
            >
              <div
                ref={pagesInnerRef}
                className="flex flex-col items-center gap-4"
                style={{ width: RENDER_WIDTH }}
              >
                {Array.from({ length: numPages }, (_, idx) => idx + 1).map((page) => {
                  const renderNow =
                    renderedPages.has(page) ||
                    Math.abs(page - pageNumber) <= 1 ||
                    page === initialPage;
                  return (
                    <div
                      key={page}
                      ref={(el) => {
                        if (el) pageRefs.current.set(page, el);
                        else pageRefs.current.delete(page);
                      }}
                      data-page-number={page}
                      className="relative shrink-0"
                      style={{ width: RENDER_WIDTH }}
                    >
                      {renderNow ? (
                        <PdfPage
                          page={page}
                          customTextRenderer={
                            activeHighlightRegex ? renderTextItem : undefined
                          }
                        />
                      ) : (
                        <div
                          aria-label={`Pagina ${page}`}
                          className="animate-pulse rounded-sm bg-card/70 shadow-sm"
                          style={{
                            width: RENDER_WIDTH,
                            height: ESTIMATED_PAGE_HEIGHT,
                          }}
                        />
                      )}
                    </div>
                  );
                })}
              </div>
            </div>
          ) : null}
        </Document>
      </div>
    </div>
  );
}
