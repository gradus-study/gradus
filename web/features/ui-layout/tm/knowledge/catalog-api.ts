// MIT-licensed project file (not derived from DeepTutor sources).

import { fetchList } from "@/core/http/try-again";
import { apiFetch, apiUrl } from "@/core/http/client";

import type { CatalogQuery, CatalogResponsePayload } from "./catalog-model";

/** The catalogue answered 404: the requested library is unknown or not visible. */
export class UnknownLibraryError extends Error {
  readonly reference: string;

  constructor(reference: string) {
    super("Knowledge base not found");
    this.name = "UnknownLibraryError";
    this.reference = reference;
  }
}

/** The answer to "does this one book still exist?", independent of pagination. */
export interface CatalogBookPresence {
  documentId: string;
  present: boolean;
}

/** One request path for the catalogue; the query object owns parameter order. */
export class KnowledgeCatalogClient {
  static async list(
    query: CatalogQuery,
    signal?: AbortSignal,
  ): Promise<CatalogResponsePayload> {
    const params = query.params();
    const response = await fetchList(
      apiUrl(`/api/kb-catalog/books?${params.toString()}`),
      { cache: "no-store", signal },
    );
    if (response.status === 404 && query.kbId) {
      throw new UnknownLibraryError(query.kbId);
    }
    if (!response.ok) {
      throw new Error(`Knowledge catalogue request failed (${response.status})`);
    }
    const payload = (await response.json()) as CatalogResponsePayload;
    // The body carries no clock, so the catalogue takes the server's time
    // from the response `Date` header. Without it the browser clock is the
    // only clock left.
    const serverAt = Date.parse(response.headers.get("date") ?? "");
    return Number.isFinite(serverAt) ? { ...payload, serverAt } : payload;
  }

  /**
   * Ask about one exact library document. A failed upload's tombstone uses
   * this to clear on a server-confirmed answer, so a large library never has
   * to be paged through in full first.
   */
  static async bookPresence(
    kbId: string,
    documentId: string,
    signal?: AbortSignal,
  ): Promise<CatalogBookPresence | null> {
    const params = new URLSearchParams({
      kb: kbId,
      document_id: documentId,
    });
    const response = await apiFetch(
      apiUrl(`/api/kb-catalog/book?${params.toString()}`),
      { cache: "no-store", signal },
    );
    if (!response.ok) return null;
    const payload = (await response.json()) as {
      document_id?: unknown;
      present?: unknown;
    };
    if (typeof payload.document_id !== "string" || !payload.document_id) return null;
    return {
      documentId: payload.document_id,
      present: payload.present === true,
    };
  }
}
