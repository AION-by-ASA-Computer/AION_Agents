/**
 * "Listen" on a chat message: asks the server to voice one saved message and
 * plays the pieces it returns, in order. Used through `useListen` by the chat
 * workspace. Framework-free, with the API and the audio output injected, so it
 * runs under `node --test`.
 *
 * The server is given a message id only, never text: what may be read aloud,
 * and by whom, is decided there.
 */

/** A refusal of the server or of the network; `status` 0 means it never answered. */
export class SpeechError extends Error {
  status: number;
  code: string;
  constructor(status: number, code = "") {
    super(code || `speech_${status}`);
    this.name = "SpeechError";
    this.status = status;
    this.code = code;
  }
}

type FetchLike = (url: string, init?: RequestInit) => Promise<Response>;

export function createSpeechApi(base: string, headers: Record<string, string>, fetchImpl?: FetchLike) {
  const call = async (path: string, init: RequestInit = {}): Promise<Response> => {
    let response: Response;
    try {
      response = await (fetchImpl ?? fetch)(`${base}/v1/speech${path}`, { ...init, headers });
    } catch (error) {
      if (init.signal?.aborted) throw error;
      throw new SpeechError(0);
    }
    if (!response.ok) {
      const body = (await response.json().catch(() => null)) as { detail?: { code?: string } } | null;
      throw new SpeechError(response.status, body?.detail?.code);
    }
    return response;
  };
  const message = (id: string) => `/messages/${encodeURIComponent(id)}`;
  return {
    /** Whether the server can voice messages at all; any failure counts as "no". */
    available: async (): Promise<boolean> => {
      try {
        return ((await (await call("")).json()) as { available?: unknown }).available === true;
      } catch {
        return false;
      }
    },
    /** Prepares a message and says in how many pieces it will be heard. */
    prepare: async (id: string, signal: AbortSignal): Promise<number> => {
      const body = (await (await call(message(id), { method: "POST", signal })).json()) as { pieces?: unknown };
      return Number(body.pieces) || 0;
    },
    piece: async (id: string, index: number, signal: AbortSignal): Promise<Blob> =>
      (await call(`${message(id)}/${index}`, { signal })).blob(),
  };
}

export type SpeechApi = Pick<ReturnType<typeof createSpeechApi>, "prepare" | "piece">;

export interface SpeechOutput {
  /** Must be called inside the tap itself: iPhone Safari only then lets the page make sound later. */
  unlock(): void;
  /** Resolves when the sound has been heard; rejects on failure or abort. */
  play(sound: Blob, signal: AbortSignal): Promise<void>;
}

/** `empty`: nothing in the message can be read; `rate`: try again shortly. */
export type ListenFailure = "empty" | "rate" | "failed";

export type ListenState = {
  /** The message being read, or the one that just failed. */
  id: string | null;
  phase: "idle" | "loading" | "playing";
  failure: ListenFailure | null;
};

const IDLE: ListenState = { id: null, phase: "idle", failure: null };

export class MessageSpeaker {
  private api: SpeechApi;
  private output: SpeechOutput;
  private state = IDLE;
  private listeners = new Set<() => void>();
  private current: AbortController | null = null;

  constructor(api: SpeechApi, output: SpeechOutput) {
    this.api = api;
    this.output = output;
  }

  getState = (): ListenState => this.state;

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => void this.listeners.delete(listener);
  };

  private set(state: ListenState) {
    this.state = state;
    this.listeners.forEach((listener) => listener());
  }

  /** The button of a message: starts it, or stops it if it is the one being read. */
  toggle(id: string): void {
    const again = this.state.id === id && this.state.phase !== "idle";
    this.stop();
    if (again) return;
    this.output.unlock();
    this.current = new AbortController();
    void this.run(id, this.current.signal);
  }

  stop(): void {
    this.current?.abort();
    this.current = null;
    if (this.state !== IDLE) this.set(IDLE);
  }

  private async run(id: string, signal: AbortSignal): Promise<void> {
    const fail = (failure: ListenFailure) => this.set({ id, phase: "idle", failure });
    this.set({ id, phase: "loading", failure: null });
    try {
      const pieces = await this.api.prepare(id, signal);
      if (signal.aborted) return;
      if (!pieces) return fail("empty");
      const fetchPiece = (index: number) => {
        if (index >= pieces) return null;
        const sound = this.api.piece(id, index, signal);
        // Asked ahead of time: its failure is handled when its turn comes.
        sound.catch(() => {});
        return sound;
      };
      let next = fetchPiece(0);
      for (let index = 0; next; index++) {
        const sound = await next;
        if (signal.aborted) return;
        // The following piece is fetched while this one is heard, to avoid gaps.
        next = fetchPiece(index + 1);
        this.set({ id, phase: "playing", failure: null });
        await this.output.play(sound, signal);
        if (signal.aborted) return;
      }
      this.set(IDLE);
    } catch (error) {
      if (signal.aborted) return;
      const later = error instanceof SpeechError && (error.status === 429 || error.code === "speech_busy");
      fail(later ? "rate" : "failed");
    }
  }
}
