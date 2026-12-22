/**
 * A wait on the hardware that cannot last for ever. A browser may leave a camera
 * or microphone request unanswered (page hidden, system dialog, device taken by
 * another app); without a limit the Node would stay "busy" until reloaded.
 */

/**
 * Settles like `work`, or rejects as soon as `signal` aborts or `ms` pass.
 * A result that arrives afterwards is handed to `discard` (to close a camera).
 */
export function bounded<T>(work: Promise<T>, ms: number, signal?: AbortSignal, discard?: (late: T) => void): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    let over = false;
    const end = (act: () => void) => {
      if (over) return;
      over = true;
      clearTimeout(timer);
      signal?.removeEventListener("abort", abort);
      act();
    };
    const abort = () => end(() => reject(signal!.reason));
    const timer = setTimeout(() => end(() => reject(new DOMException("the device did not answer", "TimeoutError"))), ms);
    if (signal?.aborted) abort();
    else signal?.addEventListener("abort", abort, { once: true });
    work.then(
      (value) => (over ? discard?.(value) : end(() => resolve(value))),
      (error) => end(() => reject(error)),
    );
  });
}
