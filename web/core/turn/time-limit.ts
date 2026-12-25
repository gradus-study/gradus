// MIT-licensed project file (not derived from DeepTutor sources).
const ANSWER_LIMIT_MS = 30_000;

/** Ask the server, and fail when it does not answer in time. `signal` ends the request itself, so
 *  that asking again does not wait for the same one. */
export function askInTime<T>(
  ask: (signal: AbortSignal) => Promise<T>, limitMs = ANSWER_LIMIT_MS,
): Promise<T> {
  return new Promise((resolve, reject) => {
    const request = new AbortController();
    const timer = setTimeout(() => {
      reject(new Error("The server did not answer in time"));
      request.abort();
    }, limitMs);
    ask(request.signal).then(resolve, reject).finally(() => clearTimeout(timer));
  });
}
