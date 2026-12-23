/**
 * "Talk to the agent" on the phone: one spoken question and its answer.
 *
 * The state machine behind the hold-to-talk button (`components/device/TalkPanel`):
 * record → upload → start a turn → poll it → speak the answer. The answer is
 * heard either as sounds made by the server, played while the turn is still
 * polled, or in the phone's own voice. Framework-free and
 * with every effect injected (`TalkHost`), so it runs under `node --test`.
 *
 * Rules that shape it: the privacy pause cancels everything, a hidden page never
 * records or speaks (polling resumes when it comes back), and the answer stays on
 * screen as text even when the phone cannot say it.
 */

/** An agent this phone can ask. The speech engine belongs to the agent, so these differ between agents. */
export type TalkAgent = {
  slug: string;
  name: string;
  /** `device`: this phone turns the question into words itself and sends only those. */
  transcription?: "device" | "server";
  /** `false` when this agent cannot be spoken to now, `reason` saying why. */
  available?: boolean;
  reason?: string;
};

export type TalkInfo = {
  available: boolean;
  reason?: string;
  agents: TalkAgent[];
};

export type TalkTurn = {
  state: "transcribing" | "running" | "done" | "error";
  transcript?: string;
  text?: string;
  error?: { code?: string };
  /** Present only when the server makes the voice; append-only, in order. */
  speech?: SpeechItem[];
  speechState?: "pending" | "done" | "failed";
  /** When `failed`: the words that follow the last item. */
  speechRest?: string;
};

export type SpeechItem = { seq: number; mediaPath: string; text: string };

export type TalkPhase = "idle" | "listening" | "sending" | "transcribing" | "thinking" | "speaking";

/** i18n suffixes under `device.talk.error`. */
export type TalkError = "too_short" | "no_mic" | "interrupted" | "busy" | "rate" | "transcription" | "unavailable" | "recognition" | "engine_changed" | "failed";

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

export type TalkQuestion = { agent: string; conversationId?: string } & ({ mediaId: string } | { text: string });

export interface TalkHost {
  info(): Promise<TalkInfo>;
  /** Records until `stop` aborts (keeping the audio) or `cancel` does (dropping it). */
  record(stop: AbortSignal, cancel: AbortSignal): Promise<Blob>;
  /** The words of a question, recognised on the phone; same signals as `record`. */
  listen(stop: AbortSignal, cancel: AbortSignal, onText: (text: string) => void): Promise<string>;
  upload(audio: Blob, signal: AbortSignal): Promise<string>;
  start(body: TalkQuestion): Promise<{ turnId: string; conversationId: string }>;
  turn(turnId: string): Promise<TalkTurn>;
  stop(turnId: string): Promise<void>;
  say(text: string, signal: AbortSignal): Promise<void>;
  /** Fetches and plays one sound of the server. */
  play(mediaPath: string, signal: AbortSignal): Promise<void>;
  wait(ms: number, signal: AbortSignal): Promise<void>;
}

export const POLL_MS = 1000;
/** Faster while sounds are still being made: each wait is heard as a pause. */
export const SPEECH_POLL_MS = 400;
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
  // "unsupported": the phone's engine is chosen but it cannot recognise speech here.
  if (name === "RecognitionError" || code === "speech_engine_unsupported") return "recognition";
  if (code === "speech_engine_changed") return "engine_changed";
  // The Gateway understood no words: the same advice as for an empty recording.
  if (code === "no_speech") return "too_short";
  if (status === 429 || code === "rate_limited") return "rate";
  if (code.startsWith("transcription")) return "transcription";
  if (status === 403 || code === "talk_unavailable") return "unavailable";
  return "failed";
}

/** The agent with this slug, with why it cannot be asked (its own reason, else the one for all). */
export function talkAgent(info: TalkInfo | null, slug: string): (TalkAgent & { available: boolean }) | null {
  const agent = info?.agents.find((a) => a.slug === slug);
  if (!info || !agent) return null;
  const available = info.available && agent.available !== false;
  return { ...agent, available, reason: available ? undefined : (agent.reason ?? info.reason) };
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

/**
 * The server's sounds of one answer, heard in order. Once one of them fails the
 * phone's voice takes over for it and everything after, so that each sentence
 * is said exactly once.
 */
class Playback {
  private items: SpeechItem[] = [];
  private rest = "";
  private closed = false;
  private wake: (() => void) | null = null;

  /** `items` is the whole list so far: only what is new is added. */
  feed(items: SpeechItem[]) {
    this.items.push(...items.slice(this.items.length));
    this.wake?.();
  }

  /** No more sounds will come; `rest` is said after them. */
  close(rest: string) {
    this.rest = rest;
    this.closed = true;
    this.wake?.();
  }

  get heard(): string {
    return this.items.map((item) => item.text).join(" ");
  }

  get empty(): boolean {
    return this.items.length === 0 && !this.rest;
  }

  async run(host: TalkHost, signal: AbortSignal): Promise<void> {
    const say = (text: string) => host.say(text, signal).catch(() => {});
    let next = 0;
    let ownVoice = false;
    while (!signal.aborted) {
      const item = this.items[next];
      if (item) {
        next++;
        if (!ownVoice) {
          try {
            await host.play(item.mediaPath, signal);
            continue;
          } catch {
            if (signal.aborted) return;
            ownVoice = true;
          }
        }
        await say(item.text);
        continue;
      }
      if (this.closed) {
        if (this.rest) await say(this.rest);
        return;
      }
      await new Promise<void>((resolve) => {
        this.wake = resolve;
        signal.addEventListener("abort", () => resolve(), { once: true });
      });
    }
  }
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
      const first = info.agents.find((a) => a.available !== false) ?? info.agents[0];
      this.update({ info, agent: known ? this.state.agent : (first?.slug ?? "") });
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
    if (!agent || talkAgent(this.state.info, agent)?.available === false) return;
    if (phase !== "idle" && phase !== "speaking") return;
    this.speaking?.abort();
    this.speaking = null;
    // An answer still being made is dropped: the Gateway takes one question at a time.
    this.waiting?.abort();
    if (this.turnId) void this.host.stop(this.turnId).catch(() => {});
    this.turnId = null;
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
      const question = await this.hear(generation, agent, recording);
      if (!question) return;
      const conversationId = this.conversations.get(agent);
      const started = await this.host.start({ agent, ...question, ...(conversationId ? { conversationId } : {}) });
      // Stopped while the request was on its way: the Gateway still started the turn.
      if (stale()) return void this.host.stop(started.turnId).catch(() => {});
      this.turnId = started.turnId;
      this.conversations.set(agent, started.conversationId);
      this.update({ phase: "mediaId" in question ? "transcribing" : "thinking" });

      const playback = new Playback();
      let playing: Promise<void> | null = null;
      /** Starts the server's sounds as soon as there is one and the page is in front. */
      const listen = () => {
        if (playing || playback.empty || !this.visible) return;
        this.speaking = new AbortController();
        this.update({ phase: "speaking" });
        playing = playback.run(this.host, this.speaking.signal);
      };
      const turn = await this.follow(started.turnId, generation, playback, listen);
      if (!turn || stale()) return;
      this.turnId = null;
      if (turn.state === "error") {
        const error = talkError({ code: turn.error?.code });
        return this.update({ phase: "idle", error });
      }
      await this.shown();
      if (stale()) return;
      const answer = plainText(turn.text ?? "");
      // No speech fields: the server has no voice for this phone, so it speaks the text itself.
      if (turn.speechState === undefined && !playing) return await this.speak(answer, generation);
      this.update({ answer });
      playback.close(turn.speechState === "failed" ? (turn.speechRest ?? "") : "");
      listen();
      await playing;
      if (!stale()) this.update({ phase: "idle" });
    } catch (error) {
      if (stale()) return;
      this.speaking?.abort();
      this.recording = null;
      this.turnId = null;
      this.update({ phase: "idle", error: talkError(error) });
      // Access may have been taken away: the list of agents says so.
      void this.refresh();
    }
  }

  /**
   * Takes the question in the form the Gateway asks for: words recognised here,
   * or a recording it transcribes. `null` when there is nothing to send.
   */
  private async hear(
    generation: number,
    agent: string,
    recording: { stop: AbortController; cancel: AbortController },
  ): Promise<{ mediaId: string } | { text: string } | null> {
    const stale = () => generation !== this.generation;
    const { stop, cancel } = recording;
    if (talkAgent(this.state.info, agent)?.transcription === "device") {
      const words = await this.host.listen(stop.signal, cancel.signal, (transcript) => {
        if (!stale()) this.update({ transcript });
      });
      if (stale()) return null;
      this.recording = null;
      const text = words.trim();
      if (!text) {
        this.update({ phase: "idle", error: "too_short" });
        return null;
      }
      this.update({ phase: "thinking", transcript: text });
      return { text };
    }
    const audio = await this.host.record(stop.signal, cancel.signal);
    if (stale()) return null;
    this.recording = null;
    if (audio.size < MIN_AUDIO_BYTES) {
      this.update({ phase: "idle", error: "too_short" });
      return null;
    }
    this.update({ phase: "sending" });
    const mediaId = await this.host.upload(audio, cancel.signal);
    if (stale()) return null;
    return { mediaId };
  }

  /** Polls until the turn and its sounds are complete; `null` if it was stopped meanwhile. */
  private async follow(
    turnId: string,
    generation: number,
    playback: Playback,
    listen: () => void,
  ): Promise<TalkTurn | null> {
    let failures = 0;
    /** The finished answer, while only its sounds are still awaited. */
    let answered: TalkTurn | null = null;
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
        if ((status >= 400 && status < 500 && status !== 429) || ++failures >= POLL_PATIENCE) {
          // The answer is here and only sounds were missing: end with what there is.
          if (answered) return { ...answered, speechState: "done" };
          throw error;
        }
        await this.pause(generation);
        continue;
      }
      if (generation !== this.generation) return null;
      if (turn.transcript !== undefined) this.update({ transcript: turn.transcript });
      if (turn.state === "error") return turn;
      if (turn.speech?.length) {
        playback.feed(turn.speech);
        if (turn.state !== "done") this.update({ answer: playback.heard });
        listen();
      }
      if (turn.state === "done") {
        if (turn.speechState !== "pending") return turn;
        answered = turn;
        this.update({ answer: plainText(turn.text ?? "") });
      } else if (this.state.phase !== "speaking") {
        this.update({ phase: turn.state === "running" ? "thinking" : "transcribing" });
      }
      await this.pause(generation, turn.speechState === "pending" ? SPEECH_POLL_MS : POLL_MS);
    }
  }

  private async pause(generation: number, ms = POLL_MS): Promise<void> {
    if (generation !== this.generation) return;
    this.waiting = new AbortController();
    await this.host.wait(ms, this.waiting.signal).catch(() => {});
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
