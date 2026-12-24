// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/features/chat/ChatStateAdapter.tsx.
/** The files and quoted passages of messages, and how a message names them to the server. */

import type { StartTurnCommand } from "@/contracts/generated/turn-protocol";
import { isQuoteAttachment, quoteText } from "@/lib/quote-attachments";

export interface MessageAttachment {
  type: string;
  filename?: string;
  /** Only in messages saved before files had their own storage. Never sent. */
  base64?: string;
  url?: string;
  mime_type?: string;
  /** Stable per-attachment id; matches the URL segment served by /files/attachments. */
  id?: string;
  /** Uploaded from this page: ``id`` is its upload id, and ``url`` is missing until the
   *  server has taken the file into the conversation. */
  upload?: boolean;
  /** Plain-text rendering of office docs, populated by the backend extractor.
   *  Used by the preview drawer to show "what the LLM saw" for binary docs. */
  extracted_text?: string;
  /** Set on files the assistant produced this turn (exec
   *  artifacts) rather than files the user uploaded. Rendered as openable
   *  cards under the assistant message. */
  generated?: boolean;
  /** Byte size of the generated file, for the card's subtitle. */
  size_bytes?: number;
  /** Unified content-workspace presentation metadata. Physical paths are
   * deliberately never sent to the browser. */
  origin?: "workspace";
  workspace_id?: string;
  workspace_item_id?: string;
  relative_path?: string;
  sha256?: string;
  title?: string;
  caption?: string;
}

type WireAttachment = NonNullable<StartTurnCommand["attachments"]>[number];

/** The files a message brings, without what only its display needs. */
export function messageFiles(attachments: MessageAttachment[]): MessageAttachment[] {
  return attachments.map((item) => ({
    type: item.type,
    filename: item.filename,
    mime_type: item.mime_type,
    ...(isQuoteAttachment(item)
      ? { extracted_text: quoteText(item) }
      : {
          ...(attachmentId(item) ? { id: attachmentId(item) } : {}),
          ...(item.url ? { url: item.url } : {}),
          ...(item.upload ? { upload: true } : {}),
          ...(item.base64 && !attachmentId(item) ? { base64: item.base64 } : {}),
        }),
  }));
}

/** Requests stored by older pages name a file only by its URL. */
function attachmentId(item: MessageAttachment): string | undefined {
  if (item.id) return item.id;
  const id = /\/files\/attachments\/[^/?#]+\/([^/?#]+)\/[^/?#]+/.exec(item.url ?? "")?.[1];
  return id && decodeURIComponent(id);
}

/** Ids of the files the conversation already has, apart from those of one message. */
export function filesOfOtherMessages(
  messages: { id?: number; attachments?: MessageAttachment[] }[],
  editedIds: (number | undefined)[],
): Set<string> {
  return new Set(
    messages
      .filter((message) => !editedIds.includes(message.id))
      .flatMap((message) => message.attachments ?? [])
      .flatMap((item) => (item.url && item.id ? [item.id] : [])),
  );
}

/**
 * An uploaded file belongs to the first message that names it; from then on it is a file the
 * conversation has. The message being edited is the exception: this page may not know whether it
 * was ever saved, and the server takes either name for its files.
 */
export function wireAttachments(
  attachments: MessageAttachment[],
  inOtherMessages: ReadonlySet<string>,
): WireAttachment[] {
  return attachments.flatMap((item): WireAttachment[] => {
    if (isQuoteAttachment(item)) {
      const text = quoteText(item);
      return text ? [{ type: "quote", text }] : [];
    }
    const id = attachmentId(item);
    if (!id) return [];
    return item.upload && !inOtherMessages.has(id)
      ? [{ type: "upload", upload_id: id }]
      : [{ type: "sent", id }];
  });
}

/** The server kept a request out because one of its files cannot be used, or all are too large. */
export function isAttachmentRefusal(code: string | undefined): boolean {
  return code === "attachment_unavailable" || code === "attachment_size_exceeded";
}

export class AttachmentsRefusedError extends Error {
  /** @param refused The refused items as the request named them. */
  constructor(readonly refused: unknown) {
    super("attachments refused");
  }
}

/** The id by which the server repeats an attachment it refused. */
export function refusedAttachmentIds(items: unknown): Set<string> {
  return new Set(
    (Array.isArray(items) ? items : []).flatMap((item: unknown) => {
      const { upload_id, id } = (item ?? {}) as { upload_id?: unknown; id?: unknown };
      const name = upload_id ?? id;
      return typeof name === "string" ? [name] : [];
    }),
  );
}

/** The files of an admitted message have moved into its conversation and are served there. */
export function filesTakenBy(
  sessionId: string,
  attachments: MessageAttachment[],
): MessageAttachment[] {
  return attachments.map((item) =>
    item.upload && item.id && !item.url
      ? {
          ...item,
          url: `/files/attachments/${[sessionId, item.id, item.filename || "file"]
            .map(encodeURIComponent)
            .join("/")}`,
        }
      : item,
  );
}
