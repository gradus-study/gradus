// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/features/chat/ChatStateAdapter.tsx.
/** What an interface shows of the conversations a page holds. */
import { isFailedTurnVisible } from "./chat-resend";
import {
  ensureSelectedSession,
  type ChatState,
  type ProviderState,
  type QueuedMessage,
  type SessionEntry,
  type SessionRuntimeStatus,
  type UnsentEdit,
} from "./conversation-state";
import { isUnsent } from "./unsent-message";
import { belongsTo, messagesInView, runsInOtherVersion } from "./versions";

function describeQueue(session: SessionEntry): QueuedMessage[] {
  const { queuedMessages = [] } = session;
  if (!queuedMessages.length) return queuedMessages;
  const inView = messagesInView(session);
  return queuedMessages.map((queued) => {
    if (belongsTo(queued, inView)) return queued;
    return belongsTo(queued, session.messages)
      ? { ...queued, isForOtherVersion: true } : { ...queued, isQuestionGone: true };
  });
}

function describeUnsentEdit({ unsentEdit, messages }: SessionEntry): UnsentEdit | null {
  // Reading the conversation again can give the question another id.
  const id = unsentEdit && messages.find((message) => message.id === unsentEdit.questionId ||
    (unsentEdit.submissionId !== undefined &&
      message.failedSubmissionId === unsentEdit.submissionId))?.id;
  if (!unsentEdit || typeof id !== "number") return null;
  return id === unsentEdit.questionId ? unsentEdit : { ...unsentEdit, questionId: id };
}

/** The open conversation; an empty one when there is none. */
export function describeOpenConversation(state: ProviderState, language: () => string): ChatState {
  const session = ensureSelectedSession(state, language);
  const tail = session.messages.at(-1);
  const unsentTail = tail?.role === "user" ? tail : undefined;
  return {
    sessionKey: session.key,
    boundFromKey: session.boundFromKey ?? null,
    sessionId: session.sessionId,
    sessionTitle: session.sessionTitle,
    enabledTools: session.enabledTools,
    activeCapability: session.activeCapability,
    workspaceMode: session.workspaceMode,
    knowledgeBases: session.knowledgeBases,
    llmSelection: session.llmSelection,
    masteryPathId: session.masteryPathId,
    masterySessionMode: session.masterySessionMode,
    tmCourse: session.tmCourse,
    courseProposalUpdates: session.courseProposalUpdates,
    createTarget: session.createTarget,
    workspaceId: session.workspaceId,
    personaSelection: session.personaSelection,
    answerBy: session.answerBy,
    resourceSelection: session.resourceSelection,
    messages: session.messages,
    isStreaming: session.isStreaming,
    currentStage: session.currentStage,
    language: language(),
    selectedBranches: session.selectedBranches,
    queuedMessages: describeQueue(session),
    isOtherVersionRunning: runsInOtherVersion(session),
    unsentEdit: describeUnsentEdit(session),
    lastTurnFailed: isFailedTurnVisible(
      session.messages, session.selectedBranches, session.status, session.isStreaming,
    ),
    lastTurnOutcome: session.lastTurnOutcome,
    submissionFailed: isUnsent(session),
    submissionNeedsReview: unsentTail?.failedSubmissionNeedsReview === true,
    submissionNotSaved: unsentTail?.failedSubmissionNotSaved === true,
  };
}

export interface RunningConversation {
  sessionId: string;
  status: SessionRuntimeStatus;
  activeTurnId: string | null;
  updatedAt: number;
}

/** The saved conversations with a running turn, by their id. */
export function runningConversations(
  sessions: ProviderState["sessions"],
): Record<string, RunningConversation> {
  const running: Record<string, RunningConversation> = {};
  for (const { sessionId, status, activeTurnId, updatedAt } of Object.values(sessions)) {
    if (sessionId && status === "running") {
      running[sessionId] = { sessionId, status, activeTurnId, updatedAt };
    }
  }
  return running;
}
