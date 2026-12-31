// MIT-licensed project file (not derived from DeepTutor sources).

import { apiFetch, apiUrl } from '../http/client'
import type { ReaderBookRef } from './book-id'

/**
 * The original file, addressed only by its persistent document id.
 * `openingIndex` is for PDF.js only: `latest` requests the server's page index.
 * Downloads and external viewers must leave it out.
 */
export function rawFileUrl(kbName: string, documentId: string, openingIndex?: string): string {
  const query = openingIndex ? `?opening_index=${encodeURIComponent(openingIndex)}` : "";
  return apiUrl(
    `/api/knowledge-bases/${encodeURIComponent(kbName)}/documents/${encodeURIComponent(documentId)}/file${query}`,
  );
}

/** A hidden library and a deleted document are intentionally indistinguishable. */
export async function libraryFileMissing(
  ref: ReaderBookRef,
  signal?: AbortSignal,
): Promise<"deleted" | "deletedOrHidden"> {
  const library = await apiFetch(
    apiUrl(`/api/knowledge-bases/${encodeURIComponent(ref.kbName)}`),
    { cache: "no-store", signal },
  );
  return library.ok ? "deleted" : "deletedOrHidden";
}

export interface OriginalState {
  status: number
  /** Differs after the file was replaced; empty if the server does not say. */
  version: string
  /** Names what the server adds to a PDF to make it quick to open. */
  openingIndex?: string
  /** True when the response Content-Type identifies a PDF. */
  isPdf?: boolean
}

/** An original file's HTTP status and version, learned from one byte of it. */
export async function originalState(path: string, limit?: AbortSignal): Promise<OriginalState> {
  const abort = new AbortController()
  limit?.addEventListener('abort', () => abort.abort())
  try {
    const response = await apiFetch(path, {
      cache: 'no-store',
      headers: { Range: 'bytes=0-0' },
      signal: abort.signal,
    })
    // An empty file cannot satisfy any range, but it exists.
    const status = response.status === 416 ? 200 : response.status
    const { headers } = response
    const isPdf = (headers.get('content-type') ?? '').toLowerCase().includes('application/pdf')
    return {
      status,
      version: headers.get('etag') ?? headers.get('last-modified') ?? '',
      openingIndex: headers.get('x-opening-index') ?? undefined,
      ...(isPdf ? { isPdf: true } : {}),
    }
  } finally {
    // A server that ignores Range would otherwise send the whole file.
    abort.abort()
  }
}
