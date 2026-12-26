// MIT-licensed project file (not derived from DeepTutor sources).
import { apiFetch } from "./client";

/** The waits between the attempts; after the last one the answer is what it is. */
const WAITS_MS = [1_000, 2_000, 4_000, 8_000];

/** The server could not decide and asks to come back. It does not say "no". */
export function asksToComeBack(response: Response): boolean {
  return response.status === 503 && Boolean(response.headers?.get("retry-after"));
}

/** Pages that were refused together should not all come back together. */
export function spread(delayMs: number): number {
  return delayMs * (0.8 + Math.random() * 0.4);
}

/** Rejects once `signal` is aborted, and leaves no timer. */
export function wait(delayMs: number, signal?: AbortSignal | null): Promise<void> {
  return new Promise((resolve, reject) => {
    const abort = () => {
      clearTimeout(timer);
      reject(signal?.reason ?? new DOMException("Aborted", "AbortError"));
    };
    const timer = setTimeout(() => {
      signal?.removeEventListener("abort", abort);
      resolve();
    }, delayMs);
    if (signal?.aborted) abort();
    else signal?.addEventListener("abort", abort, { once: true });
  });
}

/** Read a list, and ask again for a while when the server cannot say yet what is in it.
 *  The page keeps loading meanwhile. Only for reads: the request is repeated. */
export async function fetchList(path: string, init?: RequestInit): Promise<Response> {
  for (const delayMs of WAITS_MS) {
    const response = await apiFetch(path, init);
    if (!asksToComeBack(response)) return response;
    await wait(spread(delayMs), init?.signal);
  }
  return apiFetch(path, init);
}
