// MIT-licensed project file (not derived from DeepTutor sources).

import type { paths } from "@/contracts/generated/api";
import { apiFetch } from "@/core/http/client";

import { apiUrl } from "./client";

/**
 * One row of `GET /api/knowledge-bases/{kb}/ocr-queue`. The server trims the
 * shared-library view to a documented allowlist, so every field past the queue
 * identity is optional: the UI renders only what is present and never guesses
 * at a permission.
 */
export interface OcrQueueRecord {
  file_id?: string;
  kb_name?: string;
  sha256?: string;
  name?: string;
  state?: string;
  batch_id?: string | null;
  enqueued_at?: number;
  updated_at?: number;
  dispatched_at?: number | null;
  has_gaps?: boolean;
  gap_pages?: number[];
  replaces?: string | null;
  duplicate_of?: string | null;
  /** Admin-only on a shared library; absent for every other reader. */
  error?: string | null;
  attempts?: number;
  upload_refs?: unknown[];
  previous_errors?: unknown[];
}

export interface OcrQueueListResponse {
  files?: OcrQueueRecord[];
}

type QueueListPath =
  paths["/api/knowledge-bases/{kb_name}/ocr-queue"]["get"];
type QueuePathParams = QueueListPath["parameters"]["path"];

/** Typed reads of the incremental OCR queue; one request per call. */
export class OcrQueueClient {
  static async list(
    kbRef: string,
    signal?: AbortSignal,
  ): Promise<OcrQueueListResponse> {
    const params: QueuePathParams = { kb_name: kbRef };
    const response = await apiFetch(OcrQueueClient.endpoint(params.kb_name), {
      cache: "no-store",
      signal,
    });
    if (!response.ok) {
      throw new Error(`OCR queue request failed (${response.status})`);
    }
    return (await response.json()) as OcrQueueListResponse;
  }

  /**
   * Clear a failed upload: the server removes its queue row, the staged copy
   * and whatever raw file or index entries the failure left in the library.
   * A running row answers 409.
   */
  static async remove(kbRef: string, fileId: string): Promise<void> {
    // Build the whole path before the helper adds its query scope: appending
    // the file id to `endpoint()` would put it after `?…`, which the server
    // reads as part of the query string.
    const path = `${OcrQueueClient.queuePath(kbRef)}/${encodeURIComponent(fileId)}`;
    const response = await apiFetch(apiUrl(path), { method: "DELETE" });
    if (!response.ok) {
      throw new Error(`OCR queue delete failed (${response.status})`);
    }
  }

  private static endpoint(kbRef: string): string {
    return apiUrl(OcrQueueClient.queuePath(kbRef));
  }

  private static queuePath(kbRef: string): string {
    return `/api/knowledge-bases/${encodeURIComponent(kbRef)}/ocr-queue`;
  }
}
