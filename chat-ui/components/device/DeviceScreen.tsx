"use client";

/**
 * The running Node (/device): connection, mode, station preview, capture
 * indicator, the list of allowed devices and the always-visible privacy pause.
 * Built for one hand: the primary actions sit at the bottom of the screen.
 */

import { useEffect, useRef, useState } from "react";
import { Loader2, Pause, Play, QrCode } from "lucide-react";

import { ChatBrand } from "@/components/brand/ChatBrand";
import { AuthAlert, AuthShell, AuthHeading, authOutlineBtnCls, authPrimaryBtnCls, authQuietBtnCls } from "@/components/auth/AuthShell";
import { ConfirmationCode } from "@/components/device/ConfirmationCode";
import { DeviceToggles } from "@/components/device/DeviceToggles";
import { PromptSheet } from "@/components/device/PromptSheet";
import { Switch } from "@/components/ui/Switch";
import { TalkPanel, useTalk } from "@/components/device/TalkPanel";
import { WatchOverlay } from "@/components/device/WatchOverlay";
import { cn } from "@/lib/cn";
import { usePhoneNode, useWakeLock } from "@/lib/device-node/react";
import type { NodeState, PhoneNode } from "@/lib/device-node/runtime";
import type { CameraId } from "@/lib/device-node/protocol";
import { useT } from "@/lib/i18n/use-t";

const card = "rounded-2xl border border-border/70 bg-card p-4";

export function DeviceScreen() {
  const t = useT();
  const { node, state, support } = usePhoneNode();

  if (support === "insecure" || support === "unsupported") {
    return (
      <AuthShell>
        <AuthHeading title={t("device.title")} />
        <AuthAlert>{t(`device.${support}`)}</AuthAlert>
      </AuthShell>
    );
  }
  if (!node || !state || state.phase === "loading") {
    return (
      <div className="flex min-h-[100dvh] items-center justify-center">
        <Loader2 className="h-6 w-6 animate-spin text-primary" aria-label={t("device.title")} />
      </div>
    );
  }
  if (state.phase === "unpaired") {
    return (
      <AuthShell>
        <AuthHeading
          icon={<QrCode className="h-5 w-5" aria-hidden />}
          title={t("device.unpaired.title")}
          description={t("device.unpaired.text")}
        />
      </AuthShell>
    );
  }
  return <Running node={node} state={state} />;
}

function Running({ node, state }: { node: PhoneNode; state: NodeState }) {
  const t = useT();
  const { settings, link, started, prompt } = state;
  const station = settings.mode === "station";
  const { talk, view } = useTalk(node, state);
  // The screen also stays on while a question is being asked or answered.
  useWakeLock((started && station && !settings.paused) || view.phase !== "idle");

  // Before Start nothing is connected: ask once whether somebody has approved this phone.
  const [approval, setApproval] = useState<Awaited<ReturnType<PhoneNode["checkApproval"]>> | null>(null);
  useEffect(() => {
    if (started) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    const check = async () => {
      const result = await node.checkApproval();
      if (cancelled) return;
      setApproval(result);
      // "unreachable" may be a flaky network or a rate limit: keep asking.
      if (result === "pending" || result === "unreachable") timer = setTimeout(check, 4000);
    };
    void check();
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [node, started]);

  const pending = started ? link === "pending_approval" : approval === "pending";
  const gone = link === "revoked" || link === "unknown_node" || (!started && approval === "revoked");

  return (
    <div className="min-h-[100dvh] bg-background text-foreground">
      <div inert={!!prompt || state.capture?.kind === "watch"} className="mx-auto flex w-full max-w-md flex-col gap-4 px-4 pb-36 pt-4">
        <header className="flex flex-wrap items-center justify-between gap-2">
          <ChatBrand placement="topbar" className="h-7 max-w-[110px]" />
          <LinkBadge state={state} />
        </header>
        <h1 className="break-words text-xl font-semibold tracking-tight">{state.nodeName}</h1>

        {gone && <AuthAlert>{t("device.confirm.rejected")}</AuthAlert>}
        {pending && <ConfirmationCode code={state.confirmationCode} />}
        {link === "replaced" && (
          <button type="button" className={cn(authPrimaryBtnCls, "h-12")} onClick={() => node.restartConnection()}>
            {t("device.reconnect")}
          </button>
        )}

        {!gone && !pending && <TalkPanel node={node} state={state} talk={talk} view={view} />}

        {!started && !gone && (
          <div className="flex flex-col gap-2">
            {/* Secondary next to the talk button, which also brings the phone online. */}
            <button
              type="button"
              className={cn(view.info?.available ? authOutlineBtnCls : authPrimaryBtnCls, "h-14 text-base")}
              onClick={() => {
                node.acknowledgeStation();
                void node.start();
              }}
            >
              <Play className="h-5 w-5" aria-hidden />
              {t("device.start")}
            </button>
            <p className="text-center text-sm text-muted-foreground">{t("device.start_hint")}</p>
            {station && !settings.stationNotice && settings.unattendedCamera !== false && (
              <p role="status" className="rounded-xl border border-warning/60 bg-warning/10 p-3 text-center text-sm">
                {t("device.station.notice")}
              </p>
            )}
          </div>
        )}

        <CaptureBanner state={state} />

        {settings.paused && (
          <div role="status" className="rounded-2xl border border-warning/60 bg-warning/10 p-4">
            <p className="font-semibold">{t("device.paused_title")}</p>
            <p className="text-sm text-muted-foreground">{t("device.paused_text")}</p>
          </div>
        )}

        <section className={card} aria-labelledby="device-mode">
          <h2 id="device-mode" className="mb-2 text-sm font-semibold">
            {t("device.mode.label")}
          </h2>
          <div role="radiogroup" aria-labelledby="device-mode" className="flex flex-wrap gap-2">
            {(["personal", "station"] as const).map((mode) => (
              <button
                key={mode}
                type="button"
                role="radio"
                aria-checked={settings.mode === mode}
                onClick={() => void node.setMode(mode)}
                className={cn(
                  "focus-ring min-h-12 flex-1 basis-32 break-words rounded-xl border px-3 py-2 text-sm font-semibold",
                  settings.mode === mode
                    ? "border-primary bg-primary/10 text-foreground"
                    : "border-border/80 text-muted-foreground",
                )}
              >
                {t(`device.mode.${mode}`)}
              </button>
            ))}
          </div>
          <p className="mt-2 text-sm text-muted-foreground">{t(`device.mode.${settings.mode}_hint`)}</p>
        </section>

        {station && <Station node={node} state={state} />}

        <section className={card} aria-labelledby="device-list">
          <h2 id="device-list" className="mb-1 text-sm font-semibold">
            {t("device.devices_title")}
          </h2>
          <DeviceToggles node={node} state={state} />
        </section>

        <Footer node={node} started={started} />
      </div>

      <WatchOverlay capture={state.capture} onStop={() => node.stopWatching()} />

      {prompt && <PromptSheet prompt={prompt} onAnswer={(ok, choice) => node.answer(ok, choice)} />}

      {/* Above every overlay: pausing must always be possible. */}
      <div className="fixed inset-x-0 bottom-0 z-50 border-t border-border bg-background/95 px-4 pb-[calc(0.75rem+env(safe-area-inset-bottom))] pt-3 backdrop-blur">
        <button
          type="button"
          aria-pressed={settings.paused}
          onClick={() => void node.setPaused(!settings.paused)}
          className={cn(
            settings.paused ? authPrimaryBtnCls : authOutlineBtnCls,
            "mx-auto flex h-auto min-h-14 w-full max-w-md py-2 text-center text-base",
          )}
        >
          {settings.paused ? <Play className="h-5 w-5 shrink-0" aria-hidden /> : <Pause className="h-5 w-5 shrink-0" aria-hidden />}
          {t(settings.paused ? "device.resume" : "device.pause")}
        </button>
      </div>
    </div>
  );
}

function LinkBadge({ state }: { state: NodeState }) {
  const t = useT();
  const online = state.started && state.link === "online";
  return (
    <span role="status" className="inline-flex items-center gap-2 rounded-full border border-border px-3 py-1 text-xs font-medium">
      <span aria-hidden className={cn("h-2 w-2 rounded-full", online ? "bg-success" : "bg-muted-foreground")} />
      {t(`device.link.${state.started ? state.link : "stopped"}`)}
    </span>
  );
}

/** The on-screen indicator: visible whenever a photo is taken or audio recorded. */
function CaptureBanner({ state }: { state: NodeState }) {
  const t = useT();
  // Watching has its own full screen (`WatchOverlay`).
  const capture =
    state.capture?.kind === "watch"
      ? null
      : (state.capture ?? (state.photoNotice ? ({ target: "camera-back", kind: "photo" } as const) : null));

  return (
    <div aria-live="assertive">
      {capture && (
        <div className="sticky top-2 z-30 flex items-center gap-3 rounded-2xl bg-destructive p-4 font-semibold text-destructive-foreground">
          <span aria-hidden className="h-3 w-3 shrink-0 animate-pulse rounded-full bg-current" />
          {"endsAt" in capture && capture.endsAt ? (
            <Countdown key={capture.endsAt} endsAt={capture.endsAt} />
          ) : (
            // No end time: a spoken question, which lasts as long as the person holds the button.
            t(capture.kind === "audio" ? "device.capture.question" : "device.capture.photo")
          )}
        </div>
      )}
    </div>
  );
}

const secondsLeft = (endsAt: number) => Math.max(0, Math.ceil((endsAt - Date.now()) / 1000));

function Countdown({ endsAt }: { endsAt: number }) {
  const t = useT();
  const [left, setLeft] = useState(() => secondsLeft(endsAt));
  useEffect(() => {
    const timer = setInterval(() => setLeft(secondsLeft(endsAt)), 250);
    return () => clearInterval(timer);
  }, [endsAt]);
  return <span aria-live="off">{t("device.capture.audio", { seconds: left })}</span>;
}

function Station({ node, state }: { node: PhoneNode; state: NodeState }) {
  const t = useT();
  const video = useRef<HTMLVideoElement>(null);
  const { preview, settings, motion, video: sending } = state;
  useEffect(() => {
    if (video.current) video.current.srcObject = (preview as MediaStream | null) ?? null;
  }, [preview]);

  const watching = !!preview;
  return (
    <section className={cn(card, "flex flex-col gap-3")} aria-label={t("device.mode.station")}>
      <div className="relative aspect-[4/3] w-full overflow-hidden rounded-xl bg-black">
        <video ref={video} autoPlay muted playsInline className={cn("h-full w-full object-cover", !watching && "hidden")} />
        <p
          role="status"
          className="absolute left-2 top-2 inline-flex max-w-[calc(100%-1rem)] items-center gap-2 rounded-full bg-black/70 px-3 py-1 text-xs font-semibold text-white"
        >
          <span aria-hidden className={cn("h-2.5 w-2.5 shrink-0 rounded-full", watching ? "animate-pulse bg-red-500" : "bg-neutral-400")} />
          {t(watching ? "device.station.watching" : "device.station.off")}
        </p>
        {motion && (
          <p className="absolute bottom-2 left-2 rounded-full bg-black/70 px-3 py-1 text-xs font-semibold text-white">
            {t("device.station.motion")}
          </p>
        )}
      </div>
      {sending !== "off" && (
        <div role="status" className="flex flex-wrap items-center gap-3 rounded-xl border border-primary/40 bg-primary/10 p-3">
          <p className="min-w-0 flex-1 text-sm font-semibold">{t(`device.station.video_${sending}`)}</p>
          <button type="button" className={cn(authOutlineBtnCls, "!w-auto px-4")} onClick={() => node.setVideoStopped(sending === "sending")}>
            {t(sending === "sending" ? "device.station.video_stop" : "device.station.video_resume")}
          </button>
        </div>
      )}
      {!settings.enabled[settings.stationCamera] && (
        <p className="text-sm text-muted-foreground">{t("device.station.enable")}</p>
      )}
      {typeof navigator !== "undefined" && !("wakeLock" in navigator) && (
        <p className="text-sm text-muted-foreground">{t("device.station.no_wakelock")}</p>
      )}
      <fieldset className="flex flex-col gap-3 rounded-xl border border-border/70 p-3">
        <legend className="px-1 text-sm font-semibold">{t("device.station.unattended")}</legend>
        <Switch
          id="station-camera-unattended"
          checked={settings.unattendedCamera !== false}
          onChange={(on) => node.setUnattended("camera", on)}
          label={t("device.station.pictures")}
          description={t("device.station.pictures_hint")}
        />
        <Switch
          id="station-mic-unattended"
          checked={settings.unattendedMic === true}
          onChange={(on) => node.setUnattended("mic", on)}
          label={t("device.station.listen")}
          description={t("device.station.listen_hint")}
        />
        <p className="text-xs text-muted-foreground">{t("device.station.unattended_note")}</p>
      </fieldset>
      <label className="flex flex-col gap-1 text-sm font-medium">
        {t("device.station.camera")}
        <select
          className="focus-ring min-h-12 rounded-xl border border-border/80 bg-background px-3 text-sm"
          value={settings.stationCamera}
          onChange={(e) => void node.setStationCamera(e.target.value as CameraId)}
        >
          <option value="camera-back">{t("device.child.camera-back")}</option>
          <option value="camera-front">{t("device.child.camera-front")}</option>
        </select>
      </label>
      <p className="text-xs text-muted-foreground">
        {t("device.station.other")} {t("device.station.privacy")}
      </p>
    </section>
  );
}

function Footer({ node, started }: { node: PhoneNode; started: boolean }) {
  const t = useT();
  const [confirming, setConfirming] = useState(false);
  return (
    <div className="flex flex-wrap items-center justify-center gap-2">
      {started && (
        <button type="button" className={authQuietBtnCls} onClick={() => node.stopLive()}>
          {t("device.stop")}
        </button>
      )}
      {confirming ? (
        <div className="flex w-full flex-col items-center gap-2">
          <p className="text-center text-sm">{t("device.forget_confirm")}</p>
          <div className="flex flex-wrap justify-center gap-2">
            <button type="button" className={cn(authQuietBtnCls, "text-destructive")} onClick={() => void node.unpair()}>
              {t("device.forget_yes")}
            </button>
            <button type="button" className={authQuietBtnCls} onClick={() => setConfirming(false)}>
              {t("device.cancel")}
            </button>
          </div>
        </div>
      ) : (
        <button type="button" className={authQuietBtnCls} onClick={() => setConfirming(true)}>
          {t("device.forget")}
        </button>
      )}
    </div>
  );
}
