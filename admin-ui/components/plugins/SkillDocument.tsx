"use client";

/**
 * Reading view of one skill: title, "when it is used" text, instructions and an
 * outline of their sections.
 *
 * Role: the same page for the skills of an installed plugin and of a preview not
 * installed yet; the caller passes how to load the text. A plugin's text is
 * untrusted: react-markdown renders no raw HTML, and links and images are
 * flattened to text, so reading a skill never contacts another site.
 */
import { Children, isValidElement, memo, useEffect, useMemo, useState, type ReactNode } from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";
import { errorText } from "./api";
import { headingAnchor, skillBody, skillOutline } from "./logic";
import { Bar, Hero, Loading, PAGE, Problem } from "./parts";

/** Text inside rendered children, to build a heading's anchor. */
function textOf(node: ReactNode): string {
  return Children.toArray(node)
    .map((c) => (typeof c === "string" || typeof c === "number" ? String(c) : isValidElement<{ children?: ReactNode }>(c) ? textOf(c.props.children) : ""))
    .join("");
}

const COMPONENTS: Components = {
  a: ({ href, children }) => (
    <span title={href} className="underline decoration-foreground/30 underline-offset-[3px]">
      {children}
    </span>
  ),
  img: ({ alt }) => <span className="text-muted-foreground">{alt}</span>,
  // Offset below the shell header and the breadcrumb bar.
  h2: ({ children }) => (
    <h2 id={headingAnchor(textOf(children))} className="scroll-mt-32">
      {children}
    </h2>
  ),
  table: ({ children }) => (
    <div className="my-4 overflow-x-auto rounded-xl border border-border">
      <table className="w-full border-collapse text-[13px] [&_td]:border-t [&_td]:border-border [&_td]:px-3 [&_td]:py-2 [&_th]:bg-muted/60 [&_th]:px-3 [&_th]:py-2 [&_th]:text-left [&_th]:font-semibold">{children}</table>
    </div>
  ),
};

const PROSE =
  "max-w-[72ch] text-[14.5px] leading-[1.7] text-foreground [overflow-wrap:anywhere] " +
  "[&_p]:my-4 [&_ol]:my-4 [&_ol]:list-decimal [&_ol]:pl-[22px] [&_ul]:my-4 [&_ul]:list-disc [&_ul]:pl-[22px] [&_li]:mb-2 [&_li]:pl-1 [&_li::marker]:text-muted-foreground [&_strong]:font-semibold " +
  "[&_h1]:mb-3 [&_h1]:mt-10 [&_h1]:text-[19px] [&_h1]:font-semibold [&_h2]:mb-3 [&_h2]:mt-10 [&_h2]:text-[17px] [&_h2]:font-semibold [&_h3]:mb-2 [&_h3]:mt-7 [&_h3]:text-[15px] [&_h3]:font-semibold " +
  "[&_hr]:my-8 [&_hr]:border-border [&_blockquote]:my-4 [&_blockquote]:rounded-xl [&_blockquote]:bg-muted/50 [&_blockquote]:px-4 [&_blockquote]:py-3 [&_blockquote]:text-muted-foreground " +
  "[&_:not(pre)>code]:rounded-md [&_:not(pre)>code]:bg-muted [&_:not(pre)>code]:px-1.5 [&_:not(pre)>code]:py-0.5 [&_:not(pre)>code]:font-mono [&_:not(pre)>code]:text-[0.86em] " +
  "[&_pre]:my-4 [&_pre]:overflow-x-auto [&_pre]:rounded-xl [&_pre]:border [&_pre]:border-border [&_pre]:bg-muted/60 [&_pre]:px-4 [&_pre]:py-3 [&_pre]:font-mono [&_pre]:text-[12.5px] [&_pre]:leading-relaxed [&>:first-child]:mt-0";

const SkillMarkdown = memo(function SkillMarkdown({ text }: { text: string }) {
  return (
    <div className={PROSE}>
      <ReactMarkdown remarkPlugins={[remarkGfm]} components={COMPONENTS}>
        {text}
      </ReactMarkdown>
    </div>
  );
});

/** Scrolls to a heading, smoothly unless the user asked for reduced motion. */
function jumpTo(id: string) {
  const smooth = !window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  document.getElementById(id)?.scrollIntoView({ behavior: smooth ? "smooth" : "auto", block: "start" });
}

/**
 * @param load reads the full text; called again on retry
 * @param crumbs breadcrumb after "Plugins"
 * @param lead what goes in the top panel (the agents that use the skill)
 * @param details `Facts` of the side column
 * @param actions extra buttons of the bar (edit, delete)
 */
export function SkillDocument({
  title,
  description,
  glyph,
  load,
  crumbs,
  lead,
  details,
  actions,
  onBack,
}: {
  title: string;
  description: string;
  glyph: ReactNode;
  load: () => Promise<{ text: string }>;
  crumbs: ReactNode;
  lead?: ReactNode;
  details: ReactNode;
  actions?: ReactNode;
  onBack: () => void;
}) {
  const t = useT();
  const [raw, setRaw] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [state, setState] = useState<{ text?: string; error?: string }>({});

  useEffect(() => {
    let live = true;
    load().then(
      (r) => live && setState({ text: r.text }),
      (e: unknown) => live && setState({ error: errorText(e, t) }),
    );
    return () => {
      live = false;
    };
    // The page is remounted (`key`) for another skill; `load` is a new function at every render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [attempt]);

  const body = useMemo(() => skillBody(state.text ?? ""), [state.text]);
  const outline = useMemo(() => skillOutline(body), [body]);
  return (
    <>
      <Bar
        onBack={onBack}
        actions={
          <>
            <div role="group" aria-label={t("admin_plugins.skill.view")} className="flex h-8 shrink-0 rounded-[10px] bg-foreground/[0.09] p-0.5">
              {[false, true].map((mode) => (
                <button
                  key={String(mode)}
                  type="button"
                  aria-pressed={raw === mode}
                  onClick={() => setRaw(mode)}
                  className={cn("focus-ring h-7 cursor-pointer rounded-lg px-3 text-[13px] font-semibold transition-colors", raw === mode ? "bg-background text-foreground" : "text-muted-foreground hover:text-foreground")}
                >
                  {t(mode ? "admin_plugins.skill.source" : "admin_plugins.skill.text")}
                </button>
              ))}
            </div>
            {actions}
          </>
        }
      >
        {crumbs}
      </Bar>
      <div className={cn(PAGE, "pb-20 pt-6")}>
        <Hero glyph={glyph} title={title} lead={description}>
          {lead}
        </Hero>
        <div className="mt-10 grid gap-x-14 gap-y-9 @[960px]:grid-cols-[minmax(0,1fr)_260px]">
          {/* Above the text on a narrow page, where it would be lost after a long read. */}
          <aside className="min-w-0 @[960px]:order-last">
            <div className="@[960px]:sticky @[960px]:top-32">
              <h2 className="mb-3 text-[13px] font-semibold">{t("admin_plugins.details")}</h2>
              {details}
              {!raw && outline.length > 1 ? (
                <nav aria-label={t("admin_plugins.skill.outline")} className="mt-7 hidden @[960px]:block">
                  <h2 className="mb-3 text-[13px] font-semibold">{t("admin_plugins.skill.outline")}</h2>
                  <ol className="space-y-0.5 text-[13px]">
                    {outline.map((item) => (
                      <li key={item.id}>
                        <button type="button" onClick={() => jumpTo(item.id)} className="focus-ring -mx-2 w-[calc(100%+1rem)] cursor-pointer rounded-lg px-2 py-1 text-left leading-snug text-muted-foreground transition-colors hover:bg-muted hover:text-foreground">
                          {item.text}
                        </button>
                      </li>
                    ))}
                  </ol>
                </nav>
              ) : null}
            </div>
          </aside>
          <div className="min-w-0 max-w-[72ch]">
            {state.error ? (
              <Problem
                onRetry={() => {
                  setState({});
                  setAttempt((n) => n + 1);
                }}
              >
                {state.error}
              </Problem>
            ) : state.text === undefined ? (
              <Loading>{t("admin_plugins.skill.loading")}</Loading>
            ) : raw ? (
              <pre className="overflow-x-auto whitespace-pre-wrap break-words rounded-[20px] bg-foreground/[0.035] px-5 py-4 font-mono text-[12.5px] leading-relaxed">{state.text}</pre>
            ) : (
              <SkillMarkdown text={body} />
            )}
          </div>
        </div>
      </div>
    </>
  );
}
