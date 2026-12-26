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
}

class Refused extends Error {}

/** `total` is null when the server sends the whole file instead of the part. */
async function fetchPart(url: string, begin: number, end: number, signal: AbortSignal) {
  // Who is not signed in any more is sent to the login page by this.
  const response = await apiFetch(url, { headers: { Range: `bytes=${begin}-${end - 1}` }, signal });
  const { status } = response;
  if (!response.ok) {
    void response.body?.cancel().catch(() => {});
    const says = `The server answered ${status}`;
    throw status >= 500 || status === 408 || status === 429 ? new Error(says) : new Refused(says);
  }
  if (status !== 206) {
    if (begin === 0) return { bytes: await response.arrayBuffer(), total: null };
    void response.body?.cancel().catch(() => {});
    throw new Refused("The server no longer sends parts of the file");
  }
  const bytes = await response.arrayBuffer();
  const total = Number(/\/(\d+)$/.exec(response.headers.get("content-range") ?? "")?.[1]);
  if (!total || bytes.byteLength !== Math.min(end, total) - begin) throw new Error("A part is incomplete");
  return { bytes, total };
}

async function keepAsking(url: string, begin: number, end: number, signal: AbortSignal) {
  for (const delayMs of WAITS_MS) {
    try {
      return await fetchPart(url, begin, end, signal);
    } catch (error) {
      if (signal.aborted || error instanceof Refused) throw error;
    }
    await wait(spread(delayMs), signal);
  }
  return fetchPart(url, begin, end, signal);
}

export async function openFile(pdfjs: Pdfjs, url: string, asking: Asking): Promise<PdfFile> {
  const { partSize, signal, onStuck, onRefused } = asking;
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
  let quiet: ReturnType<typeof setTimeout> | undefined;
  signal.addEventListener("abort", () => clearTimeout(quiet));

  async function get(begin: number, end: number): Promise<void> {
    clearTimeout(quiet);
    onItsWay += 1;
    try {
      const part = await keepAsking(url, begin, end, signal);
      if (!signal.aborted) range.onDataRange(begin, new Uint8Array(part.bytes));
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
