// MIT-licensed project file (not derived from DeepTutor sources).

/**
 * Serializes async operations on a single object or preference so concurrent
 * saves execute sequentially without interleaving reads and writes.
 */
export function createSerialQueue() {
  let tail: Promise<unknown> = Promise.resolve();
  return function enqueue<T>(task: () => Promise<T>): Promise<T> {
    const run = tail.then(task, task);
    tail = run.then(
      () => undefined,
      () => undefined,
    );
    return run;
  };
}
