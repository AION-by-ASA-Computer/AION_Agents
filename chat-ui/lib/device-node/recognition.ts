/**
 * The browser's own speech recognition (`webkitSpeechRecognition`), used when a
 * microphone's engine is "the device's own": the phone sends text, never sound.
 * The browser may send the voice to its maker.
 *
 * The API being there proves nothing: in some embedded views it never starts,
 * so every listening begins with a short wait for `start`.
 */

export type RecognitionResult = { isFinal: boolean; 0: { transcript: string } };

/** The parts of `SpeechRecognition` used here. */
export interface Recognition {
  continuous: boolean;
  interimResults: boolean;
  lang: string;
  onstart: (() => void) | null;
  onresult: ((event: { results: ArrayLike<RecognitionResult> }) => void) | null;
  onerror: ((event: { error: string }) => void) | null;
  onend: (() => void) | null;
  start(): void;
  stop(): void;
  abort(): void;
}

export type ListenOptions = {
  seconds: number;
  language?: string;
  /** Dropping the listening: nothing of it is returned. */
  signal: AbortSignal;
  /** Ending it early and keeping what was understood. */
  stop?: AbortSignal;
  /** Called once the browser is really listening. */
  onStart?: () => void;
  /** Everything understood so far, while the person speaks. */
  onText?: (text: string) => void;
};

const START_TIMEOUT_MS = 4_000;
/** Time the browser gets to hand over the last words after `stop`. */
const END_TIMEOUT_MS = 3_000;

/** `unavailable`: it cannot listen here at all; `failed`: this time it did not work. */
export class RecognitionError extends Error {
  readonly reason: "unavailable" | "failed";
  constructor(reason: "unavailable" | "failed", message: string) {
    super(message);
    this.name = "RecognitionError";
    this.reason = reason;
  }
}

const join = (parts: string[]) =>
  parts
    .map((part) => part.trim())
    .filter(Boolean)
    .join(" ");

/**
 * Listens for at most `seconds` and returns the words. Browsers end a listening
 * after a pause, so a new one is started until the time is up or `stop` aborts.
 */
export function listen(create: () => Recognition, options: ListenOptions): Promise<string> {
  const { signal, stop, seconds, language, onStart, onText } = options;
  return new Promise((resolve, reject) => {
    signal.throwIfAborted();
    /** Words of the listenings already ended. */
    const done: string[] = [];
    let current = "";
    let recognition: Recognition | null = null;
    let started = false;
    let ending = false;
    let timer: ReturnType<typeof setTimeout>;

    const release = () => {
      if (!recognition) return;
      recognition.onstart = recognition.onresult = recognition.onerror = recognition.onend = null;
      recognition = null;
    };
    const finish = (error?: unknown) => {
      clearTimeout(timer);
      clearTimeout(deadline);
      signal.removeEventListener("abort", drop);
      stop?.removeEventListener("abort", end);
      const active = recognition;
      release();
      try {
        active?.abort();
      } catch {
        /* already ended */
      }
      if (error) reject(error);
      else resolve(join([...done, current]));
    };
    const drop = () => finish(signal.reason);
    const end = () => {
      if (ending) return;
      ending = true;
      // Before `start` there is nothing to collect.
      if (!started) return finish();
      recognition?.stop();
      clearTimeout(timer);
      timer = setTimeout(() => finish(), END_TIMEOUT_MS);
    };

    const begin = () => {
      started = false;
      current = "";
      const next = create();
      recognition = next;
      next.continuous = true;
      next.interimResults = true;
      if (language) next.lang = language;
      next.onstart = () => {
        started = true;
        clearTimeout(timer);
        onStart?.();
      };
      next.onresult = (event) => {
        current = join(Array.from(event.results, (result) => result[0].transcript));
        onText?.(join([...done, current]));
      };
      next.onerror = ({ error }) => {
        // Silence is an empty text, and `aborted` is our own doing.
        if (error === "no-speech" || error === "aborted") return;
        if (error === "not-allowed") return finish(new DOMException("recognition refused", "NotAllowedError"));
        const reason = error === "service-not-allowed" || error === "language-not-supported" ? "unavailable" : "failed";
        finish(new RecognitionError(reason, `speech recognition: ${error}`));
      };
      next.onend = () => {
        if (ending || !started) return finish(started || ending ? undefined : new RecognitionError("unavailable", "never started"));
        done.push(current);
        release();
        begin();
      };
      clearTimeout(timer);
      timer = setTimeout(
        () => finish(new RecognitionError("unavailable", "speech recognition did not start")),
        START_TIMEOUT_MS,
      );
      try {
        next.start();
      } catch {
        finish(new RecognitionError("unavailable", "speech recognition cannot start"));
      }
    };

    const deadline = setTimeout(end, seconds * 1000);
    signal.addEventListener("abort", drop, { once: true });
    stop?.addEventListener("abort", end, { once: true });
    begin();
    // The person may have let go already.
    if (stop?.aborted) end();
  });
}
