/**
 * The timing of `camera.burst`: `count` pictures spread evenly over `seconds`,
 * the first at once and the last at the end, uploaded a few at a time while the
 * next ones are taken. It takes its camera, clock and upload from the caller, so
 * it runs under `node --test`. Used by `runtime.ts`.
 *
 * Two ways to end early, which are not the same: `stop` (the person, a hidden
 * page) keeps what was taken and sends it; `cancel` (Stop in chat, privacy
 * pause, lost connection) throws, and nothing more is uploaded.
 */

/** Uploads running at once; the others wait in memory (at most `count` pictures). */
export const PARALLEL_UPLOADS = 2;

export type BurstOptions<Shot, Sent> = {
  seconds: number;
  count: number;
  grab(): Promise<Shot>;
  upload(shot: Shot): Promise<Sent>;
  stop: AbortSignal;
  cancel: AbortSignal;
  now?: () => number;
  sleep?: (ms: number, signals: AbortSignal[]) => Promise<void>;
};

export type BurstResult<Sent> = {
  frames: { sent: Sent; offsetMs: number }[];
  /** How long was really watched. */
  seconds: number;
  /** Why it is shorter than asked: stopped, or the camera gave no more pictures. */
  ended: "complete" | "stopped" | "lost";
};

/** Waits `ms`, or until one of the signals aborts. */
function pause(ms: number, signals: AbortSignal[]): Promise<void> {
  return new Promise((resolve) => {
    const done = () => {
      clearTimeout(timer);
      signals.forEach((signal) => signal.removeEventListener("abort", done));
      resolve();
    };
    const timer = setTimeout(done, ms);
    if (signals.some((signal) => signal.aborted)) done();
    else signals.forEach((signal) => signal.addEventListener("abort", done, { once: true }));
  });
}

export async function runBurst<Shot, Sent>(options: BurstOptions<Shot, Sent>): Promise<BurstResult<Sent>> {
  const { seconds, count, stop, cancel } = options;
  const now = options.now ?? (() => performance.now());
  const sleep = options.sleep ?? pause;
  const interval = (seconds * 1000) / (count - 1);

  const uploads: Promise<{ sent: Sent; offsetMs: number }>[] = [];
  const running = new Set<Promise<unknown>>();
  let failure: { error: unknown } | null = null;
  const queue = (shot: Shot, offsetMs: number) => {
    const wait = async (): Promise<{ sent: Sent; offsetMs: number }> => {
      while (running.size >= PARALLEL_UPLOADS) await Promise.race(running).catch(() => {});
      cancel.throwIfAborted();
      if (failure) throw failure.error;
      const sending = options.upload(shot);
      running.add(sending);
      try {
        return { sent: await sending, offsetMs };
      } catch (error) {
        failure ??= { error };
        throw error;
      } finally {
        running.delete(sending);
      }
    };
    const upload = wait();
    // Looked at below; until then a rejection must not count as unhandled.
    upload.catch(() => {});
    uploads.push(upload);
  };

  const start = now();
  let ended: BurstResult<Sent>["ended"] = "complete";
  let last = 0;
  for (let i = 0; i < count && !failure; i++) {
    // Each picture is timed from the start, so that delays do not add up.
    if (i > 0) await sleep(Math.max(0, start + i * interval - now()), [stop, cancel]);
    cancel.throwIfAborted();
    if (stop.aborted) {
      ended = "stopped";
      break;
    }
    const offsetMs = i === 0 ? 0 : Math.round(now() - start);
    let shot: Shot;
    try {
      shot = await options.grab();
    } catch {
      ended = stop.aborted ? "stopped" : "lost";
      break;
    }
    cancel.throwIfAborted();
    last = offsetMs;
    queue(shot, offsetMs);
  }

  const frames = await Promise.all(uploads);
  cancel.throwIfAborted();
  return { frames, seconds: ended === "complete" ? seconds : Math.round(last / 100) / 10, ended };
}
