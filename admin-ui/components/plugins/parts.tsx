"use client";

/**
 * Building blocks shared by the pages of the Plugins section: breadcrumb bar, top
 * panel, titled sections, label/value rows and the list of skills.
 *
 * Role: one layout for every detail page, same language as the gallery
 * (`plugins.css`). Ported from AION Desktop (`reader-parts.tsx`). Presentational.
 */
import { ArrowLeft, BadgeCheck, ChevronRight, Loader2 } from "lucide-react";
import { useLayoutEffect, useRef, type ReactNode } from "react";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";

/** Frame of every page: the shell already adds the side gutters. */
export const PAGE = "mx-auto w-full max-w-[1140px]";

/** The scrolling area of the admin shell that holds `el`. */
export const scrollerOf = (el: Element | null) => el?.closest("main") ?? null;

/**
 * Bar with the way back, the breadcrumb and the page's actions. Sticks under the
 * shell header (3.5rem). It also starts the page at its top: a skill opened from
 * the bottom of a plugin page would otherwise open in the middle of its text.
 */
export function Bar({ onBack, children, actions }: { onBack: () => void; children: ReactNode; actions?: ReactNode }) {
  const t = useT();
  const ref = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    scrollerOf(ref.current)?.scrollTo({ top: 0 });
  }, []);
  return (
    <div ref={ref} className="sticky top-14 z-10 border-b border-border bg-background/95 backdrop-blur-[6px]">
      <div className={cn(PAGE, "flex min-h-[52px] flex-wrap items-center gap-2 py-2 text-[13px]")}>
        <nav aria-label={t("admin_plugins.breadcrumb")} className="flex min-w-0 flex-1 basis-[240px] items-center gap-1.5">
          <button
            type="button"
            onClick={onBack}
            title={t("admin_plugins.back")}
            className="focus-ring -ml-1.5 inline-flex h-7 shrink-0 cursor-pointer items-center gap-1 rounded-lg px-1.5 text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
          >
            <ArrowLeft className="h-4 w-4" aria-hidden />
            {t("admin_plugins.crumb")}
          </button>
          <ChevronRight className="h-3.5 w-3.5 shrink-0 text-muted-foreground" aria-hidden />
          {children}
        </nav>
        {actions ? <div className="flex shrink-0 flex-wrap items-center gap-2">{actions}</div> : null}
      </div>
    </div>
  );
}

/** Last crumb: the page the user is on. */
export const Current = ({ children }: { children: ReactNode }) => (
  <span aria-current="page" className="truncate font-semibold">
    {children}
  </span>
);

/** Crumb that goes back to the plugin a skill belongs to. */
export const CrumbLink = ({ onClick, children }: { onClick: () => void; children: ReactNode }) => (
  <>
    <button type="button" onClick={onClick} className="focus-ring max-w-[40%] shrink-0 cursor-pointer truncate rounded text-muted-foreground hover:text-foreground">
      {children}
    </button>
    <ChevronRight className="h-3.5 w-3.5 shrink-0 text-muted-foreground" aria-hidden />
  </>
);

/**
 * Top panel: logo (again, large and cropped, in the corner), name, what it does
 * and, as `children`, the one thing to decide on this page.
 */
export function Hero({ glyph, title, verified = false, byline, lead, children }: { glyph: ReactNode; title: string; verified?: boolean; byline?: ReactNode; lead?: string; children?: ReactNode }) {
  const t = useT();
  return (
    <header className="pl-hero">
      <span aria-hidden className="pl-ghost">
        {glyph}
      </span>
      <div className="flex items-start gap-5 @max-[600px]:flex-col @max-[600px]:gap-4">
        {glyph}
        <div className="min-w-0 max-w-[68ch] flex-1">
          <h1 className="text-balance text-[28px] font-bold leading-[1.15] tracking-[-0.025em] [overflow-wrap:anywhere]">
            {title}
            {verified ? <BadgeCheck className="ml-2 inline h-5 w-5 align-[-2px] text-primary" aria-label={t("admin_plugins.verified.badge")} /> : null}
          </h1>
          {byline ? <p className="mt-1 text-[13px] text-muted-foreground">{byline}</p> : null}
          {lead ? <p className="mt-3 text-pretty text-[15px] leading-relaxed text-foreground/80">{lead}</p> : null}
        </div>
      </div>
      {children ? <div className="mt-7">{children}</div> : null}
    </header>
  );
}

export function Section({ title, count, lead, aside, children }: { title: string; count?: number; lead?: ReactNode; aside?: ReactNode; children?: ReactNode }) {
  return (
    <section className="mt-11 first:mt-0">
      <div className="mb-4 flex items-end justify-between gap-4">
        <div className="min-w-0">
          <h2 className="flex items-baseline gap-2 text-[18px] font-semibold tracking-[-0.015em]">
            {title}
            {count !== undefined ? <span className="text-[14px] font-normal tabular-nums text-muted-foreground">{count}</span> : null}
          </h2>
          {lead ? <p className="mt-1 max-w-[72ch] text-[13.5px] text-muted-foreground">{lead}</p> : null}
        </div>
        {aside}
      </div>
      {children}
    </section>
  );
}

/** Label/value rows, side by side (`across`) at the foot of a page. */
export const Facts = ({ children, across = false }: { children: ReactNode; across?: boolean }) => (
  <dl className={across ? "grid grid-cols-[repeat(auto-fit,minmax(min(100%,220px),1fr))] gap-x-8 gap-y-5 text-[13px]" : "space-y-3 text-[13px]"}>{children}</dl>
);

export const Fact = ({ label, children }: { label: string; children: ReactNode }) => (
  <div className="min-w-0">
    <dt className="text-xs text-muted-foreground">{label}</dt>
    <dd className="mt-1 flex min-w-0 flex-wrap gap-x-3 gap-y-1.5 [overflow-wrap:anywhere]">{children}</dd>
  </div>
);

const LinkedNote = () => <span className="mt-1.5 block text-xs text-muted-foreground">{useT()("admin_plugins.linked")}</span>;

/** One box per skill, which opens it. */
/* `linked`: the skill lives in another plugin. */
export function SkillList({ skills, onOpen }: { skills: { id: string; title: string; description: string; linked?: boolean }[]; onOpen: (id: string) => void }) {
  return (
    <ul className="pl-tiles">
      {skills.map((s) => (
        <li key={s.id} className="pl-skill">
          <button type="button" onClick={() => onOpen(s.id)} className="pl-hit group flex w-full items-start gap-3 text-left">
            <span className="min-w-0 flex-1">
              <span className="block truncate text-[15px] font-semibold tracking-[-0.01em]">{s.title}</span>
              {s.description ? <span className="mt-1.5 line-clamp-3 block max-w-[80ch] text-[13px] leading-normal text-muted-foreground">{s.description}</span> : null}
              {s.linked ? <LinkedNote /> : null}
            </span>
            <ChevronRight className="mt-0.5 h-4 w-4 shrink-0 text-muted-foreground transition-transform duration-200 ease-out group-hover:translate-x-0.5" aria-hidden />
          </button>
        </li>
      ))}
    </ul>
  );
}

export const Spinner = () => <Loader2 className="animate-spin" aria-hidden />;

/** "Loading" line. */
export const Loading = ({ children }: { children: ReactNode }) => (
  <p role="status" className="flex items-center gap-2 py-4 text-[13.5px] text-muted-foreground">
    <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
    {children}
  </p>
);

/** Error with an optional retry. */
export function Problem({ children, onRetry }: { children: ReactNode; onRetry?: () => void }) {
  const t = useT();
  return (
    <div role="alert" className="flex flex-wrap items-center gap-3 rounded-2xl bg-destructive/10 px-4 py-3 text-[13px] text-destructive">
      <span className="min-w-0 flex-1 [overflow-wrap:anywhere]">{children}</span>
      {onRetry ? (
        <button type="button" onClick={onRetry} className="pl-btn">
          {t("admin_plugins.retry")}
        </button>
      ) : null}
    </div>
  );
}

/** Exact command line or address of a server: what is trusted by installing it. */
export const Target = ({ text }: { text: string }) => (
  <code className="mt-3 block max-w-full overflow-x-auto whitespace-pre rounded-xl bg-foreground/[0.05] px-3 py-2 font-mono text-[12px]">{text}</code>
);
