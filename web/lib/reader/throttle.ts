// MIT-licensed project file (not derived from DeepTutor sources).

export interface ThrottledCallback<T> {
  /** Run now when the wait has elapsed, otherwise keep only the latest value. */
  push(value: T): void;
  /** Write the pending value immediately. */
  flush(): void;
  /** Drop the pending value without writing it. */
  cancel(): void;
}

/**
 * Trailing-edge throttle for writes that must not happen on every scroll
 * callback — the reader's `?page=` update. The first value is written at once
 * so opening a page never waits; intermediate values collapse into the last.
 */
export function createThrottledCallback<T>(
  write: (value: T) => void,
  waitMs = 250,
  now: () => number = Date.now,
): ThrottledCallback<T> {
  let lastRun = Number.NEGATIVE_INFINITY;
  let timer: ReturnType<typeof setTimeout> | null = null;
  let pending: T | undefined;
  let hasPending = false;

  const run = (value: T) => {
    lastRun = now();
    write(value);
  };

  const runPending = () => {
    timer = null;
    if (!hasPending) return;
    const value = pending as T;
    hasPending = false;
    pending = undefined;
    run(value);
  };

  return {
    push(value: T) {
      const elapsed = now() - lastRun;
      if (!timer && elapsed >= waitMs) {
        run(value);
        return;
      }
      pending = value;
      hasPending = true;
      if (!timer) timer = setTimeout(runPending, Math.max(0, waitMs - elapsed));
    },
    flush() {
      if (timer) {
        clearTimeout(timer);
        timer = null;
      }
      runPending();
    },
    cancel() {
      if (timer) clearTimeout(timer);
      timer = null;
      hasPending = false;
      pending = undefined;
    },
  };
}
