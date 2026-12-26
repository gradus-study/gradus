// MIT-licensed project file (not derived from DeepTutor sources).
/** Puts a file that was sent in a conversation into the student's own library. */
import type { components } from "@/contracts/generated/api";
import { apiFetch, apiUrl } from "../http/client";
import { failureOf } from "../reading/attachment-file";
import { encodeReaderBookId, savedLibraryName } from "../reading/book-id";
import { expectJson } from "../turn/conversation-server";

export interface SentFile { sessionId: string; attachmentId: string }
/** `notAllowed`: not this student's file, or of a kind that a library does not take.
 * `offline`: nobody knows whether the file was saved. */
export type Kept =
  | { bookId: string }
  | { problem: "gone" | "notAllowed" | "offline" | "failed" };

type Schemas = components["schemas"];

export async function keepFile(
  { sessionId, attachmentId }: SentFile, signal: AbortSignal,
): Promise<Kept> {
  try {
    signal.throwIfAborted();
    const path = [sessionId, attachmentId].map(encodeURIComponent).join("/");
    const response = await apiFetch(apiUrl(`/files/attachments/${path}/save`), {
      method: "POST", signal,
    });
    if (response.status === 404) return { problem: "gone" };
    if (response.status === 403 || response.status === 409) return { problem: "notAllowed" };
    const saved = await expectJson<Schemas["AttachmentSaveResponse"]>(response);
    return { bookId: encodeReaderBookId(savedLibraryName(saved.kb_id), saved.material_id) };
  } catch (error) {
    signal.throwIfAborted();
    return { problem: failureOf(error) };
  }
}
