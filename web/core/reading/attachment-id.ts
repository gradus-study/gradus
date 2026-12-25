// MIT-licensed project file (not derived from DeepTutor sources).

import { decodeIdParts, encodeIdParts } from "./id-parts";

/**
 * A file the learner sent in a conversation, as the reader route names it.
 *
 * `kind: "deleted"` is the server's answer that no message of the
 * conversation has the file any more; only its name is left to show.
 */
export type ReaderAttachmentRef =
  | { kind: "file"; sessionId: string; attachmentId: string; filename: string }
  | { kind: "deleted"; filename: string };

const FILE_PREFIX = "att1";
const DELETED_PREFIX = "gone1";

export function encodeReaderAttachmentId(ref: ReaderAttachmentRef): string {
  return ref.kind === "file"
    ? encodeIdParts(FILE_PREFIX, [ref.sessionId, ref.attachmentId, ref.filename])
    : encodeIdParts(DELETED_PREFIX, [ref.filename]);
}

export function decodeReaderAttachmentId(id: string): ReaderAttachmentRef | null {
  const file = decodeIdParts(id, FILE_PREFIX, 3);
  if (file) {
    const [sessionId, attachmentId, filename] = file;
    return { kind: "file", sessionId, attachmentId, filename };
  }
  const deleted = decodeIdParts(id, DELETED_PREFIX, 1);
  return deleted ? { kind: "deleted", filename: deleted[0] } : null;
}
