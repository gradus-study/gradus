// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/lib/session-api.ts.
/** What a conversation asks the server, apart from the turns themselves. */
import { browserReturnPath, loginHref } from "../account/return-url";
import { invalidateClientCache, withClientCache } from "../client-cache";
import { apiFetch, apiUrl, requestJson } from "../http/client";
import { fetchList } from "../http/try-again";
import { scopedUrl } from "../workspace";
import type { AnswerStepsServer } from "./answer-steps";
import { AttachmentsRefusedError, isAttachmentRefusal } from "./attachments";
import type { ConversationChangesServer } from "./conversation-changes";
import type { ConversationReaderServer } from "./conversation-reader";
import { uploadInlineFiles } from "./file-uploads";
import { normalizeMasteryMode, type MasteryMode } from "./mastery-mode";
import type { MessageSenderServer } from "./message-sender";
import {
  ConversationChangedError,
  SubmissionRecoveryError,
  type MessageTracePage,
  type SessionDetail,
  type SubmissionReplacementReceipt,
} from "./session-message";
import { studentToolsOf, type StudentTools } from "./web-search";

export type ConversationServer = ConversationReaderServer & ConversationChangesServer &
  AnswerStepsServer & MessageSenderServer;

export async function expectJson<T>(response: Response): Promise<T> {
  if (response.status === 401 && typeof window !== "undefined") {
    window.location.href = loginHref(browserReturnPath(window.location));
    return new Promise(() => {});
  }
  if (!response.ok) {
    throw new Error(`Request failed: ${response.status}`);
  }
  return response.json() as Promise<T>;
}

export async function getSession(
  sessionId: string,
  signal?: AbortSignal,
): Promise<SessionDetail> {
  const response = await apiFetch(apiUrl(`/api/sessions/${sessionId}`), {
    cache: "no-store",
    signal,
  });
  return expectJson<SessionDetail>(response);
}

export async function replaceSubmission(
  originalSubmissionId: string, request: Record<string, unknown>, signal?: AbortSignal,
  recovery?: { intent: "retry"; predecessorId?: string },
): Promise<SubmissionReplacementReceipt> {
  const { type: _type, protocol_version: _version, ...payload } = request;
  const response = await apiFetch(apiUrl(
    recovery ? "/api/sessions/submission-retry" : "/api/sessions/submission-replacement",
  ), {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      original_submission_id: originalSubmissionId, request: payload,
      ...(recovery ? {
        predecessor_submission_id: recovery.predecessorId,
      } : {}),
    }),
    signal,
  });
  if (response.status === 409) {
    const body = (await response.json().catch(() => null)) as
      { detail?: { code?: string; message?: string; attachments?: unknown } } | null;
    if (body?.detail?.code === "conversation_changed") {
      throw new ConversationChangedError(body.detail.message);
    }
    if (recovery && body?.detail?.code === "submission_recovery_pending") {
      throw new SubmissionRecoveryError("pending");
    }
    if (recovery && body?.detail?.code === "submission_recovery_review_required") {
      throw new SubmissionRecoveryError("review");
    }
    if (isAttachmentRefusal(body?.detail?.code)) {
      throw new AttachmentsRefusedError(body?.detail?.attachments);
    }
  }
  return expectJson<SubmissionReplacementReceipt>(response);
}

/** Fail closed when the configured backend cannot fence an uncertain send. */
export async function supportsSubmissionReplacement(signal?: AbortSignal): Promise<boolean> {
  try {
    return await withClientCache("session-store-capabilities", async () => {
      const response = await apiFetch(
        apiUrl("/api/sessions/capabilities"), { signal },
      );
      if (!response.ok) throw new Error("Session capabilities unavailable");
      const capabilities: unknown = await response.json();
      return typeof capabilities === "object" && capabilities !== null &&
        "submission_replacement" in capabilities && capabilities.submission_replacement === true;
    });
  } catch { return false; }
}

export async function updateSessionTitle(
  sessionId: string,
  title: string,
  workspaceId?: string,
): Promise<SessionDetail> {
  const response = await apiFetch(apiUrl(scopedUrl(`/api/sessions/${sessionId}`, workspaceId)), {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title }),
  });
  const data = await expectJson<{ session: SessionDetail }>(response);
  invalidateClientCache("sessions:");
  return data.session;
}

export async function getMessageTrace(
  sessionId: string,
  messageId: number,
  afterSeq = 0,
  signal?: AbortSignal,
): Promise<MessageTracePage> {
  const response = await apiFetch(
    apiUrl(
      `/api/sessions/${sessionId}/messages/${messageId}/events?after_seq=${afterSeq}&limit=500`,
    ),
    { cache: "no-store", signal },
  );
  return expectJson<MessageTracePage>(response);
}

export interface DeleteMessageResult {
  /** Little Tutor threads the server detached from the deleted messages. */
  detachedThreadIds: string[];
  /** Every message row the delete removed (a turn's user + assistant rows). */
  deletedMessageIds: number[];
}

export async function deleteMessage(
  sessionId: string,
  messageId: number,
): Promise<DeleteMessageResult> {
  const response = await apiFetch(
    apiUrl(`/api/sessions/${sessionId}/messages/${messageId}`),
    {
      method: "DELETE",
    },
  );
  const payload = await expectJson<{
    deleted: boolean;
    detached_thread_ids?: string[];
    deleted_message_ids?: number[];
  }>(response);
  // Older servers omit both lists. Keep the caller's own id as the only known
  // deleted row; never invent thread ids for a response that has none.
  return {
    detachedThreadIds: Array.isArray(payload.detached_thread_ids)
      ? payload.detached_thread_ids.filter(
          (threadId): threadId is string =>
            typeof threadId === "string" && threadId.length > 0,
        )
      : [],
    deletedMessageIds: Array.isArray(payload.deleted_message_ids)
      ? payload.deleted_message_ids.filter(
          (deletedId): deletedId is number =>
            typeof deletedId === "number" && Number.isFinite(deletedId),
        )
      : [messageId],
  };
}

export async function updateBranchSelection(
  sessionId: string,
  selectedBranches: Record<string, number>,
): Promise<void> {
  const response = await apiFetch(
    apiUrl(`/api/sessions/${sessionId}/branch-selection`),
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ selected_branches: selectedBranches }),
    },
  );
  await expectJson<{ selected_branches: Record<string, number> }>(response);
}

export async function readStudentTools(signal?: AbortSignal): Promise<StudentTools> {
  return studentToolsOf(await expectJson(await fetchList(apiUrl("/api/tools"), { signal })));
}

/** Resolves with the mode the conversation is in then. The server can refuse, as when there is
 *  nothing to study yet; the message of the error is its reason. */
export async function changeLearningMode(
  pathId: string, sessionId: string, mode: MasteryMode,
): Promise<MasteryMode> {
  const answer = await requestJson<{ mode: string }>(apiUrl(
    `/api/mastery-paths/topics/${encodeURIComponent(pathId)}/sessions/${
      encodeURIComponent(sessionId)}/mode`,
  ), {
    method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ mode }),
  });
  return normalizeMasteryMode(answer.mode);
}

/** The server this page came from. */
export const conversationServer: ConversationServer = {
  getSession,
  updateBranchSelection,
  getMessageTrace,
  replaceSubmission,
  supportsSubmissionReplacement,
  uploadInlineFiles,
  updateSessionTitle,
  deleteMessage,
};

export const turnSettingsServer = { readStudentTools, changeLearningMode };
