// MIT-licensed project file (not derived from DeepTutor sources).
/** Files on their way to a message: sent over HTTP first, then named in the message by their id. */

import type { SchemaUploadedFile } from "@/contracts/generated/api";
import type { MessageAttachment } from "@/features/chat/model/attachments";
import { apiFetch, apiUrl } from "@/lib/api";
import { inlineFile } from "@/lib/inline-files";

export type UploadFailure = "too_large" | "quota" | "storage" | "interrupted" | "signed_out";

const FAILURES: Record<string, UploadFailure> = {
  upload_too_large: "too_large",
  upload_quota_exceeded: "quota",
  upload_storage_full: "storage",
};

export class UploadError extends Error {
  /** `message` is the server's sentence for the student, or empty when there is none. */
  constructor(
    readonly failure: UploadFailure,
    message = "",
  ) {
    super(message);
  }
}

/** A connection that moves nothing for this long is given up, as on the server. */
const STALLED_MS = 60_000;

const uploadPath = (id: string) => `/files/uploads/${encodeURIComponent(id)}`;

/** The original of a file that is in no message yet. */
export function uploadContentUrl(id: string): string {
  return `${uploadPath(id)}/content`;
}

/**
 * Send one file.
 *
 * @throws UploadError When the server refused it or the connection failed; an `AbortError` when
 *   `signal` was aborted. Nothing of the file is kept then.
 */
export function uploadFile(
  file: File,
  { signal, onProgress }: { signal?: AbortSignal; onProgress?: (sentBytes: number) => void } = {},
): Promise<SchemaUploadedFile> {
  return new Promise((resolve, reject) => {
    // Unlike fetch, XMLHttpRequest reports how much has been sent.
    const request = new XMLHttpRequest();
    let watchdog: ReturnType<typeof setTimeout> | undefined;
    const alive = () => {
      clearTimeout(watchdog);
      watchdog = setTimeout(() => request.abort(), STALLED_MS);
    };
    const abort = () => request.abort();
    request.open("POST", apiUrl(`/files/uploads?filename=${encodeURIComponent(file.name)}`));
    request.withCredentials = true;
    request.responseType = "json";
    request.setRequestHeader("Content-Type", file.type || "application/octet-stream");
    request.upload.onprogress = (event) => {
      alive();
      onProgress?.(event.loaded);
    };
    request.onload = () => {
      if (request.status === 201 && request.response) {
        resolve(request.response as SchemaUploadedFile);
        return;
      }
      if (request.status === 401) {
        reject(new UploadError("signed_out"));
        return;
      }
      const detail = (request.response as { detail?: { error_code?: string; message?: string } })
        ?.detail;
      // Anything else, `upload_invalid` too, means that not all of the file arrived.
      const failure = FAILURES[detail?.error_code ?? ""];
      reject(failure ? new UploadError(failure, detail?.message) : new UploadError("interrupted"));
    };
    request.onerror = () => reject(new UploadError("interrupted"));
    request.onabort = () =>
      reject(
        signal?.aborted ? new DOMException("Aborted", "AbortError") : new UploadError("interrupted"),
      );
    request.onloadend = () => {
      clearTimeout(watchdog);
      signal?.removeEventListener("abort", abort);
    };
    if (signal?.aborted) {
      reject(new DOMException("Aborted", "AbortError"));
      return;
    }
    signal?.addEventListener("abort", abort);
    alive();
    request.send(file);
  });
}

/**
 * Upload what older pages kept in the message itself, so that it can still be sent.
 *
 * @throws UploadError When one of the files is damaged or did not arrive.
 */
export function uploadInlineFiles(files: MessageAttachment[]): Promise<MessageAttachment[]> {
  return Promise.all(
    files.map(async (item) => {
      if (!item.base64) return item;
      const { base64, ...rest } = item;
      const file = inlineFile({ filename: item.filename, mimeType: item.mime_type, base64 });
      if (!file) throw new UploadError("interrupted");
      return { ...rest, id: (await uploadFile(file)).upload_id, upload: true };
    }),
  );
}

/** Whether an unsent file is still there; true as well when the server could not be asked. */
export async function uploadExists(id: string): Promise<boolean> {
  try {
    return (await apiFetch(apiUrl(uploadPath(id)), { cache: "no-store" })).status !== 404;
  } catch {
    return true;
  }
}

/** Free the space of a file that will not be sent. A failure only leaves it until it expires. */
export function deleteUpload(id: string): void {
  void apiFetch(apiUrl(uploadPath(id)), { method: "DELETE" }).catch(() => {});
}
