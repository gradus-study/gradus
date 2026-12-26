// MIT-licensed project file (not derived from DeepTutor sources).
/** Puts a file that was sent in a conversation into the student's own library. */
import type { components } from "@/contracts/generated/api";
import { apiFetch, apiUrl } from "../http/client";
import { fetchList } from "../http/try-again";
import { failureOf } from "../reading/attachment-file";
import { encodeReaderBookId, readerLibraryName } from "../reading/book-id";
import { expectJson } from "../turn/conversation-server";

export interface SentFile { sessionId: string; attachmentId: string }
/** `notAllowed`: not this student's file, or of a kind that a library does not take. `noLibrary`:
 *  the student has no library of their own yet. `offline`: nobody knows whether the file was saved. */
export type Kept =
  | { bookId: string }
  | { problem: "gone" | "notAllowed" | "noLibrary" | "offline" | "failed" };

type Schemas = components["schemas"];

export async function keepFile(
  { sessionId, attachmentId }: SentFile, signal: AbortSignal,
): Promise<Kept> {
  try {
    signal.throwIfAborted();
    // The answer to saving does not name the library, so it is chosen here: the student's default one.
    const libraries = await expectJson<Schemas["KnowledgeBaseInfo"][]>(
      await fetchList(apiUrl("/api/knowledge-bases"), { cache: "no-store", signal }),
    );
    // Another account may be signed in by now; the file would be asked for in its name.
    signal.throwIfAborted();
    const own = libraries.find((one) => one.is_default && !one.read_only && !one.assigned);
    if (!own?.id) return { problem: libraries.some((one) => one.available === false) ? "failed" : "noLibrary" };
    const path = [sessionId, attachmentId].map(encodeURIComponent).join("/");
    const response = await apiFetch(apiUrl(`/files/attachments/${path}/save`), {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ target_kb: own.id }), signal,
    });
    if (response.status === 404) return { problem: "gone" };
    if (response.status === 403 || response.status === 409) return { problem: "notAllowed" };
    const { material_id: document } = await expectJson<Schemas["AttachmentSaveResponse"]>(response);
    const library = readerLibraryName({ kbId: own.id, kbName: own.name, kbSource: own.source ?? "" });
    return { bookId: encodeReaderBookId(library, document) };
  } catch (error) {
    signal.throwIfAborted();
    return { problem: failureOf(error) };
  }
}
