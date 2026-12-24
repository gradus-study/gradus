// MIT-licensed project file (not derived from DeepTutor sources).

/**
 * The five frozen states of `queue.json`, plus `unknown` for a
 * state this client does not recognise: it renders no chip rather than
 * guessing that the row is ingested.
 */
export type OcrQueueState =
  | "queued"
  | "ocr_running"
  | "ingested"
  | "failed_or_manual"
  | "excluded"
  | "unknown";

/**
 * A queue row as the book list and detail need it. The catalogue row carries
 * this plain view so components never read the raw API record, and the
 * admin-only `error` is null whenever the server did not send it.
 */
export interface CatalogQueueStatus {
  state: OcrQueueState;
  fileId: string;
  updatedAt: number;
  /** Pages still needing review for an ingested book with gaps. */
  gapPages: number;
  /**
   * Whether an ingested book still has pages to review. `has_gaps` may arrive
   * without a page list, so the entry must not depend on `gapPages > 0`.
   */
  gapReview: boolean;
  error: string | null;
  /** Translation key for the status chip; null when the row needs no chip. */
  labelKey: string | null;
  /** Secondary line under a queued row. */
  hintKey: string | null;
  /**
   * The detail's explanation for this row's state. Null when the row has
   * nothing to explain, so the catalogue's own state may speak instead.
   */
  explanationKey: string | null;
  tone: "active" | "warning" | "failed" | "muted";
  pending: boolean;
  hidden: boolean;
  failed: boolean;
}
