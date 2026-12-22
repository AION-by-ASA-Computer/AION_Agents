"use client";

/**
 * Bottom sheet for the two questions the phone asks its holder: "may I capture?"
 * and an agent's `display.show` message. It sits above the page but below the
 * privacy-pause bar, which must stay reachable.
 */

import { useEffect, useRef } from "react";

import { authOutlineBtnCls, authPrimaryBtnCls } from "@/components/auth/AuthShell";
import { cn } from "@/lib/cn";
import type { Prompt } from "@/lib/device-node/runtime";
import { useT } from "@/lib/i18n/use-t";

const buttonSize = "h-auto min-h-12 py-2 text-center text-base";

export function PromptSheet({
  prompt,
  onAnswer,
}: {
  prompt: Prompt;
  onAnswer: (accepted: boolean, choice?: string) => void;
}) {
  const t = useT();
  const sheet = useRef<HTMLDivElement>(null);
  useEffect(() => sheet.current?.focus(), [prompt.id]);

  const audio = prompt.kind === "consent" && (prompt.action === "mic.record" || prompt.action === "mic.transcribe");
  const words = prompt.kind === "consent" && prompt.action === "mic.transcribe";
  const watch = prompt.kind === "consent" && prompt.action === "camera.burst";
  const title =
    prompt.kind === "display"
      ? t("device.prompt.message_title")
      : t(words ? "device.prompt.transcribe_title" : audio ? "device.prompt.audio_title" : watch ? "device.prompt.watch_title" : "device.prompt.photo_title");

  return (
    <div className="fixed inset-0 z-40 flex items-end justify-center bg-black/60 px-3 pb-[calc(6.5rem+env(safe-area-inset-bottom))] pt-4">
      <div
        ref={sheet}
        tabIndex={-1}
        role="alertdialog"
        aria-labelledby="device-prompt-title"
        aria-describedby="device-prompt-text"
        className="auth-enter flex max-h-full w-full max-w-md flex-col gap-4 overflow-y-auto rounded-2xl border border-border bg-popover p-5 shadow-xl outline-none"
      >
        <h2 id="device-prompt-title" className="text-lg font-semibold text-balance">
          {title}
        </h2>
        {/* Text of an agent is shown as plain text only. */}
        <p id="device-prompt-text" className="whitespace-pre-wrap break-words text-base leading-relaxed">
          {prompt.kind === "display"
            ? prompt.text
            : audio
              ? t(words ? "device.prompt.transcribe_text" : "device.prompt.audio_text", { seconds: prompt.seconds ?? 0 })
              : watch
                ? t(`device.prompt.watch_text_${prompt.target === "camera-front" ? "front" : "back"}`, {
                    seconds: prompt.seconds ?? 0,
                  })
              : t("device.prompt.photo_text", { device: t(`device.child.${prompt.target}`) })}
        </p>
        <div className="flex flex-col gap-2">
          {prompt.kind === "consent" ? (
            <>
              <button type="button" className={cn(authPrimaryBtnCls, buttonSize)} onClick={() => onAnswer(true)}>
                {t("device.prompt.allow")}
              </button>
              <button type="button" className={cn(authOutlineBtnCls, buttonSize)} onClick={() => onAnswer(false)}>
                {t("device.prompt.deny")}
              </button>
            </>
          ) : (
            <>
              {prompt.options.map((option, index) => (
                <button
                  key={index}
                  type="button"
                  className={cn(authOutlineBtnCls, buttonSize, "break-words")}
                  onClick={() => onAnswer(true, option)}
                >
                  {option}
                </button>
              ))}
              <button
                type="button"
                className={cn(prompt.options.length ? authOutlineBtnCls : authPrimaryBtnCls, buttonSize)}
                onClick={() => onAnswer(false)}
              >
                {t(prompt.options.length ? "device.prompt.close" : "device.prompt.ok")}
              </button>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
