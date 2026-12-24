// Modified by the Gradus project, 2026.
import type { TFunction } from "i18next";
import { deleteUpload, uploadContentUrl } from "@/features/chat/api/file-uploads";
import {
  attachmentSourceUrl,
  currentUrl,
  localUrl,
  removeUpload,
  startUpload,
  uploadState,
  type UploadState,
} from "@/features/chat/controllers/uploads";
import type { MessageAttachment } from "@/features/chat/model/attachments";
import { fileSizeLimit, MESSAGE_LIMITS, type AttachmentLimits } from "@/lib/attachment-limits";
import { previewKindFor } from "@/components/chat/preview/previewerFor";
import { classifyFile, isSvgFilename } from "@/lib/doc-attachments";
import { isQuoteAttachment, quoteAttachment, quoteText } from "@/lib/quote-attachments";
import {
  isPhotoFile,
  preparePhoto,
  UnreadablePhotoError,
} from "@/lib/photo-upload";
import type { DraftAttachment } from "@/lib/workspace-drafts";

/** A file on the server that no message has yet. */
export interface StoredUpload {
  id: string;
  /** Unix time, in seconds; left out when this page was not told. */
  expiresAt?: number;
}

/** One attachment in the composer: a quote, or a file in exactly one of three places. */
export interface PendingAttachment {
  type: string;
  filename: string;
  size?: number;
  mimeType?: string;
  /** A quote's own text (``type: "quote"``). */
  text?: string;
  /** An upload of this page, under its key in `uploads.ts`. */
  uploadKey?: string;
  /** Uploaded before this page was loaded; taken from the draft. */
  stored?: StoredUpload;
  /** A file the conversation already has, taken back into the composer. */
  sent?: { id: string; url: string };
  /** Kept for the next message although an earlier one already names it. */
  inMessage?: boolean;
}

/** How long a sentence about files that were not added stays; it can name several of them. */
export const ATTACHMENT_ERROR_MS = 12_000;

/** How far a file is; null for what needs no upload. */
export function pendingUpload(attachment: PendingAttachment): UploadState | null {
  const { uploadKey, stored } = attachment;
  const status = uploadKey ? uploadState(uploadKey) : undefined;
  const expiresAt =
    status?.state === "stored" ? status.file.expires_at : status ? undefined : stored?.expiresAt;
  if (attachment.inMessage) return status ?? null; // The conversation keeps it.
  if (expiresAt !== undefined && expiresAt * 1000 <= Date.now()) {
    return { state: "failed", failure: "expired", message: "", retryable: Boolean(status) };
  }
  return status ?? null;
}

/** The student removed it: stop the upload, or free its place on the server. */
export function discardPending({ uploadKey, stored, inMessage }: PendingAttachment): void {
  if (inMessage) return;
  if (uploadKey) removeUpload(uploadKey);
  else if (stored) deleteUpload(stored.id);
}

function storedFile(attachment: PendingAttachment): StoredUpload | undefined {
  const status = attachment.uploadKey ? uploadState(attachment.uploadKey) : undefined;
  return status?.state === "stored"
    ? { id: status.file.upload_id, expiresAt: status.file.expires_at }
    : attachment.stored;
}

/**
 * The file as the server keeps it, once it has it: a name that does not fit the content gets the
 * right suffix, and the content decides whether it is a picture.
 */
export function pendingFile(
  attachment: PendingAttachment,
): Pick<PendingAttachment, "type" | "filename" | "mimeType"> {
  const status = attachment.uploadKey ? uploadState(attachment.uploadKey) : undefined;
  if (status?.state !== "stored") return attachment;
  const { filename, mime_type: mimeType } = status.file;
  const picture = mimeType.startsWith("image/") && mimeType !== "image/svg+xml";
  return { type: picture ? "image" : "file", filename, mimeType };
}

/** What one composer attachment becomes in the message. */
export function toOutgoingAttachment(attachment: PendingAttachment): MessageAttachment {
  if (isQuoteAttachment(attachment)) {
    return {
      type: attachment.type,
      filename: attachment.filename,
      mime_type: attachment.mimeType,
      extracted_text: quoteText(attachment),
    };
  }
  const { type, filename, mimeType } = pendingFile(attachment);
  return {
    type,
    filename,
    mime_type: mimeType,
    ...(attachment.sent ?? { id: storedFile(attachment)?.id, upload: true }),
  };
}

/** The reverse: a message's attachment back in the composer. */
export function fromMessageAttachment(attachment: MessageAttachment): PendingAttachment | null {
  const { type, id, url, upload, filename = "", mime_type: mimeType } = attachment;
  if (isQuoteAttachment(attachment)) return quoteAttachment(quoteText(attachment));
  if (id && url) return { type, filename, mimeType, sent: { id, url } };
  return id && upload ? { type, filename, mimeType, stored: { id } } : null;
}

/** What stays selected after sending, where the student has chosen to reuse files. */
export function keptForNextMessage(attachments: PendingAttachment[]): PendingAttachment[] {
  // A quote belongs to the message it was sent with.
  return attachments
    .filter((item) => !isQuoteAttachment(item))
    .map((item) => ({ ...item, inMessage: true }));
}

/** What the draft keeps, so that a reload finds the uploaded files again. */
export function toDraftAttachment(attachment: PendingAttachment): DraftAttachment {
  const { size, text, uploadKey, sent } = attachment;
  const { type, filename, mimeType } = pendingFile(attachment);
  return { type, filename, size, mimeType, text, uploadKey, sent, stored: storedFile(attachment) };
}

/** Where the student can look at the file before it is sent. */
export function pendingPreviewUrl(attachment: PendingAttachment): string | undefined {
  if (attachment.sent) return attachment.sent.url;
  const { filename, mimeType, type } = pendingFile(attachment);
  const { uploadKey } = attachment;
  const id = storedFile(attachment)?.id;
  // The server converts Office files into pages, and it already has this one.
  const office = ["docx", "xlsx", "office-text"].includes(
    previewKindFor({ filename, mimeType, type }),
  );
  if (id && office) return currentUrl(uploadContentUrl(id));
  const local = uploadKey && localUrl(uploadKey);
  if (local) return local;
  return id && attachmentSourceUrl({ id, upload: true }, { preferLocal: true });
}

export function hasThumbnail(attachment: PendingAttachment): boolean {
  const { type, filename, mimeType } = pendingFile(attachment);
  return type === "image" || isSvgFilename(filename) || mimeType === "image/svg+xml";
}

export type AttachmentRejectionReason =
  | "unsupported"
  | "empty"
  | "too_large"
  | "quota"
  | "too_many_photos"
  | "unreadable_photo";

export interface AttachmentRejection {
  name: string;
  reason: AttachmentRejectionReason;
}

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

/** Whether a paste carries a file to attach; known at once, before any photo is redrawn. */
export function hasAttachableFile(files: File[]): boolean {
  return files.some((file) => classifyFile(file) || isPhotoFile(file));
}

/**
 * Redraw photos one at a time: decoding several huge ones at once can exhaust a phone.
 * Stops before the next file once `wanted` says that nobody waits for the result.
 */
export async function prepareAttachmentFiles(
  files: File[],
  wanted: () => boolean = () => true,
): Promise<{ prepared: File[]; unreadable: AttachmentRejection[] }> {
  const prepared: File[] = [];
  const unreadable: AttachmentRejection[] = [];
  for (const file of files) {
    if (!wanted()) break;
    try {
      prepared.push(await preparePhoto(file));
    } catch (error) {
      if (!(error instanceof UnreadablePhotoError)) throw error;
      unreadable.push({ name: file.name, reason: "unreadable_photo" });
    }
  }
  return { prepared, unreadable };
}

const isPicture = (file: File) => classifyFile(file) === "image";

/** Apply the limits before anything is sent; the server applies them again. */
export function selectAttachmentFiles(
  files: File[],
  existing: { bytes: number; photos: number },
  limits: AttachmentLimits,
): { accepted: File[]; rejected: AttachmentRejection[] } {
  let { bytes, photos } = existing;
  const accepted: File[] = [];
  const rejected: AttachmentRejection[] = [];

  for (const file of files) {
    let reason: AttachmentRejectionReason | null = null;
    if (!classifyFile(file)) reason = "unsupported";
    else if (!file.size) reason = "empty";
    else if (file.size > fileSizeLimit(file.name, limits)) reason = "too_large";
    else if (isPicture(file) && photos >= MESSAGE_LIMITS.photos) reason = "too_many_photos";
    else if (bytes + file.size > MESSAGE_LIMITS.bytes) reason = "quota";
    if (reason) {
      rejected.push({ name: file.name, reason });
      continue;
    }
    bytes += file.size;
    if (isPicture(file)) photos += 1;
    accepted.push(file);
  }

  return { accepted, rejected };
}

/** Start the upload of a file and list it. */
export function fileToPendingAttachment(file: File): PendingAttachment {
  return {
    type: isPicture(file) ? "image" : "file",
    filename: file.name,
    size: file.size,
    mimeType: file.type || undefined,
    uploadKey: startUpload(file),
  };
}
