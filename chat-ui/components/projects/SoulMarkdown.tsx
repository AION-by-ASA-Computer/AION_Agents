"use client";

/**
 * Rendered Markdown of the project instructions (`SOUL.md`).
 *
 * Used by the "Anteprima" tab of `SoulEditorDialog` and by the "Istruzioni"
 * tab of the project side panel. It renders like a document, not like a chat
 * message: `.prose-chat` alone has no list markers or heading scale (chat
 * messages add those through their own ReactMarkdown components), so
 * `.prose-doc` (app/globals.css) adds them, plus single line breaks kept as
 * written, since owners usually write one instruction per line.
 */

import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

import { cn } from "@/lib/cn";

export function SoulMarkdown({ content, className }: { content: string; className?: string }) {
  return (
    <article className={cn("prose-chat prose-doc", className)}>
      {/* No raw HTML (react-markdown default); scripts are dropped anyway. */}
      <ReactMarkdown remarkPlugins={[remarkGfm]} disallowedElements={["script"]} unwrapDisallowed>
        {content}
      </ReactMarkdown>
    </article>
  );
}
