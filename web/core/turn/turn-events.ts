// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/features/chat/ChatStateAdapter.tsx.
/** What the server reports about a turn, applied to its conversation. */
import { isAttachmentRefusal } from "./attachments";
import type { ConversationReader } from "./conversation-reader";
import type { Conversations } from "./conversation-reducer";
import type { SessionRuntimeStatus } from "./conversation-state";
import { clearFailedSubmission, moveFailedSubmissions } from "./failed-submissions";
import { missedEarlierTurns } from "./message-branches";
import type { StreamEvent } from "./protocol";
import { courseProposalUpdateOf, sessionCourseMetaOf } from "./session-course";
import type { TurnConnections } from "./turn-connections";
import type { TurnReport } from "./turn-report";
import type { PendingSubmission, TurnRequests } from "./turn-requests";
import { returnedMessage, type ReturnedMessage } from "./unsent-message";

export interface TurnEventsOptions {
  conversations: Conversations;
  connections: TurnConnections;
  reader: ConversationReader;
  requests: TurnRequests;
  report: TurnReport;
  /** The composer takes this message back. */
  giveBack(message: ReturnedMessage): void;
}

export interface TurnEvents {
  receive(key: string, event: StreamEvent): void;
  /** Give this page's rows the ids a finished turn saved them under. Returns false when the turn
   *  reported none, which says nothing about other pages. */
  settleSavedRows(key: string, event: StreamEvent): boolean;
}

/** The server can write a conversation's title after its turn is over. It then sends it, but a
 *  connection lost in between misses that, so the list of conversations is read again. */
const LATE_TITLE_MS = 5_000;

/** The server took nothing on: the message is unsent, not answered with an error. */
const SUBMISSION_REFUSALS = new Set([
  "start_turn_rejected", "invalid_command", "invalid_json",
  "unsupported_protocol_version", "unknown_message_type",
]);
/** Refused before the server changed anything, so the answer that was there still holds. */
const HARMLESS_REFUSALS = new Set([
  "regenerate_busy", "conversation_changed", "regenerate_rejected", "nothing_to_regenerate",
  "start_turn_rejected",
]);

export function createTurnEvents(options: TurnEventsOptions): TurnEvents {
  const { conversations, connections, reader, requests, report, giveBack } = options;
  const { dispatch } = conversations;
  const sessionOf = (key: string) => conversations.get().sessions[key];
  const forgetCopies = ({ storageKey, sourceStorageKey, submissionId }: PendingSubmission) => {
    clearFailedSubmission(storageKey, submissionId);
    if (sourceStorageKey) clearFailedSubmission(sourceStorageKey, submissionId);
  };

  function settleSavedRows(key: string, event: StreamEvent): boolean {
    const meta = event.metadata as {
      user_message_id?: number;
      assistant_message_id?: number;
      parent_message_id?: number | null;
    } | null;
    const userMessageId = meta?.user_message_id ?? null;
    const assistantMessageId = meta?.assistant_message_id ?? null;
    const savedParentId = meta?.parent_message_id;
    if (userMessageId == null && assistantMessageId == null) return false;
    const session = sessionOf(key);
    if (
      userMessageId != null &&
      savedParentId !== undefined &&
      session &&
      (reader.hasMissedTurns(key) ||
        missedEarlierTurns(session.messages, userMessageId, savedParentId))
    ) {
      // The server put this message after turns sent from another page.
      reader.noteMissedTurns(key, userMessageId);
    }
    // Also after a failed turn, which can have saved the question: sending it again would
    // otherwise save it twice.
    dispatch({
      type: "RECONCILE_TURN", key, turnId: event.turn_id || null, userMessageId, assistantMessageId,
    });
    if (assistantMessageId != null) {
      dispatch({
        type: "SETTLE_MESSAGE_TRACE",
        key, messageId: assistantMessageId, turnId: event.turn_id || null,
      });
    }
    return true;
  }

  /** The server has taken the turn on, in a conversation that may be new. */
  function onAdmitted(key: string, event: StreamEvent): void {
    const meta = event.metadata as { session_id?: string; turn_id?: string } | undefined;
    const sessionId = meta?.session_id || event.session_id || "";
    const turnId = meta?.turn_id || event.turn_id || null;
    if (!sessionId) return;
    const session = sessionOf(key);
    if (turnId) {
      const sent = session?.messages.findLast((message) => message.role === "user");
      report.onNotice({ code: "filesTaken", sessionId, files: sent?.attachments ?? [] });
    }
    const pending = requests.submissions.get(key);
    if (pending) {
      const { storageKey, submissionId, visibleSubmissionIds } = pending;
      const isDraft = !session?.sessionId;
      const moved = isDraft ? moveFailedSubmissions(storageKey, sessionId, visibleSubmissionIds) : [];
      if (isDraft && moved.length < new Set(visibleSubmissionIds).size) {
        report.onProblem({ code: "unsentNotMoved" });
      }
      requests.submissions.delete(key);
      requests.submissions.set(sessionId, moved.includes(submissionId)
        ? { ...pending, sourceStorageKey: storageKey, storageKey: sessionId }
        : pending);
    }
    dispatch({ type: "BIND_SERVER_SESSION", key, sessionId, turnId });
    connections.move(key, sessionId);
  }

  /** The server has changed something about the conversation itself. It has saved that already, so
   *  this only shows what reading the conversation again would. */
  function onConversationNews(key: string, event: StreamEvent): void {
    const meta = event.metadata as {
      title?: string;
      mastery_path_id?: string;
      mastery_session_mode?: string;
      tm_course?: unknown;
      tm_course_proposal_update?: unknown;
      assistant_message_id?: number | string | null;
    } | undefined;
    const assistantMessageId = Number(meta?.assistant_message_id);
    if (meta?.assistant_message_id != null && Number.isFinite(assistantMessageId)) {
      settleSavedRows(key, event);
      const sessionId = sessionOf(key)?.sessionId;
      if (sessionId) {
        reader.read(sessionId, {
          revalidate: true,
          transcriptOnly: true,
          revealMessageId: assistantMessageId,
        }).catch(() => {});
      }
    }
    if (meta && "tm_course" in meta) {
      dispatch({ type: "SET_TM_COURSE", key, course: sessionCourseMetaOf(meta.tm_course) });
    }
    const update = courseProposalUpdateOf(meta?.tm_course_proposal_update);
    if (update) dispatch({ type: "MERGE_COURSE_PROPOSAL_UPDATE", key, update });
    // The tutor can change the path and the mode in the middle of a turn. The page has to follow:
    // they are the student's only sign of what the tutor is working on.
    if (typeof meta?.mastery_path_id === "string") {
      dispatch({
        type: "SET_MASTERY_PATH_ID", key, masteryPathId: meta.mastery_path_id.trim() || null,
      });
    }
    if (typeof meta?.mastery_session_mode === "string") {
      dispatch({
        type: "SET_MASTERY_SESSION_MODE", key, mode: meta.mastery_session_mode.trim() || null,
      });
    }
    const title = String(meta?.title || "").trim();
    // The list of conversations shows nothing about their courses.
    const aboutCourse = Boolean(
      meta && ("tm_course" in meta || "tm_course_proposal_update" in meta),
    );
    if (title) dispatch({ type: "SET_SESSION_TITLE", key, title });
    else if (!meta?.mastery_path_id && !aboutCourse) dispatch({ type: "BUMP_SIDEBAR_REFRESH" });
  }

  /** A stopped stream can differ from the saved answer when stopping and saving overlap, so the
   *  page shows the stored one. A stop can also end as a failure, when the server shuts down
   *  meanwhile; a failure the student did not ask for keeps what is on screen, to be retried.
   *  Returns whether it reads it. */
  function readStoppedAnswer(key: string, event: StreamEvent): boolean {
    const meta = event.metadata as {
      status?: string;
      assistant_message_id?: number | string | null;
    } | undefined;
    const status = String(meta?.status || "completed");
    const stopAsked = event.turn_id ? requests.stoppedTurns.delete(event.turn_id) : false;
    if (status !== "cancelled" && !(stopAsked && status !== "completed")) return false;
    const assistantMessageId = Number(meta?.assistant_message_id);
    if (meta?.assistant_message_id == null || !Number.isFinite(assistantMessageId)) return false;
    const sessionId = sessionOf(key)?.sessionId;
    if (sessionId) {
      reader.read(sessionId, {
        revalidate: true,
        transcriptOnly: true,
        revealMessageId: assistantMessageId,
      }).catch(() => {});
    }
    return true;
  }

  function onDone(key: string, event: StreamEvent): void {
    const meta = event.metadata as {
      status?: string;
      user_message_id?: number | string | null;
      assistant_message_id?: number | string | null;
    } | undefined;
    const status = String(meta?.status || "completed");
    // Only this message is known to have arrived. Earlier unsent ones keep their copies.
    const pending = requests.submissions.get(key);
    if (pending && meta?.user_message_id != null) forgetCopies(pending);
    requests.submissions.delete(key);
    requests.previousAnswers.delete(key);
    dispatch({
      type: "STREAM_END",
      key, status: status as SessionRuntimeStatus, turnId: event.turn_id || null,
    });
    connections.finish(key);
    setTimeout(() => dispatch({ type: "BUMP_SIDEBAR_REFRESH" }), LATE_TITLE_MS);
    // Without the saved ids a message cannot be edited, nor its versions switched. Reading the
    // whole conversation for them would redraw all of it after every turn, so that is only for a
    // server that does not report them.
    const settled = settleSavedRows(key, event);
    if (readStoppedAnswer(key, event)) return;
    if (settled || status !== "completed") return;
    const sessionId = sessionOf(key)?.sessionId;
    // Failing to is no harm: what is on screen stays usable.
    if (sessionId) {
      reader.read(sessionId, { revalidate: true, transcriptOnly: true }).catch(() => {});
    }
  }

  function onNews(key: string, event: StreamEvent): void {
    const meta = event.metadata as {
      turn_terminal?: boolean; reason?: string; status?: string; attachments?: unknown;
    } | undefined;
    if (event.type !== "error" || !meta?.turn_terminal) {
      dispatch({ type: "STREAM_EVENT", key, event });
      return;
    }
    const reason = String(meta.reason || "");
    const pending = requests.submissions.get(key);
    // An edit can be refused for the same reason as a new answer. Only the edit has a text to keep,
    // as an unsent message.
    const editRefused = reason === "conversation_changed" && pending !== undefined;
    const filesRefused = isAttachmentRefusal(reason);
    const submissionFailed = editRefused || filesRefused || SUBMISSION_REFUSALS.has(reason);
    const isOpen = key === conversations.get().selectedKey;
    // In a conversation that is not open the message stays there, unsent.
    const refused = filesRefused && isOpen ? pending : undefined;

    // A refusal is not an answer. The empty one that stands for it goes when the turn ends.
    if (!submissionFailed) dispatch({ type: "STREAM_EVENT", key, event });
    if (reason === "unsupported_protocol_version") report.onNotice({ code: "pageOutdated" });
    // The composer says by itself which files are missing from what it gets back.
    else if ((submissionFailed && !refused) ||
        reason === "regenerate_busy" || reason === "conversation_changed") {
      report.onProblem({ code: "refused", message: event.content });
    }
    if (reason === "conversation_changed") reader.noteMissedTurns(key);

    const previous = filesRefused || HARMLESS_REFUSALS.has(reason)
      ? requests.previousAnswers.get(key)
      : undefined;
    if (previous) dispatch({ type: "RESTORE_ASSISTANT", key, message: previous });
    requests.previousAnswers.delete(key);
    // The browser's copy stays: an error does not prove that the message was saved. Reading the
    // conversation does, by the id the message was sent under.
    requests.submissions.delete(key);
    dispatch({
      type: "STREAM_END",
      key,
      // An answer that was put back is as it was before.
      status: previous && !submissionFailed
        ? sessionOf(key)?.submissionBaseStatus ?? "completed"
        : String(meta.status || "failed") as SessionRuntimeStatus,
      turnId: event.turn_id || null,
      submissionFailed,
    });
    // The server reports the end of every turn that ran, but has nothing to end for a request it
    // refused; the connection itself reports those.
    const connection = connections.get(key);
    if (connection && event.turn_id && event.source !== "transport") {
      connections.noteEnding(key, connection.client);
    }
    const row = refused && sessionOf(key)?.messages.find(
      (message) => message.failedSubmissionId === refused.submissionId);
    if (!refused || row?.id === undefined) return;
    forgetCopies(refused);
    dispatch({
      type: "DISCARD_FAILED_SUBMISSION",
      key, messageId: row.id, submissionId: refused.submissionId,
    });
    giveBack(returnedMessage(
      key, row.content, row.requestSnapshot, row.attachments ?? [],
      meta.attachments,
    ));
  }

  return {
    receive(key, event) {
      if (event.type === "session") onAdmitted(key, event);
      else if (event.type === "session_meta") onConversationNews(key, event);
      else if (event.type === "done") onDone(key, event);
      else onNews(key, event);
    },
    settleSavedRows,
  };
}
