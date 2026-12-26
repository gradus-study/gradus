// Modified by the Gradus project, 2026.
/** The list itself is in `core/`; here are the sentences about files that were not added. */
import type { TFunction } from "i18next";
import { type AttachmentLimits, fileSizeLimit, MESSAGE_LIMITS } from "@/core/composer/limits";
import type {
  AttachmentRejection,
  AttachmentRejectionReason,
} from "@/core/composer/pending-files";

export * from "@/core/composer/pending-files";

/** How long a sentence about files that were not added stays; it can name several of them. */
export const ATTACHMENT_ERROR_MS = 12_000;

const megabytes = (bytes: number) => `${Math.round(bytes / (1024 * 1024))} MB`;

/** Why some files were not added: every file by name, the reasons in order of appearance. */
export function attachmentRejectionMessage(
  rejections: AttachmentRejection[],
  limits: AttachmentLimits,
  t: TFunction,
): string {
  const groups = new Map<string, { names: string[]; sentence: (names: string) => string }>();
  for (const { name, reason } of rejections) {
    const size = megabytes(fileSizeLimit(name, limits));
    const key = reason === "too_large" ? `${reason} ${size}` : reason;
    const group = groups.get(key) ?? {
      names: [],
      sentence: (names: string) => rejectionSentence(reason, names, size, t),
    };
    group.names.push(name);
    groups.set(key, group);
  }
  return [...groups.values()].map(({ names, sentence }) => sentence(names.join(", "))).join(" ");
}

function rejectionSentence(
  reason: AttachmentRejectionReason,
  names: string,
  size: string,
  t: TFunction,
): string {
  switch (reason) {
    case "too_large":
      return t(
        "Too large: {{names}}. One file can be at most {{size}}. Split or compress it, then add it again.",
        { names, size },
      );
    case "quota":
      return t(
        "The files of one message can be at most {{size}} together. Not added, please send in another message: {{names}}",
        { names, size: megabytes(MESSAGE_LIMITS.bytes) },
      );
    case "too_many_photos":
      return t(
        "One message can have at most {{limit}} photos. Not added, please send in another message: {{names}}",
        { names, limit: MESSAGE_LIMITS.photos },
      );
    case "empty":
      return t("Nothing in this file: {{names}}", { names });
    case "unreadable_photo":
      return t(
        "This browser cannot open {{name}}. Convert it to JPEG or take a screenshot, then add it again.",
        { name: names },
      );
    case "unsupported":
      return t("Unsupported file type: {{name}}", { name: names });
  }
}

/** Why the server gave a message back; without names it was too large as a whole. */
export function refusedFilesMessage(missing: string[], t: TFunction): string {
  return missing.length
    ? t("Not sent: these files are no longer available. Please add them again: {{names}}", {
        names: missing.join(", "),
      })
    : t(
        "Not sent: the files of one message can be at most {{size}} together. Remove some and send them in another message.",
        { size: megabytes(MESSAGE_LIMITS.bytes) },
      );
}
