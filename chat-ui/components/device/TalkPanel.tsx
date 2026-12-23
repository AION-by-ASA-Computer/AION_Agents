"use client";

/**
 * "Talk to the agent" on /device: a large button to hold while speaking (or tap
 * to start and tap again to stop), the progress of the question and its answer,
 * read aloud and shown as text. The logic is `lib/device-node/talk.ts`.
 *
 * Shown only when the Gateway says this phone's microphone is connected to an
 * agent the owner may use; otherwise nothing, or the reason listening is off.
 */

import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { Loader2, Mic, Square, Volume2 } from "lucide-react";

import { authOutlineBtnCls } from "@/components/auth/AuthShell";
import { cn } from "@/lib/cn";
import type { NodeState, PhoneNode } from "@/lib/device-node/runtime";
import { TalkSession, talkAgent, type TalkState } from "@/lib/device-node/talk";
import { useT } from "@/lib/i18n/use-t";

/** A press shorter than this is a tap: the recording goes on until the next tap. */
const TAP_MS = 500;
const REFRESH_MS = 15_000;

/** One session per node, so a question survives moving between the device pages. */
const sessions = new WeakMap<PhoneNode, TalkSession>();

function sessionFor(node: PhoneNode): TalkSession {
  let session = sessions.get(node);
  if (!session) sessions.set(node, (session = new TalkSession(node.talkHost())));
  return session;
}

/** The session, kept in step with the page, the privacy pause and the link. */
export function useTalk(node: PhoneNode, state: NodeState): { talk: TalkSession; view: TalkState } {
  const talk = sessionFor(node);
  const view = useSyncExternalStore(talk.subscribe, talk.getState, talk.getState);
  const { paused } = state.settings;

  useEffect(() => {
    if (paused) talk.stop();
  }, [talk, paused]);

  // The list changes on the person's computer (connect, disconnect), so it is asked again.
  useEffect(() => {
    const refresh = () => {
      talk.setVisible(document.visibilityState === "visible");
      if (document.visibilityState === "visible") void talk.refresh();
    };
    refresh();
    const timer = setInterval(() => {
      if (document.visibilityState === "visible") void talk.refresh();
    }, REFRESH_MS);
    document.addEventListener("visibilitychange", refresh);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", refresh);
    };
  }, [talk, state.link]);

  return { talk, view };
}

export function TalkPanel({ node, state, talk, view }: { node: PhoneNode; state: NodeState; talk: TalkSession; view: TalkState }) {
  const t = useT();
  const { info, phase, error } = view;
  /** When the current press started the recording; `null` for a press that ends one. */
  const pressed = useRef<number | null>(null);
  const [holding, setHolding] = useState(false);

  const agent = talkAgent(info, view.agent);
  // Only a missing way to understand speech is worth explaining; other refusals hide the panel.
  const blocked =
    agent?.reason === "speech_engine_unsupported" || info?.reason === "speech_engine_unsupported"
      ? "device.talk.error.recognition"
      : agent?.reason === "transcription_unavailable" || info?.reason === "transcription_unavailable"
        ? "device.talk.error.transcription"
        : null;
  if (!agent || (!agent.available && !blocked)) {
    if (blocked) {
      return (
        <p role="status" className="rounded-2xl border border-border/70 bg-card p-4 text-sm text-muted-foreground">
          {t(blocked)}
        </p>
      );
    }
    // Disconnected while the page was open: the panel goes, the reason stays.
    return error === "unavailable" ? (
      <p role="alert" className="rounded-2xl border border-warning/60 bg-warning/10 p-4 text-center text-sm">
        {t("device.talk.error.unavailable")}
      </p>
    ) : null;
  }

  const listening = phase === "listening";
  const working = phase === "sending" || phase === "transcribing" || phase === "thinking";
  const disabled = state.settings.paused || working || !agent.available;

  /** Safari only lets a page speak after a tap, so every tap on the button says so. */
  const gesture = () => node.unlockSpeech();

  const begin = () => {
    gesture();
    // The first question also brings the phone online, so the agent can use it while answering.
    if (!state.started) void node.start();
    talk.begin();
  };

  const press = (event: React.PointerEvent<HTMLButtonElement>) => {
    if (disabled || !event.isPrimary || event.button !== 0) return;
    if (listening) {
      pressed.current = null;
      talk.finish();
      return;
    }
    event.currentTarget.setPointerCapture(event.pointerId);
    pressed.current = Date.now();
    setHolding(true);
    begin();
  };

  const release = () => {
    setHolding(false);
    gesture();
    if (pressed.current !== null && Date.now() - pressed.current >= TAP_MS) talk.finish();
    pressed.current = null;
  };

  return (
    <section className="flex flex-col items-center gap-3 rounded-2xl border border-border/70 bg-card p-4" aria-label={t("device.talk.title")}>
      {info!.agents.length > 1 ? (
        <label className="flex w-full flex-col gap-1 text-sm font-medium">
          {t("device.talk.agent")}
          <select
            className="focus-ring min-h-12 rounded-xl border border-border/80 bg-background px-3 text-sm"
            value={view.agent}
            disabled={phase !== "idle"}
            onChange={(e) => talk.selectAgent(e.target.value)}
          >
            {info!.agents.map((option) => (
              <option key={option.slug} value={option.slug}>
                {option.name}
              </option>
            ))}
          </select>
        </label>
      ) : (
        <h2 className="break-words text-center text-base font-semibold">{agent.name}</h2>
      )}

      {blocked && (
        <p role="status" className="text-center text-sm text-muted-foreground">
          {t(blocked)}
        </p>
      )}

      <button
        type="button"
        aria-pressed={listening}
        aria-describedby="talk-status"
        disabled={disabled}
        onPointerDown={press}
        onPointerUp={release}
        onPointerCancel={release}
        // Keyboard and assistive technology activate without a pointer press.
        onClick={(event) => {
          if (event.detail !== 0 || disabled) return;
          if (listening) talk.finish();
          else begin();
        }}
        onContextMenu={(event) => event.preventDefault()}
        className={cn(
          "focus-ring flex h-40 w-40 touch-none select-none flex-col items-center justify-center gap-2 rounded-full px-3 text-center text-sm font-semibold [-webkit-touch-callout:none] disabled:opacity-60",
          listening ? "bg-destructive text-destructive-foreground" : "bg-primary text-primary-foreground",
        )}
      >
        {working ? (
          <Loader2 className="h-10 w-10 animate-spin" aria-hidden />
        ) : phase === "speaking" ? (
          <Volume2 className="h-10 w-10" aria-hidden />
        ) : (
          <Mic className="h-10 w-10" aria-hidden />
        )}
        <span>{t(listening ? (holding ? "device.talk.release" : "device.talk.tap_to_send") : "device.talk.hold")}</span>
      </button>

      <p id="talk-status" role="status" className="min-h-5 text-center text-sm text-muted-foreground">
        {state.settings.paused ? t("device.talk.paused") : phase === "idle" ? "" : t(`device.talk.phase.${phase}`)}
      </p>

      {agent.transcription === "device" && (
        <p className="text-center text-xs text-muted-foreground">{t("device.talk.own_engine")}</p>
      )}

      {/* The page cannot tell whether the phone is silenced, so it says where to look. */}
      {phase === "speaking" && <p className="text-center text-xs text-muted-foreground">{t("device.voice.silent")}</p>}

      {phase !== "idle" && (
        <button type="button" className={cn(authOutlineBtnCls, "h-12 px-5")} onClick={() => talk.stop()}>
          <Square className="h-4 w-4" aria-hidden />
          {t("device.talk.stop")}
        </button>
      )}

      {error && (
        <p role="alert" className="w-full rounded-xl border border-warning/60 bg-warning/10 p-3 text-center text-sm">
          {t(`device.talk.error.${error}`)}
        </p>
      )}

      {(view.transcript || view.answer) && (
        <div className="flex w-full flex-col gap-3 text-sm" aria-live="polite">
          {view.transcript && (
            <p>
              <span className="block text-xs font-semibold text-muted-foreground">{t("device.talk.you")}</span>
              <span className="whitespace-pre-wrap break-words">{view.transcript}</span>
            </p>
          )}
          {view.answer && (
            <p>
              <span className="block text-xs font-semibold text-muted-foreground">{t("device.talk.reply")}</span>
              <span className="whitespace-pre-wrap break-words text-base">{view.answer}</span>
            </p>
          )}
        </div>
      )}
    </section>
  );
}
