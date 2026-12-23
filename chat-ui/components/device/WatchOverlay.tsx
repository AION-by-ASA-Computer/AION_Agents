"use client";

/**
 * What the phone shows while an agent watches through a camera (`camera.burst`):
 * the live picture, the time left and a large Stop button. It covers the page but
 * not the privacy-pause bar. Screen readers are told when it starts and ends.
 */

import { useEffect, useRef, useState } from "react";
import { Square } from "lucide-react";

import { authPrimaryBtnCls } from "@/components/auth/AuthShell";
import { cn } from "@/lib/cn";
import type { Capture } from "@/lib/device-node/runtime";
import { useT } from "@/lib/i18n/use-t";

const secondsLeft = (endsAt: number) => Math.max(0, Math.ceil((endsAt - Date.now()) / 1000));

export function WatchOverlay({ capture, onStop }: { capture: Capture | null; onStop: () => void }) {
  const t = useT();
  const watch = capture?.kind === "watch" && capture.endsAt ? capture : null;
  // The live region stays mounted, so the end is announced too.
  const [watched, setWatched] = useState(false);
  if (watch && !watched) setWatched(true);

  return (
    <>
      <p role="status" className="sr-only">
        {watch
          ? t(`device.watch.started_${watch.target === "camera-front" ? "front" : "back"}`, { seconds: watch.seconds ?? 0 })
          : watched
            ? t("device.watch.ended")
            : ""}
      </p>
      {watch && <Watching key={watch.endsAt} watch={watch} onStop={onStop} />}
    </>
  );
}

function Watching({ watch, onStop }: { watch: Capture; onStop: () => void }) {
  const t = useT();
  const video = useRef<HTMLVideoElement>(null);
  const stop = useRef<HTMLButtonElement>(null);
  const [left, setLeft] = useState(() => secondsLeft(watch.endsAt!));
  const [stopped, setStopped] = useState(false);

  useEffect(() => {
    if (video.current) video.current.srcObject = (watch.preview as MediaStream | null) ?? null;
  }, [watch.preview]);
  useEffect(() => stop.current?.focus(), []);
  useEffect(() => {
    const timer = setInterval(() => setLeft(secondsLeft(watch.endsAt!)), 250);
    return () => clearInterval(timer);
  }, [watch.endsAt]);

  return (
    <div
      role="dialog"
      aria-labelledby="device-watch-title"
      className="fixed inset-0 z-40 flex flex-col gap-3 bg-background px-4 pb-[calc(6.5rem+env(safe-area-inset-bottom))] pt-4"
    >
      <h2 id="device-watch-title" className="flex items-center justify-center gap-2 text-center text-lg font-semibold">
        <span aria-hidden className="h-3 w-3 shrink-0 animate-pulse rounded-full bg-destructive" />
        {t(`device.watch.title_${watch.target === "camera-front" ? "front" : "back"}`)}
      </h2>
      <div className="relative min-h-0 flex-1 overflow-hidden rounded-2xl bg-black">
        <video ref={video} autoPlay muted playsInline className="h-full w-full object-contain" />
      </div>
      {/* Not read out every second; the start and the end are announced. */}
      <p className="text-center text-3xl font-semibold tabular-nums" aria-label={t("device.watch.left", { seconds: left })}>
        {left} s
      </p>
      <button
        ref={stop}
        type="button"
        className={cn(authPrimaryBtnCls, "mx-auto h-auto min-h-16 w-full max-w-md py-3 text-lg")}
        disabled={stopped}
        onClick={() => {
          setStopped(true);
          onStop();
        }}
      >
        <Square className="h-5 w-5 shrink-0 fill-current" aria-hidden />
        {t(stopped ? "device.watch.sending" : "device.watch.stop")}
      </button>
    </div>
  );
}
