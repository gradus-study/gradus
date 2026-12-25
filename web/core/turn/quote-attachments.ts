// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/lib/quote-attachments.ts.
/**
 * A passage the learner lifted out of the transcript and attached to a
 * message — "add to composer" from a selection.
 *
 * It is kept among the attachments (``type: "quote"``) so every surface that
 * already carries attachments — the main composer, side chats, retries, the
 * stored request snapshot — carries a quote with no new field. It is text and
 * no file: it is never uploaded, and the backend puts it in front of the
 * question.
 */

import { inlineText } from "./inline-files";

export const QUOTE_ATTACHMENT_TYPE = "quote";
export const QUOTE_ATTACHMENT_FILENAME = "quote.md";
const QUOTE_MIME_TYPE = "text/markdown";
/** Same bound as the server's; a longer selection is clipped, not refused. */
export const MAX_QUOTE_LENGTH = 12_000;

interface QuoteLike {
  type?: string;
  text?: string;
  /** How older pages stored it. */
  base64?: string;
  extracted_text?: string;
}

export interface QuotePendingAttachment {
  type: typeof QUOTE_ATTACHMENT_TYPE;
  filename: string;
  text: string;
  mimeType: string;
}

export function isQuoteAttachment(
  attachment: { type?: string } | null | undefined,
): boolean {
  return attachment?.type === QUOTE_ATTACHMENT_TYPE;
}

/** A composer attachment holding ``text``; null when there is nothing to quote. */
export function quoteAttachment(text: string): QuotePendingAttachment | null {
  const body = text.trim().slice(0, MAX_QUOTE_LENGTH);
  if (!body) return null;
  return {
    type: QUOTE_ATTACHMENT_TYPE,
    filename: QUOTE_ATTACHMENT_FILENAME,
    text: body,
    mimeType: QUOTE_MIME_TYPE,
  };
}

/** The quoted text, whichever side of the wire the attachment came from. */
export function quoteText(attachment: QuoteLike): string {
  if (attachment.text) return attachment.text;
  if (attachment.extracted_text) return attachment.extracted_text;
  return attachment.base64 ? inlineText(attachment.base64) : "";
}
