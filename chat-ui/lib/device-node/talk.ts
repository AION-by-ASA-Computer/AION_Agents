/**
 * "Talk to the agent" on the phone: one spoken question and its answer.
 *
 * The state machine behind the hold-to-talk button (`components/device/TalkPanel`):
 * record → upload → start a turn → poll it → speak the answer. Framework-free and
 * with every effect injected (`TalkHost`), so it runs under `node --test`.
 *
 * Rules that shape it: the privacy pause cancels everything, a hidden page never
 * records or speaks (polling resumes when it comes back), and the answer stays on
 * screen as text even when the phone cannot say it.
 */

export type TalkAgent = { slug: string; name: string };

export type TalkInfo = { available: boolean; reason?: string; agents: TalkAgent[] };

export type TalkTurn = {
  state: "transcribing" | "running" | "done" | "error";
  transcript?: string;
  text?: string;
  error?: { code?: string };
};

export type TalkPhase = "idle" | "listening" | "sending" | "transcribing" | "thinking" | "speaking";

/** i18n suffixes under `device.talk.error`. */
export type TalkError = "too_short" | "no_mic" | "interrupted" | "busy" | "rate" | "transcription" | "unavailable" | "failed";

export type TalkState = {
  info: TalkInfo | null;
  /** Slug of the agent the next question goes to. */
  agent: string;
  phase: TalkPhase;
  /** What the Gateway understood, then what the agent answered. */
  transcript: string;
  answer: string;
  error: TalkError | null;
};

export interface TalkHost {
  info(): Promise<TalkInfo>;
  /** Records until `stop` aborts (keeping the audio) or `cancel` does (dropping it). */
  record(stop: AbortSignal, cancel: AbortSignal): Promise<Blob>;
  upload(audio: Blob, signal: AbortSignal): Promise<string>;
  start(body: { agent: string; mediaId: string; conversationId?: string }): Promise<{ turnId: string; conversationId: string }>;
  turn(turnId: string): Promise<TalkTurn>;
  stop(turnId: string): Promise<void>;
  say(text: string, signal: AbortSignal): Promise<void>;
  wait(ms: number, signal: AbortSignal): Promise<void>;
}

export const POLL_MS = 1000;
/** Consecutive failed polls before giving up (a phone changes network often). */
const POLL_PATIENCE = 8;
/** WAV header plus 0.3 s of 16 kHz mono PCM: anything shorter holds no words. */
export const MIN_AUDIO_BYTES = 44 + 9600;

/** Maps a refusal of the Gateway or of the browser to the message to show. */
export function talkError(error: unknown): TalkError {
  // Gateway refusals carry `code`, the Node's own (`AdlError`) carry `adlCode`.
  const e = (error ?? {}) as { code?: unknown; adlCode?: string; status?: number; name?: string };
  const { status = 0, name = "" } = e;
  const code = e.adlCode ?? (typeof e.code === "string" ? e.code : "");
  if (name === "NotAllowedError" || name === "NotFoundError" || code === "permission_denied") return "no_mic";
  if (code === "not_in_foreground" || code === "privacy_mode") return "interrupted";
  if (code === "capability_busy") return "busy";
  // The Gateway understood no words: the same advice as for an empty recording.
  if (code === "no_speech") return "too_short";
  if (status === 429 || code === "rate_limited") return "rate";
  if (code.startsWith("transcription")) return "transcription";
  if (status === 403 || code === "talk_unavailable") return "unavailable";
  return "failed";
}

/** An answer may carry some markdown: a phone shows and reads it as plain words. */
export function plainText(answer: string): string {
  return answer
    .replace(/^```.*$/gm, "")
    .replace(/^#{1,6}\s+/gm, "")
    .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
    .replace(/(\*\*|__|`)(.+?)\1/g, "$2")
    .replace(/(^|[^*\w])\*([^*\s][^*\n]*?)\*(?![*\w])/g, "$1$2")
    .trim();
}

export class TalkSession {
  private host: TalkHost;
  private listeners = new Set<() => void>();
  private state: TalkState = { info: null, agent: "", phase: "idle", transcript: "", answer: "", error: null };
  /** One conversation per agent, so a follow-up question keeps its context. */
  private conversations = new Map<string, string>();
  /** Bumped by every new question and every stop: older runs then stay silent. */
  private generation = 0;
  private recording: { stop: AbortController; cancel: AbortController } | null = null;
  private speaking: AbortController | null = null;
  private waiting: AbortController | null = null;
  private turnId: string | null = null;
  private visible = true;
  private onVisible: (() => void) | null = null;

  constructor(host: TalkHost) {
    this.host = host;
  }

  getState = (): TalkState => this.state;

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => void this.listeners.delete(listener);
  };

  private update(patch: Partial<TalkState>) {
    this.state = { ...this.state, ...patch };
    this.listeners.forEach((listener) => listener());
  }

  /** Who can be talked to. A failure keeps what was known: the network may be back soon. */
  async refresh(): Promise<void> {
    try {
      const info = await this.host.info();
      const known = info.agents.some((a) => a.slug === this.state.agent);
      this.update({ info, agent: known ? this.state.agent : (info.agents[0]?.slug ?? "") });
    } catch {
      /* keep the last answer */
    }
  }

  selectAgent(agent: string): void {
    if (agent === this.state.agent) return;
    this.update({ agent, transcript: "", answer: "", error: null });
  }

  /** Starts listening. Also interrupts an answer that is being read aloud. */
  begin(): void {
    const { phase, agent } = this.state;
    if (!agent || (phase !== "idle" && phase !== "speaking")) return;
    this.speaking?.abort();
    const generation = ++this.generation;
    this.recording = { stop: new AbortController(), cancel: new AbortController() };
    this.update({ phase: "listening", transcript: "", answer: "", error: null });
    void this.run(generation, agent, this.recording);
  }

  /** The person finished speaking: keep the audio and send it. */
  finish(): void {
    this.recording?.stop.abort();
  }

  /** Stop button and privacy pause: drops the question and silences the answer. */
  stop(): void {
    this.generation++;
    this.recording?.cancel.abort();
    this.speaking?.abort();
    this.waiting?.abort();
    this.onVisible?.();
    if (this.turnId) void this.host.stop(this.turnId).catch(() => {});
    this.turnId = null;
    this.recording = null;
    this.update({ phase: "idle", error: null });
  }

  setVisible(visible: boolean): void {
    if (visible === this.visible) return;
    this.visible = visible;
    if (visible) return this.onVisible?.();
    if (this.state.phase === "listening") {
      // The browser takes the microphone away anyway: say so instead of sending half a question.
      this.generation++;
      this.recording?.cancel.abort();
      this.recording = null;
      this.update({ phase: "idle", error: "interrupted" });
    } else {
      this.speaking?.abort();
    }
  }

  private shown(): Promise<void> {
    if (this.visible) return Promise.resolve();
    return new Promise((resolve) => {
      this.onVisible = () => {
        this.onVisible = null;
        resolve();
      };
    });
  }

  private async run(generation: number, agent: string, recording: { stop: AbortController; cancel: AbortController }) {
    const stale = () => generation !== this.generation;
    try {
      const audio = await this.host.record(recording.stop.signal, recording.cancel.signal);
      if (stale()) return;
      this.recording = null;
      if (audio.size < MIN_AUDIO_BYTES) return this.update({ phase: "idle", error: "too_short" });

      this.update({ phase: "sending" });
      const mediaId = await this.host.upload(audio, recording.cancel.signal);
      if (stale()) return;
      const conversationId = this.conversations.get(agent);
      const started = await this.host.start({ agent, mediaId, ...(conversationId ? { conversationId } : {}) });
      // Stopped while the request was on its way: the Gateway still started the turn.
      if (stale()) return void this.host.stop(started.turnId).catch(() => {});
      this.turnId = started.turnId;
      this.conversations.set(agent, started.conversationId);
      this.update({ phase: "transcribing" });

      const turn = await this.follow(started.turnId, generation);
      if (!turn || stale()) return;
      this.turnId = null;
      if (turn.state === "error") {
        const error = talkError({ code: turn.error?.code });
        return this.update({ phase: "idle", error });
      }
      await this.shown();
      if (stale()) return;
      await this.speak(plainText(turn.text ?? ""), generation);
    } catch (error) {
      if (stale()) return;
      this.recording = null;
      this.turnId = null;
      this.update({ phase: "idle", error: talkError(error) });
      // Access may have been taken away: the list of agents says so.
      void this.refresh();
    }
  }

  /** Polls until the turn ends; `null` if it was stopped meanwhile. */
  private async follow(turnId: string, generation: number): Promise<TalkTurn | null> {
    let failures = 0;
    for (;;) {
      await this.shown();
      if (generation !== this.generation) return null;
      let turn: TalkTurn;
      try {
        turn = await this.host.turn(turnId);
        failures = 0;
      } catch (error) {
        const status = (error as { status?: number }).status ?? 0;
        // A refusal is final; a network or server hiccup is retried.
        if ((status >= 400 && status < 500 && status !== 429) || ++failures >= POLL_PATIENCE) throw error;
        await this.pause(generation);
        continue;
      }
      if (generation !== this.generation) return null;
      if (turn.transcript !== undefined) this.update({ transcript: turn.transcript });
      if (turn.state === "done" || turn.state === "error") return turn;
      this.update({ phase: turn.state === "running" ? "thinking" : "transcribing" });
      await this.pause(generation);
    }
  }

  private async pause(generation: number): Promise<void> {
    if (generation !== this.generation) return;
    this.waiting = new AbortController();
    await this.host.wait(POLL_MS, this.waiting.signal).catch(() => {});
  }

  private async speak(answer: string, generation: number) {
    this.speaking = new AbortController();
    this.update({ phase: "speaking", answer });
    try {
      if (answer) await this.host.say(answer, this.speaking.signal);
    } catch {
      // No voice on this phone, or interrupted: the text is on screen.
    }
    if (generation === this.generation) this.update({ phase: "idle" });
  }
}
