// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * Fetches the parts of a PDF for pdf.js. Left to itself, pdf.js asks for each part once: after one
 * failure the pages that need the part wait for ever, although the connection is long back.
 */
import { apiFetch } from "../core/http/client";
import { spread, wait } from "../core/http/try-again";
import type { Pdfjs } from "./pdfjs";

/** The waits between the attempts for one part. */
const WAITS_MS = [1_000, 2_000, 4_000];
/** Between two parts pdf.js reads what it has. Only after this long is it surely waiting. */
const QUIET_MS = 500;
/** Enough to be fast, few enough to leave the server's other requests room. */
const MAX_IN_FLIGHT = 6;
/** Without an answer, or without any more of it, for this long the connection counts as broken. */
const PART_IDLE_MS = 20_000;
const MAX_RETRY_AFTER_MS = 30_000;

export interface PdfFile {
  /** For `getDocument`. */
  source: Pick<Parameters<Pdfjs["getDocument"]>[0] & object, "url" | "data" | "range">;
  /** Whether a part was given up. */
  isMissing(): boolean;
  /** Ask anew for what was given up. */
  again(): void;
}

interface Asking {
  partSize: number;
  /** Ends every request and every wait. */
  signal: AbortSignal;
  /** Nothing is on its way any more, and a part was given up. */
  onStuck(): void;
  /** The server does not give this file, so asking again is of no use. */
  onRefused(error: Error): void;
  /** The file changed while its parts were being read; the old document must be discarded. */
  onChanged(error: Error): void;
}

class Refused extends Error {}
class Busy extends Error {
  constructor(message: string, readonly waitMs?: number) {
    super(message);
  }
}

function retryAfterMs(response: Response): number | undefined {
  const says = response.headers.get("retry-after");
  if (!says) return undefined;
  const ms = /^\d+$/.test(says) ? Number(says) * 1_000 : Date.parse(says) - Date.now();
  return Number.isNaN(ms) ? undefined : Math.min(MAX_RETRY_AFTER_MS, Math.max(0, ms));
}

/** `total` is null when the server sends the whole file instead of the part. */
async function fetchPart(url: string, begin: number, end: number, outer: AbortSignal) {
  const own = new AbortController();
  const { signal } = own;
  const giveUp = () => own.abort(outer.reason);
  let timer: ReturnType<typeof setTimeout> | undefined;
  const isAlive = () => {
    clearTimeout(timer);
    timer = setTimeout(() => own.abort(new Error("The server went silent")), PART_IDLE_MS);
  };
  outer.throwIfAborted();
  outer.addEventListener("abort", giveUp);
  isAlive();
  try {
    // Who is not signed in any more is sent to the login page by this. Not stored: for a request
    // that it may store, a browser first waits for every earlier one to the same address.
    const response = await apiFetch(url, {
      headers: { Range: `bytes=${begin}-${end - 1}` }, signal, cache: "no-store",
    });
    isAlive();
    const { status } = response;
    if (!response.ok) {
      void response.body?.cancel().catch(() => {});
      const says = `The server answered ${status}`;
      if (status === 429 || status === 503) throw new Busy(says, retryAfterMs(response));
      throw status >= 500 || status === 408 ? new Error(says) : new Refused(says);
    }
    if (status !== 206) {
      if (begin === 0) return { bytes: await readBody(response, isAlive), total: null };
      void response.body?.cancel().catch(() => {});
      throw new Refused("The server no longer sends parts of the file");
    }
    const bytes = await readBody(response, isAlive);
    const total = Number(/\/(\d+)$/.exec(response.headers.get("content-range") ?? "")?.[1]);
    if (!total || bytes.byteLength !== Math.min(end, total) - begin) throw new Error("A part is incomplete");
    return { bytes, total };
  } finally {
    clearTimeout(timer);
    outer.removeEventListener("abort", giveUp);
  }
}

async function readBody(response: Response, onMore: () => void): Promise<ArrayBuffer> {
  if (!response.body) return response.arrayBuffer();
  const reader = response.body.getReader();
  const chunks: Uint8Array<ArrayBuffer>[] = [];
  for (let next = await reader.read(); !next.done; next = await reader.read()) {
    chunks.push(next.value);
    onMore();
  }
  return new Blob(chunks).arrayBuffer();
}

async function keepAsking(url: string, begin: number, end: number, signal: AbortSignal) {
  for (const delayMs of WAITS_MS) {
    try {
      return await fetchPart(url, begin, end, signal);
    } catch (error) {
      if (signal.aborted || error instanceof Refused) throw error;
      // On top of what the server asked for, so that not everybody is back at once.
      const asked = error instanceof Busy ? error.waitMs ?? 0 : 0;
      await wait(asked + spread(delayMs), signal);
    }
  }
  return fetchPart(url, begin, end, signal);
}

export async function openFile(pdfjs: Pdfjs, url: string, asking: Asking): Promise<PdfFile> {
  const { partSize, signal, onStuck, onRefused, onChanged } = asking;
  // A file that the browser holds already.
  if (!/^https?:$/.test(new URL(url, window.location.href).protocol)) {
    return { source: { url }, isMissing: () => false, again() {} };
  }
  // The first part also tells how long the file is.
  const { bytes, total } = await keepAsking(url, 0, partSize, signal);
  if (total === null) return { source: { data: bytes }, isMissing: () => false, again() {} };

  const range = new pdfjs.PDFDataRangeTransport(total, new Uint8Array(bytes));
  let onItsWay = 0;
  const missing: [begin: number, end: number][] = [];
  const queued: (() => void)[] = [];
  let inFlight = 0;
  let quiet: ReturnType<typeof setTimeout> | undefined;
  signal.addEventListener("abort", () => {
    clearTimeout(quiet);
    for (const go of queued.splice(0)) go();
  });

  /** After an abort all go on at once, and `fetchPart` ends each without a request. */
  async function inTurn<T>(work: () => Promise<T>): Promise<T> {
    if (inFlight >= MAX_IN_FLIGHT) await new Promise<void>((go) => queued.push(go));
    inFlight += 1;
    try {
      return await work();
    } finally {
      inFlight -= 1;
      queued.shift()?.();
    }
  }

  async function get(begin: number, end: number): Promise<void> {
    clearTimeout(quiet);
    onItsWay += 1;
    try {
      const part = await inTurn(() => keepAsking(url, begin, end, signal));
      if (signal.aborted) return;
      if (part.total !== total) return onChanged(new Error("The file is another one by now"));
      range.onDataRange(begin, new Uint8Array(part.bytes));
    } catch (error) {
      if (signal.aborted) return;
      if (error instanceof Refused) return onRefused(error);
      missing.push([begin, end]);
    } finally {
      onItsWay -= 1;
      if (!signal.aborted && !onItsWay && missing.length) quiet = setTimeout(onStuck, QUIET_MS);
    }
  }
  range.requestDataRange = (begin, end) => void get(begin, end);
  return {
    source: { range },
    isMissing: () => missing.length > 0,
    again() {
      for (const [begin, end] of missing.splice(0)) void get(begin, end);
    },
  };
}
