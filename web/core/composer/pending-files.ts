// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/features/chat/controllers/pending-attachments.ts.
/** The files and quotes that the next message brings: which can be added, and how far each is. */

import type { MessageAttachment } from "../turn/attachments";
import { deleteUpload, uploadContentUrl } from "../turn/file-uploads";
import { inlineText } from "../turn/inline-files";
import {
  isQuoteAttachment, QUOTE_ATTACHMENT_FILENAME, quoteAttachment, quoteText,
} from "../turn/quote-attachments";
import { classifyFile, isSvgFilename, officeKind } from "./file-kinds";
import { type AttachmentLimits, fileSizeLimit, MESSAGE_LIMITS } from "./limits";
import { isPhotoFile, preparePhoto, UnreadablePhotoError } from "./photos";
import {
  asStored,
  attachmentSourceUrl,
  currentUrl,
  localUrl,
  removeUpload,
  startUpload,
  uploadState,
  type UploadState,
} from "./uploads";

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

/** One attachment as a stored draft names it. */
export interface DraftAttachment {
  filename: string;
  mimeType?: string;
  type?: string;
  size?: number;
  /** A quoted passage. */
  text?: string;
  /** An upload that was still running; only the page that started it can go on with it. */
  uploadKey?: string;
  /** An uploaded file, by its id on the server. */
  stored?: StoredUpload;
  /** A file that the conversation already has. */
  sent?: { id: string; url: string };
  /** An earlier message has it as well. */
  inMessage?: boolean;
  /** Why it was not added; only its name is here. */
  failed?: { code: AttachmentFailure; limit?: number };
  /** The whole file, in drafts of older pages. Read only. */
  base64?: string;
}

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
  const { type, filename, mimeType } = asStored(status.file);
  return { type, filename, mimeType };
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
  const { size, text, uploadKey, sent, inMessage } = attachment;
  const { type, filename, mimeType } = pendingFile(attachment);
  return {
    type, filename, size, mimeType, text, uploadKey, sent, stored: storedFile(attachment),
    ...(inMessage ? { inMessage } : {}),
  };
}

/** Drafts of older pages hold a quote as a small Markdown file. */
function inlineQuote({ filename, base64 }: DraftAttachment): PendingAttachment | null {
  return filename === QUOTE_ATTACHMENT_FILENAME && base64
    ? quoteAttachment(inlineText(base64))
    : null;
}

/** A draft's attachment as the composer holds it; null when only its name is left. */
export function fromDraftAttachment(item: DraftAttachment): PendingAttachment | null {
  if (item.failed) return null;
  if (item.text) return quoteAttachment(item.text);
  if (item.base64) return inlineQuote(item);
  const { type = "file", filename, size, mimeType, uploadKey, stored, sent, inMessage } = item;
  const kept = { type, filename, size, mimeType, ...(inMessage ? { inMessage } : {}) };
  if (sent) return { ...kept, sent };
  const running = { ...kept, uploadKey };
  // Known only on the page that started it; elsewhere an unfinished upload is gone.
  if (pendingUpload(running)) return running;
  return stored ? { ...kept, stored } : null;
}

/** Where the student can look at the file before it is sent. */
export function pendingPreviewUrl(attachment: PendingAttachment): string | undefined {
  if (attachment.sent) return attachment.sent.url;
  const { filename, mimeType, type } = pendingFile(attachment);
  const { uploadKey } = attachment;
  const id = storedFile(attachment)?.id;
  // The server converts Office files into pages, and it already has this one.
  if (id && type !== "image" && officeKind(filename, mimeType)) return currentUrl(uploadContentUrl(id));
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

/** Why a file is not in the message. `missing`: the server did not take it with the message. */
export type AttachmentFailure =
  Exclude<AttachmentRejectionReason, "quota"> | "message_too_large" | "missing";

export interface AttachmentRejection {
  name: string;
  reason: AttachmentRejectionReason;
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

/** What counts toward the limits; not what the server already has from earlier messages. */
export function newFileTotals(items: PendingAttachment[]): { bytes: number; photos: number } {
  const files = items.filter((item) => !item.sent);
  return {
    bytes: files.reduce((total, item) => total + (item.size ?? 0), 0),
    photos: files.filter((item) => item.type === "image").length,
  };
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

/** Start the upload of a file and list it, under a key that it can have been given before. */
export function fileToPendingAttachment(file: File, key?: string): PendingAttachment {
  return {
    type: isPicture(file) ? "image" : "file",
    filename: file.name,
    size: file.size,
    mimeType: file.type || undefined,
    uploadKey: startUpload(file, key),
  };
}
