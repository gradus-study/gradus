// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/features/chat/ChatStateAdapter.tsx.
/** Messages the server has not taken: restored after a reload, sent again, or given back. */
import { PROTOCOL_VERSION } from "@/contracts/parse/turn-command";

import { refusedAttachmentIds, type MessageAttachment } from "./attachments";
import type { MessageItem, MessageRequestSnapshot, SessionEntry } from "./conversation-state";
import type { FailedSubmissionRecord } from "./failed-submissions";
import { nextOptimisticId } from "./optimistic-id";
import { activeWorkspaceId } from "../workspace";

/** A message that did not go out, for the composer to take back. */
export interface ReturnedMessage {
  sessionKey: string;
  content: string;
  /** What can still be sent. */
  attachments: MessageAttachment[];
  /** Names of the files that have to be added again; empty when all are too large together, or
   *  when it was not a refusal. */
  missing: string[];
  /** The server took no part of it because of its files. */
  isRefused?: boolean;
  /** Where it was to go, when it was an edit. */
  edit?: { parentMessageId: number | null; messageId: number; submissionId?: string };
}

/** Whether a stored request can be repeated as it is; one of an older page cannot. */
export function isRepeatable(request: Record<string, unknown> | undefined): boolean {
  return request?.protocol_version === PROTOCOL_VERSION;
}

/** Whether a returned wording was for this question, which may have had no saved id then. */
export const isEditOf = (
  edit: ReturnedMessage["edit"], { id, failedSubmissionId }: MessageItem,
) => edit !== undefined && (id === edit.messageId ||
  (failedSubmissionId !== undefined && failedSubmissionId === edit.submissionId));

/** For a composer that has not taken the first one yet. What is not all about one question goes
 *  to none. */
export function bothReturned(first: ReturnedMessage, next: ReturnedMessage): ReturnedMessage {
  const [before, now] = [first, next].map(({ content, attachments, missing, isRefused, edit }) =>
    JSON.stringify([content, attachments, missing, isRefused, edit?.messageId]));
  if (before === now) return next;
  return {
    sessionKey: next.sessionKey,
    content: [first.content, next.content].filter(Boolean).join("\n"),
    attachments: [...first.attachments, ...next.attachments],
    missing: [...first.missing, ...next.missing],
    isRefused: first.isRefused || next.isRefused,
    edit: first.edit?.messageId === next.edit?.messageId ? next.edit : undefined,
  };
}

export function returnedMessage(
  sessionKey: string,
  content: string,
  snapshot: MessageRequestSnapshot | undefined,
  attachments: MessageAttachment[],
  refusedItems: unknown,
): ReturnedMessage {
  const refused = refusedAttachmentIds(refusedItems);
  const isRefused = (item: MessageAttachment) => Boolean(item.id && refused.has(item.id));
  const { edited_message_id: messageId, parent_message_id: parentMessageId } =
    snapshot?.submissionRequest ?? {};
  return {
    sessionKey,
    content,
    attachments: attachments.filter((item) => !isRefused(item)),
    isRefused: true,
    missing: attachments.filter(isRefused).map((item) => item.filename ?? ""),
    ...(typeof messageId === "number"
      ? {
          edit: {
            messageId,
            submissionId: snapshot?.editedSubmissionId,
            parentMessageId: typeof parentMessageId === "number" ? parentMessageId : null,
          },
        }
      : {}),
  };
}

/**
 * A replayed snapshot keeps the turn's context (attachments, references,
 * parent, capability, config) but must not freeze the generation settings:
 * the user may have switched model or reply language since the original send.
 */
export function withCurrentGenerationSettings(
  snapshot: MessageRequestSnapshot,
  session: Pick<SessionEntry, "llmSelection">,
  language: string,
): MessageRequestSnapshot {
  return {
    ...snapshot,
    llmSelection: session.llmSelection,
    language,
  };
}

export function draftFailedSubmissionKey(): string {
  return `draft:${activeWorkspaceId() || "general"}`;
}

export function restoredFailedMessage(
  record: FailedSubmissionRecord,
  parentMessageId: number | null,
): MessageItem {
  const stored = record.requestSnapshot;
  const base: Record<string, unknown> =
    typeof stored === "object" && stored !== null
      ? (stored as Record<string, unknown>)
      : {};
  const snapshot = {
    ...base,
    content: record.content,
    enabledTools: base.enabledTools === null || Array.isArray(base.enabledTools)
      ? base.enabledTools : [],
    knowledgeBases: Array.isArray(base.knowledgeBases) ? base.knowledgeBases : [],
    language: typeof base.language === "string" ? base.language : "en",
  } as MessageRequestSnapshot;
  return {
    id: nextOptimisticId(),
    role: "user",
    content: record.content,
    capability: record.capability,
    parentMessageId,
    ...(snapshot.attachments?.length ? { attachments: snapshot.attachments } : {}),
    requestSnapshot: snapshot,
    failedSubmission: true,
    failedSubmissionNeedsReview: record.retryRequiresReview,
    failedSubmissionId: record.submissionId,
  };
}

/** The last message was never received by the server. */
export function isUnsent(session: SessionEntry): boolean {
  const tail = session.messages.at(-1);
  return (
    !session.isStreaming &&
    (session.status === "failed" || session.status === "rejected") &&
    tail?.role === "user" &&
    tail.failedSubmission === true
  );
}
