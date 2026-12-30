// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/features/chat/ChatStateAdapter.tsx.
/** What each event of a conversation changes in the state a page holds. */
import { extendAnswerText, finishAnswerText } from "../answer/display-text";
import { isAcademicEvent } from "./answered-by";
import { hasPendingAskUserInMessages } from "./ask-user-state";
import { filesTakenBy, type MessageAttachment } from "./attachments";
import {
  createSessionEntry,
  ensureSelectedSession,
  initialState,
  type ConversationSettings,
  type MessageItem,
  type MessageRequestSnapshot,
  type ProviderState,
  type QueuedMessage,
  type ResourceSelection,
  type SessionConfiguration,
  type SessionEntry,
  type SessionRuntimeStatus,
  type UnsentEdit,
} from "./conversation-state";
import type { FailedSubmissionRecord } from "./failed-submissions";
import { selectChildBranch } from "./message-branches";
import { nextOptimisticId } from "./optimistic-id";
import type { LLMSelection, StreamEvent } from "./protocol";
import type { CourseProposalUpdate, SessionCourseMeta } from "./session-course";
import { shouldAppendEventContent } from "./stream";
import {
  settleMessageTrace,
  traceSettleAction,
  type MessageTraceMetadata,
} from "./trace-memory";
import { reconcileTurnIds } from "./turn-reconcile";
import type { ConnectionProblem } from "./turn-report";
import { restoredFailedMessage } from "./unsent-message";
import { findQuestionsAgain, renameQuestions, runsInOtherVersion } from "./versions";
import type { WorkspaceMode } from "./workspace-mode";

function lastTurnOutcome(
  status: SessionRuntimeStatus | undefined,
  problem: ConnectionProblem | undefined,
) {
  if (problem === "connectionLost") return "interrupted" as const;
  if (status === "cancelled") return "stopped" as const;
  if (status === "failed" || status === "rejected") return "failed" as const;
  return "completed" as const;
}

export interface ConversationReducerOptions {
  /** The language answers are asked for. Read when it is needed, because it can change at any time. */
  responseLanguage: () => string;
  /** The interface's words for why a turn ended, kept in its answer. */
  problemText?: (problem: ConnectionProblem) => string;
}

/** A session as the server describes it. ``LOAD_SESSION`` applies it and
 *  selects the session; ``REVALIDATE_SESSION`` applies it in the background
 *  to a session the user is already viewing. With ``transcriptOnly`` it takes
 *  the messages and the chosen versions, and leaves the composer's settings:
 *  the learner may have changed those since the server last saw them. */
interface SessionSnapshot {
  key: string;
  sessionId: string;
  title?: string;
  messages: MessageItem[];
  activeTurnId?: string | null;
  status?: SessionRuntimeStatus;
  serverStatus?: SessionRuntimeStatus;
  tools?: string[];
  capability?: string | null;
  workspaceMode?: WorkspaceMode | null;
  knowledgeBases?: string[];
  llmSelection?: LLMSelection | null;
  masteryPathId?: string | null;
  masterySessionMode?: string | null;
  createTarget?: string | null;
  workspaceId?: string | null;
  personaSelection?: string;
  resourceSelection?: ResourceSelection;
  language?: string;
  selectedBranches?: Record<string, number>;
}

export type Action =
  | { type: "RESET_ACCOUNT" }
  /** For the conversation on screen. */
  | { type: "CHANGE_SETTINGS"; settings: Partial<ConversationSettings> }
  // A backend push belongs to the session that produced it, which may no
  // longer be the selected one.
  | { type: "SET_MASTERY_PATH_ID"; masteryPathId: string | null; key: string }
  | { type: "SET_MASTERY_SESSION_MODE"; mode: string | null; key: string }
  | { type: "SET_TM_COURSE"; key: string; course: SessionCourseMeta | null }
  | { type: "MERGE_COURSE_PROPOSAL_UPDATE"; key: string; update: CourseProposalUpdate }
  | { type: "SET_LANGUAGE"; lang: string }
  | {
      type: "ADD_USER_MSG";
      key: string;
      content: string;
      capability?: string | null;
      attachments?: MessageAttachment[];
      requestSnapshot?: MessageRequestSnapshot;
      parentMessageId?: number | null;
      failedSubmissionId?: string;
    }
  | { type: "SET_SUBMISSION_PERSISTENCE"; key: string; submissionId: string; saved: boolean }
  /** Takes away ``messageId``, or the last row when it is an answer. */
  | { type: "POP_LAST_ASSISTANT"; key: string; messageId?: number }
  | { type: "RESTORE_ASSISTANT"; key: string; message: MessageItem }
  | {
      type: "STREAM_START";
      key: string;
      startedAt: number;
      capability?: string | null;
      /** The question being answered; the last row when absent. */
      questionId?: number;
    }
  | { type: "QUEUE_MESSAGE"; key: string; message: QueuedMessage }
  | { type: "OFFER_QUEUED"; key: string; ids: string[]; turnId: string }
  | { type: "DROP_QUEUED"; key: string; ids: string[] }
  | { type: "SET_UNSENT_EDIT"; key: string; edit: UnsentEdit | null }
  | { type: "STREAM_TOUCH"; key: string }
  | { type: "STREAM_EVENT"; key: string; event: StreamEvent }
  /** Words of a turn that has ended here: they do not make it run again. */
  | { type: "ADD_REST_OF_ANSWER"; key: string; event: StreamEvent }
  | {
      type: "STREAM_END";
      key: string;
      status?: SessionRuntimeStatus;
      problem?: ConnectionProblem;
      turnId?: string | null;
      /** The turn never left this tab: the WebSocket could not connect, so
       *  the server never saw the user's message (#1594). */
      submissionFailed?: boolean;
    }
  | {
      type: "BIND_SERVER_SESSION";
      key: string;
      sessionId: string;
      turnId?: string | null;
    }
  | ({ type: "LOAD_SESSION" } & SessionSnapshot)
  | ({ type: "REVALIDATE_SESSION"; transcriptOnly?: boolean } & SessionSnapshot)
  | { type: "SELECT_SESSION"; key: string }
  | { type: "SET_SESSION_TITLE"; key: string; title: string }
  | {
      type: "RECONCILE_TURN";
      key: string;
      turnId?: string | null;
      userMessageId?: number | null;
      assistantMessageId?: number | null;
    }
  | { type: "REPLACE_SAVED_MESSAGE"; key: string; message: MessageItem }
  | {
      type: "SET_MESSAGE_TRACE";
      key: string;
      messageId: number;
      events: StreamEvent[];
      trace: MessageTraceMetadata;
    }
  | {
      type: "SETTLE_MESSAGE_TRACE";
      key: string;
      messageId: number;
      turnId: string | null;
    }
  | { type: "DELETE_TURN"; key: string; messageId: number }
  | { type: "DISCARD_FAILED_SUBMISSION"; key: string; messageId: number; submissionId: string }
  | { type: "REVIEW_FAILED_SUBMISSION"; key: string; submissionId: string }
  | {
      type: "NEW_SESSION";
      key: string;
      configuration?: SessionConfiguration;
    }
  | {
      type: "CONFIGURE_SESSION";
      key?: string;
      configuration: SessionConfiguration;
    }
  | { type: "ENSURE_DRAFT_SESSION"; key: string; failedRecords?: FailedSubmissionRecord[] }
  | {
      type: "SET_SELECTED_BRANCH";
      key: string;
      parentKey: string;
      childId: number;
    }
  | { type: "BUMP_SIDEBAR_REFRESH" };

/** The last message was admitted: its files are the conversation's now. */
function withFilesTaken(messages: MessageItem[], sessionId: string): MessageItem[] {
  const index = messages.findLastIndex((message) => message.role === "user");
  const { attachments, requestSnapshot } = messages[index] ?? {};
  if (!attachments?.some((item) => item.upload && !item.url)) return messages;
  const taken = filesTakenBy(sessionId, attachments);
  return messages.with(index, {
    ...messages[index],
    attachments: taken,
    ...(requestSnapshot ? { requestSnapshot: { ...requestSnapshot, attachments: taken } } : {}),
  });
}

function updateSessionQueue(
  state: ProviderState,
  key: string,
  update: (queue: QueuedMessage[]) => QueuedMessage[],
): ProviderState {
  const session = state.sessions[key];
  if (!session) return state;
  return {
    ...state,
    sessions: {
      ...state.sessions,
      [key]: { ...session, queuedMessages: update(session.queuedMessages ?? []) },
    },
  };
}

/** The queued messages a turn's loop just read (its ``user_input`` row). */
function readUserInputIds(event: StreamEvent): string[] {
  const metadata = event.metadata as { trace_kind?: string; user_inputs?: unknown } | undefined;
  if (metadata?.trace_kind !== "user_input" || !Array.isArray(metadata.user_inputs)) return [];
  return metadata.user_inputs
    .map((item) => String((item as { command_id?: unknown })?.command_id ?? ""))
    .filter(Boolean);
}

function updateSelectedSession(
  state: ProviderState,
  options: ConversationReducerOptions,
  updater: (session: SessionEntry) => SessionEntry,
): ProviderState {
  const current = ensureSelectedSession(state, options.responseLanguage);
  const key = state.selectedKey || current.key;
  const nextSession = updater(current);
  return {
    ...state,
    selectedKey: key,
    sessions: {
      ...state.sessions,
      [key]: nextSession,
    },
  };
}

function applySessionConfiguration(
  session: SessionEntry,
  configuration?: SessionConfiguration,
): SessionEntry {
  if (!configuration) return session;
  return {
    ...session,
    activeCapability:
      configuration.capability !== undefined
        ? configuration.capability
        : session.activeCapability,
    workspaceMode:
      configuration.workspaceMode !== undefined
        ? configuration.workspaceMode
        : session.workspaceMode,
    knowledgeBases:
      configuration.knowledgeBases !== undefined
        ? [...configuration.knowledgeBases]
        : session.knowledgeBases,
    masteryPathId:
      configuration.masteryPathId !== undefined
        ? configuration.masteryPathId
        : session.masteryPathId,
    masterySessionMode:
      configuration.masterySessionMode !== undefined
        ? configuration.masterySessionMode
        : session.masterySessionMode,
    workspaceId: configuration.workspaceId !== undefined ? configuration.workspaceId : session.workspaceId,
    enabledTools:
      configuration.enabledTools !== undefined
        ? [...configuration.enabledTools]
        : session.enabledTools,
    updatedAt: Date.now(),
  };
}

const MAX_CACHED_SESSIONS = 20;

/**
 * Keep at most ``MAX_CACHED_SESSIONS`` conversations in memory, dropping the
 * least recently touched first. Every way a conversation enters the map goes
 * through here — a new draft, one opened from history, a draft becoming a
 * session — so browsing a long history does not hold each one opened, with
 * its messages and traces, for the life of the tab. The one on screen and any
 * still streaming are never dropped; a dropped one is fetched again on open.
 */
function trimSessions(
  sessions: Record<string, SessionEntry>,
  keep: string | null,
): Record<string, SessionEntry> {
  const keys = Object.keys(sessions);
  if (keys.length <= MAX_CACHED_SESSIONS) return sessions;
  const evictable = keys
    .filter(
      (k) => k !== keep && sessions[k].status !== "running" && !sessions[k].isStreaming,
    )
    .sort((a, b) => sessions[a].updatedAt - sessions[b].updatedAt);
  const next = { ...sessions };
  for (const k of evictable.slice(0, keys.length - MAX_CACHED_SESSIONS)) delete next[k];
  return next;
}

/** Add an empty session under ``key`` and make it the selected one. */
function selectFreshDraft(
  state: ProviderState,
  options: ConversationReducerOptions,
  key: string,
  configuration?: SessionConfiguration,
): ProviderState {
  const nextSessions = trimSessions(
    {
      ...state.sessions,
      [key]: applySessionConfiguration(
        createSessionEntry(key, options.responseLanguage()),
        configuration,
      ),
    },
    key,
  );
  return { ...state, selectedKey: key, sessions: nextSessions };
}

function isSameTurnEvent(a: StreamEvent, b: StreamEvent): boolean {
  const aSeq = Number(a.seq || 0);
  const bSeq = Number(b.seq || 0);
  if (aSeq <= 0 || bSeq <= 0 || aSeq !== bSeq) return false;
  const aTurn = a.turn_id || "";
  const bTurn = b.turn_id || "";
  return Boolean(aTurn && bTurn && aTurn === bTurn);
}

/**
 * Whether ``event`` is already in ``events``. A turn's events arrive in seq
 * order, so the latest one of the same turn usually settles it at once; only
 * a replay of something older needs the full look. Scanning every event for
 * every new one made a long turn quadratic.
 */
function hasTurnEvent(events: StreamEvent[], event: StreamEvent): boolean {
  const seq = Number(event.seq || 0);
  const turn = event.turn_id || "";
  if (seq <= 0 || !turn) return false;
  for (let index = events.length - 1; index >= 0; index -= 1) {
    const other = events[index];
    const otherSeq = Number(other.seq || 0);
    if ((other.turn_id || "") !== turn || otherSeq <= 0) continue;
    if (otherSeq < seq) return false;
    break;
  }
  return events.some((other) => isSameTurnEvent(other, event));
}

export function createConversationReducer(
  options: ConversationReducerOptions,
): (state: ProviderState, action: Action) => ProviderState {
  return (state, action) => {
    const next = reduce(state, action, options);
    // Opening a conversation from history is how most of them enter memory.
    return action.type === "LOAD_SESSION" && next !== state
      ? { ...next, sessions: trimSessions(next.sessions, next.selectedKey) }
      : next;
  };
}

function reduce(
  state: ProviderState,
  action: Action,
  options: ConversationReducerOptions,
): ProviderState {
  if (action.type === "RESET_ACCOUNT") return initialState;
  switch (action.type) {
    case "CHANGE_SETTINGS":
      return updateSelectedSession(state, options, (session) => ({
        ...session,
        ...action.settings,
      }));
    case "SET_MASTERY_SESSION_MODE": {
      const target = state.sessions[action.key];
      if (!target) return state;
      return {
        ...state,
        sessions: {
          ...state.sessions,
          [action.key]: { ...target, masterySessionMode: action.mode },
        },
      };
    }
    case "SET_TM_COURSE": {
      const target = state.sessions[action.key];
      if (!target) return state;
      return {
        ...state,
        sessions: {
          ...state.sessions,
          [action.key]: { ...target, tmCourse: action.course },
        },
      };
    }
    case "MERGE_COURSE_PROPOSAL_UPDATE": {
      const target = state.sessions[action.key];
      if (!target) return state;
      const previous = target.courseProposalUpdates ?? {};
      return {
        ...state,
        sessions: {
          ...state.sessions,
          [action.key]: {
            ...target,
            courseProposalUpdates: {
              ...previous,
              [action.update.proposal_id]: {
                ...previous[action.update.proposal_id],
                ...action.update,
              },
            },
          },
        },
      };
    }
    case "SET_MASTERY_PATH_ID": {
      const target = state.sessions[action.key];
      if (!target) return state;
      return {
        ...state,
        sessions: {
          ...state.sessions,
          [action.key]: { ...target, masteryPathId: action.masteryPathId },
        },
      };
    }
    case "SET_LANGUAGE": {
      const nextSessions: Record<string, SessionEntry> = {};
      for (const [key, session] of Object.entries(state.sessions)) {
        nextSessions[key] = {
          ...session,
          language: action.lang,
        };
      }
      return {
        ...state,
        sessions: nextSessions,
      };
    }
    case "ADD_USER_MSG": {
      const session =
        state.sessions[action.key] ?? createSessionEntry(action.key, options.responseLanguage());
      const userId = nextOptimisticId();
      const parentId =
        action.parentMessageId === undefined ? null : action.parentMessageId;
      return {
        ...state,
        sessions: {
          ...state.sessions,
          [action.key]: {
            ...session,
            submissionBaseStatus: session.messages.some(message => message.failedSubmission)
              ? session.submissionBaseStatus
              : session.status,
            messages: [
              ...session.messages,
              {
                id: userId,
                role: "user",
                content: action.content,
                capability: action.capability || "",
                parentMessageId: parentId,
                ...(action.attachments?.length
                  ? { attachments: action.attachments }
                  : {}),
                ...(action.requestSnapshot
                  ? { requestSnapshot: action.requestSnapshot }
                  : {}),
                ...(action.failedSubmissionId
                  ? { failedSubmissionId: action.failedSubmissionId }
                  : {}),
              },
            ],
            selectedBranches: selectChildBranch(
              session.selectedBranches,
              parentId,
              userId,
            ),
            updatedAt: Date.now(),
          },
        },
      };
    }
    case "SET_SUBMISSION_PERSISTENCE": {
      const session = state.sessions[action.key];
      if (!session) return state;
      return {
        ...state,
        sessions: {
          ...state.sessions,
          [action.key]: {
            ...session,
            messages: session.messages.map((message) =>
              message.failedSubmissionId === action.submissionId
                ? { ...message, failedSubmissionNotSaved: !action.saved }
                : message),
          },
        },
      };
    }
    case "REVIEW_FAILED_SUBMISSION": {
      const session = state.sessions[action.key];
      if (!session) return state;
      return {
        ...state,
        sessions: {
          ...state.sessions,
          [action.key]: {
            ...session,
            messages: session.messages.map((message) =>
              message.failedSubmissionId === action.submissionId
                ? { ...message, failedSubmissionNeedsReview: true } : message),
          },
        },
      };
    }
    case "DISCARD_FAILED_SUBMISSION": {
      const session = state.sessions[action.key];
      if (!session || (session.isStreaming && !runsInOtherVersion(session))) return state;
      const target = session.messages.find(message =>
        message.id === action.messageId && message.role === "user" &&
        message.failedSubmission && message.failedSubmissionId === action.submissionId && action.messageId < 0);
      if (!target) return state;
      // Pending rows form a chain after server history. Removing an earlier
      // one must leave later recoverable submissions on the visible branch.
      const messages = session.messages
        .filter(message => message !== target)
        .map(message => message.parentMessageId === target.id
          ? { ...message, parentMessageId: target.parentMessageId ?? null }
          : message);
      const selectedBranches = { ...session.selectedBranches };
      const parentKey = String(target.parentMessageId ?? "null");
      if (selectedBranches[parentKey] === target.id) {
        const child = selectedBranches[String(target.id)];
        if (child !== undefined) selectedBranches[parentKey] = child;
        else delete selectedBranches[parentKey];
      }
      delete selectedBranches[String(target.id)];
      for (const [key, id] of Object.entries(selectedBranches)) {
        if (id === target.id) delete selectedBranches[key];
      }
      return {
        ...state,
        sessions: {
          ...state.sessions,
          [action.key]: {
            ...session, messages, selectedBranches,
            status: session.isStreaming || messages.some(message => message.failedSubmission)
              ? session.status : session.submissionBaseStatus,
            updatedAt: Date.now(),
          },
        },
      };
    }
    case "POP_LAST_ASSISTANT": {
      const session = state.sessions[action.key];
      if (!session || session.messages.length === 0) return state;
      const last = action.messageId === undefined
        ? session.messages[session.messages.length - 1]
        : session.messages.find((message) => message.id === action.messageId);
      if (last?.role !== "assistant") return state;
      return {
        ...state,
        sessions: {
          ...state.sessions,
          [action.key]: {
            ...session,
            messages: session.messages.filter((message) => message !== last),
            updatedAt: Date.now(),
          },
        },
      };
    }
    case "RESTORE_ASSISTANT": {
      // Revert an optimistic POP_LAST_ASSISTANT when the server rejects a
      // regenerate request (e.g. ``regenerate_busy``), so the user doesn't
      // silently lose their last reply.
      const session = state.sessions[action.key];
      if (!session) return state;
      const messages = [...session.messages];
      // Admission and transport failures can attach an error to the
      // optimistic placeholder before rollback. It is still the retry's
      // bubble, so discard it rather than leaving two assistant rows.
      const placeholder = messages[messages.length - 1];
      if (
        placeholder?.role === "assistant" &&
        typeof placeholder.id === "number" &&
        placeholder.id < 0
      ) {
        messages.pop();
      }
      messages.push(action.message);
      return {
        ...state,
        sessions: {
          ...state.sessions,
          [action.key]: {
            ...session,
            messages,
            updatedAt: Date.now(),
          },
        },
      };
    }
    case "QUEUE_MESSAGE":
      return updateSessionQueue(state, action.key, (queue) => [...queue, action.message]);
    case "OFFER_QUEUED":
      return updateSessionQueue(state, action.key, (queue) =>
        queue.map((queued) =>
          action.ids.includes(queued.id) ? { ...queued, offeredTo: action.turnId } : queued,
        ),
      );
    case "DROP_QUEUED":
      return updateSessionQueue(state, action.key, (queue) =>
        queue.filter((queued) => !action.ids.includes(queued.id)),
      );
    case "STREAM_START": {
      const session =
        state.sessions[action.key] ?? createSessionEntry(action.key, options.responseLanguage());
      const existing = session.messages ?? [];
      // A retry (or the next message) is underway, so the trailing user row
      // is being submitted again — drop the unsent marker for the attempt
      // in flight; a failing attempt re-flags it on STREAM_END (#1594).
      const flaggedTail = existing[existing.length - 1];
      const unflagged =
        flaggedTail?.role === "user" && flaggedTail.failedSubmission
          ? [
              ...existing.slice(0, -1),
              { ...flaggedTail, failedSubmission: false },
            ]
          : existing;
      // Chain the placeholder assistant onto whatever message currently
      // sits at the tip — this is normally the user row just added by
      // ADD_USER_MSG (possibly an optimistic negative id during an edit).
      const tip = unflagged.length > 0 ? unflagged[unflagged.length - 1] : null;
      return {
        ...state,
        sessions: {
          ...state.sessions,
          [action.key]: {
            ...session,
            isStreaming: true,
            status: "running",
            // Sequence numbers belong to one turn, not the conversation.
            // Reusing the previous turn's cursor when answering ask_user
            // makes the transport drop the new turn's reply and done frames.
            activeTurnId: null,
            lastSeq: 0,
            messages: [
              ...unflagged,
              {
                id: nextOptimisticId(),
                role: "assistant",
                content: "",
                rawContent: "",
                events: [],
                // Include connection and provider latency before the first frame (#1435).
                trace: { started_at: action.startedAt },
                capability: action.capability !== undefined
                  ? action.capability || ""
                  : session.activeCapability || "",
                parentMessageId: action.questionId ?? tip?.id ?? null,
              },
            ],
            updatedAt: Date.now(),
          },
        },
      };
    }
    case "SET_UNSENT_EDIT": {
      const session = state.sessions[action.key];
      if (!session || session.unsentEdit === action.edit) return state;
      return {
        ...state,
        sessions: { ...state.sessions, [action.key]: { ...session, unsentEdit: action.edit } },
      };
    }
    case "STREAM_TOUCH": {
      const session = state.sessions[action.key];
      if (!session) return state;
      return {
        ...state,
        sessions: {
          ...state.sessions,
          [action.key]: { ...session, updatedAt: Date.now() },
        },
      };
    }
    case "STREAM_EVENT": {
      // If the session entry has been removed (e.g., BIND_SERVER_SESSION
      // just renamed ``draft_X`` to a real id but a stray event still
      // targets the old key), drop the event rather than synthesise an
      // orphan session with no user message — that would scrub the
      // user's just-sent bubble from view.
      if (!state.sessions[action.key]) return state;
      const session = state.sessions[action.key];
      const msgs = [...session.messages];
      let last = msgs[msgs.length - 1];
      if (last?.role !== "assistant") {
        msgs.push({
          id: nextOptimisticId(),
          role: "assistant",
          content: "",
          rawContent: "",
          events: [],
          capability: session.activeCapability || "",
          parentMessageId: last?.id ?? null,
        });
        last = msgs[msgs.length - 1];
      }
      if (hasTurnEvent(last?.events || [], action.event)) {
        return state;
      }
      const events = [...(last?.events || []), action.event];
      const answeredBy =
        last?.answeredBy ?? (isAcademicEvent(action.event) ? "academic" : undefined);
      let rawContent = last?.rawContent ?? last?.content ?? "";
      let content = last?.content ?? "";
      if (shouldAppendEventContent(action.event)) {
        const delta = action.event.content;
        rawContent += delta;
        content = extendAnswerText(content, delta, rawContent, {
          capability: last?.capability || session.activeCapability || undefined,
          answeredBy,
          language: session.language,
        });
      }
      // Any other event (progress, tool rows, stage markers) leaves the text
      // alone, so it reuses the display string as-is. Re-deriving it here was
      // running the Chinese emphasis repair over the whole reply for events
      // that could not have changed a character of it.
      const capability = last?.capability || session.activeCapability || "";
      const read = readUserInputIds(action.event);
      msgs[msgs.length - 1] = {
        ...(last || { role: "assistant", content: "" }),
        content,
        rawContent,
        events,
        capability,
        ...(answeredBy ? { answeredBy } : {}),
      };
      return {
        ...state,
        sessions: {
          ...state.sessions,
          [action.key]: {
            ...session,
            messages: msgs,
            queuedMessages: read.length
              ? (session.queuedMessages ?? []).filter((queued) => !read.includes(queued.id))
              : session.queuedMessages,
            currentStage:
              action.event.type === "stage_start"
                ? action.event.stage
                : action.event.type === "stage_end"
                  ? ""
                  : session.currentStage,
            activeTurnId: action.event.turn_id || session.activeTurnId,
            lastSeq:
              action.event.turn_id &&
              action.event.turn_id !== session.activeTurnId
                ? action.event.seq || 0
                : Math.max(session.lastSeq, action.event.seq || 0),
            updatedAt: Date.now(),
          },
        },
      };
    }
    case "ADD_REST_OF_ANSWER": {
      const { key, event } = action;
      const session = state.sessions[key];
      // Another turn may have begun below it.
      const index = session?.messages.findLastIndex(({ role, events }) =>
        role === "assistant" && events?.some(({ turn_id }) => turn_id === event.turn_id)) ?? -1;
      if (!session || !event.turn_id || index < 0 || !shouldAppendEventContent(event)) return state;
      const answer = session.messages[index];
      const events = answer.events ?? [];
      // Read again since: a saved answer has it all, and one that is being written gets it all.
      if ((answer.id ?? 0) > 0 || session.activeTurnId === event.turn_id) return state;
      if (hasTurnEvent(events, event)) return state;
      const answeredBy =
        answer.answeredBy ?? (isAcademicEvent(event) ? "academic" : undefined);
      const rawContent = (answer.rawContent ?? answer.content) + event.content;
      const content = finishAnswerText(rawContent, {
        capability: answer.capability, answeredBy, language: session.language,
      });
      const end = events.findIndex(({ metadata }) => metadata?.turn_terminal);
      return {
        ...state,
        sessions: {
          ...state.sessions,
          [key]: {
            ...session,
            messages: session.messages.with(index, {
              ...answer, content, rawContent, ...(answeredBy ? { answeredBy } : {}),
              events: events.toSpliced(end < 0 ? events.length : end, 0, event),
            }),
          },
        },
      };
    }
    case "STREAM_END": {
      const ending = state.sessions[action.key];
      // A submission the server never received (#1594): drop the empty
      // STREAM_START placeholder so the failure cannot read as an assistant
      // reply that errored, and flag the optimistic user row as unsent
      // instead. The connection error surfaces next to the composer, retry
      // rides on the flagged row's request snapshot. Only this submission's
      // own optimistic row qualifies — a regenerate or ask_user reply that
      // cannot connect falls through to the standard failed handling below,
      // where its user row is a row the server already holds.
      if (action.submissionFailed && ending) {
        const messages = [...ending.messages];
        const placeholder = messages[messages.length - 1];
        const candidate =
          placeholder?.role === "assistant" &&
          !placeholder.content &&
          !(placeholder.events ?? []).length
            ? messages[messages.length - 2]
            : undefined;
        if (
          candidate?.role === "user" &&
          typeof candidate.id === "number" &&
          candidate.id < 0
        ) {
          messages.pop();
          messages[messages.length - 1] = {
            ...candidate,
            failedSubmission: true,
          };
          return {
            ...state,
            sessions: {
              ...state.sessions,
              [action.key]: {
                ...ending,
                messages,
                isStreaming: false,
                currentStage: "",
                status: action.status ?? "failed",
                lastTurnOutcome: lastTurnOutcome(action.status ?? "failed", action.problem),
                activeTurnId: null,
                updatedAt: Date.now(),
              },
            },
            sidebarRefreshToken: state.sidebarRefreshToken + 1,
          };
        }
      }
      // Settle the trailing line: during streaming the emphasis repair runs
      // only when a newline completes a line, so the last one is still raw.
      const settled = (() => {
        if (!ending?.messages?.length) return ending?.messages ?? [];
        const messages = [...ending.messages];
        const last = messages[messages.length - 1];
        if (last?.role !== "assistant") return messages;
        const raw = last.rawContent ?? last.content ?? "";
        const repaired = finishAnswerText(raw, {
          capability: last.capability,
          answeredBy: last.answeredBy,
          language: ending.language,
        });
        const trace =
          ending.isStreaming && last.trace?.started_at != null
            ? { ...last.trace, ended_at: Date.now() / 1000 }
            : last.trace;
        let events = last.events ?? [];
        if (
          ["cancelled", "failed", "rejected"].includes(action.status ?? "") &&
          !events.some((event) => event.type === "error" && event.metadata?.turn_terminal)
        ) {
          events = [...events, {
            type: "error",
            source: "transport",
            stage: "",
            turn_id: action.turnId ?? undefined,
            content: action.problem
              ? options.problemText?.(action.problem) ?? ""
              : events.findLast((event) => event.type === "error")?.content ?? "",
            timestamp: Date.now() / 1000,
            metadata: {
              turn_terminal: true, status: action.status, retryable: action.status !== "cancelled",
              ...(action.problem ? { problem: action.problem } : {}),
            },
          }];
        }
        if (repaired === last.content && trace === last.trace && events === last.events) return messages;
        messages[messages.length - 1] = { ...last, content: repaired, trace, events };
        return messages;
      })();
      const endedTurnId = action.turnId || ending?.activeTurnId || null;
      // A completed turn can still own an unanswered card (for example, a
      // replay/sentinel race). Keep its address so submit_user_reply can
      // reach the backend waiter instead of failing the visible card.
      const pendingAskUser =
        action.status === "completed" &&
        hasPendingAskUserInMessages(settled, endedTurnId);
      return {
        ...state,
        sessions: {
          ...state.sessions,
          [action.key]: {
            ...(state.sessions[action.key] ?? createSessionEntry(action.key, options.responseLanguage())),
            messages: settled,
            isStreaming: false,
            currentStage: "",
            // What the ended turn never read waits for the next one.
            queuedMessages: (ending?.queuedMessages ?? []).map((queued) =>
              queued.offeredTo ? { ...queued, offeredTo: null } : queued,
            ),
            status: action.status ?? "completed",
            lastTurnOutcome: lastTurnOutcome(action.status ?? "completed", action.problem),
            submissionBaseStatus: action.status ?? "completed",
            activeTurnId:
              action.status === "running" || pendingAskUser
                ? action.turnId ||
                  state.sessions[action.key]?.activeTurnId ||
                  null
                : null,
            updatedAt: Date.now(),
          },
        },
        sidebarRefreshToken: state.sidebarRefreshToken + 1,
      };
    }
    case "BIND_SERVER_SESSION": {
      const current =
        state.sessions[action.key] ?? createSessionEntry(action.key, options.responseLanguage());
      const targetKey = action.sessionId;
      const existing = state.sessions[targetKey];
      const merged: SessionEntry = {
        ...(existing ?? current),
        ...current,
        key: targetKey,
        boundFromKey: action.key === targetKey ? current.boundFromKey : action.key,
        sessionId: action.sessionId,
        messages: action.turnId
          ? withFilesTaken(current.messages, action.sessionId)
          : current.messages,
        sessionTitle: current.sessionTitle || existing?.sessionTitle || "",
        activeTurnId: action.turnId || current.activeTurnId,
        lastSeq:
          action.turnId && action.turnId !== current.activeTurnId
            ? 0
            : current.lastSeq,
        status: current.isStreaming ? "running" : current.status,
        updatedAt: Date.now(),
      };
      const nextSessions = { ...state.sessions };
      delete nextSessions[action.key];
      nextSessions[targetKey] = merged;
      const selectedKey =
        state.selectedKey === action.key ? targetKey : state.selectedKey;
      return {
        ...state,
        selectedKey,
        sessions: trimSessions(nextSessions, selectedKey),
        sidebarRefreshToken: state.sidebarRefreshToken + 1,
      };
    }
    case "SELECT_SESSION": {
      // Show a session we already hold in memory. No fetch, no spinner —
      // the pair to ``REVALIDATE_SESSION``, which refreshes it afterwards.
      if (!state.sessions[action.key]) return state;
      if (state.selectedKey === action.key) return state;
      return { ...state, selectedKey: action.key };
    }
    case "LOAD_SESSION":
    case "REVALIDATE_SESSION": {
      if (action.type === "REVALIDATE_SESSION") {
        // Second line of defence: ``loadSession`` already drops a revalidate
        // whose session went live, but the check belongs here too so no
        // background snapshot can ever clobber a streaming turn.
        const local = state.sessions[action.key];
        if (!local || local.isStreaming || local.status === "running") {
          return state;
        }
      }
      const existing =
        state.sessions[action.key] ??
        createSessionEntry(action.key, options.responseLanguage(), action.sessionId);
      const transcript = {
        messages: action.messages,
        queuedMessages: findQuestionsAgain(
          existing.queuedMessages, existing.messages, action.messages,
        ),
        isStreaming: (action.status || "idle") === "running",
        currentStage: "",
        activeTurnId: action.activeTurnId || null,
        // Loaded messages contain only a trace preview. Replay the live
        // turn from the start rather than trusting a cached cursor.
        lastSeq: 0,
        status: action.status || "idle",
        submissionBaseStatus: action.serverStatus ?? action.status ?? "idle",
        selectedBranches: action.selectedBranches ?? existing.selectedBranches,
        updatedAt: Date.now(),
      };
      if (action.type === "REVALIDATE_SESSION" && action.transcriptOnly) {
        return {
          ...state,
          sessions: { ...state.sessions, [action.key]: { ...existing, ...transcript } },
        };
      }
      return {
        ...state,
        selectedKey:
          action.type === "LOAD_SESSION" ? action.key : state.selectedKey,
        sessions: {
          ...state.sessions,
          [action.key]: {
            ...existing,
            key: action.key,
            sessionId: action.sessionId,
            sessionTitle:
              action.title !== undefined ? action.title : existing.sessionTitle,
            enabledTools: action.tools ?? existing.enabledTools,
            activeCapability:
              action.capability !== undefined
                ? action.capability
                : existing.activeCapability,
            workspaceMode:
              action.workspaceMode !== undefined
                ? action.workspaceMode
                : existing.workspaceMode,
            knowledgeBases: action.knowledgeBases ?? existing.knowledgeBases,
            llmSelection:
              action.llmSelection !== undefined
                ? action.llmSelection
                : existing.llmSelection,
            masteryPathId:
              action.masteryPathId !== undefined
                ? action.masteryPathId
                : existing.masteryPathId,
            masterySessionMode:
              action.masterySessionMode !== undefined
                ? action.masterySessionMode
                : existing.masterySessionMode,
            createTarget:
              action.createTarget !== undefined
                ? action.createTarget
                : existing.createTarget,
            workspaceId: action.workspaceId !== undefined ? action.workspaceId : existing.workspaceId,
            personaSelection:
              action.personaSelection !== undefined
                ? action.personaSelection
                : existing.personaSelection,
            resourceSelection:
              action.resourceSelection !== undefined
                ? action.resourceSelection
                : existing.resourceSelection,
            language: action.language ?? options.responseLanguage(),
            ...transcript,
          },
        },
      };
    }
    case "SET_SESSION_TITLE": {
      const session = state.sessions[action.key];
      if (!session) return state;
      return {
        ...state,
        sessions: {
          ...state.sessions,
          [action.key]: {
            ...session,
            sessionTitle: action.title,
            updatedAt: Date.now(),
          },
        },
        sidebarRefreshToken: state.sidebarRefreshToken + 1,
      };
    }
    case "RECONCILE_TURN": {
      // Swap the finished turn's optimistic (negative) message ids for the
      // persisted ids carried on the ``done`` event. This replaces the old
      // "refetch the whole session after every turn" reconcile, whose
      // hydrate + normalize + full re-render froze the tab for seconds on
      // long conversations.
      const session = state.sessions[action.key];
      if (!session) return state;
      const result = reconcileTurnIds(
        session.messages,
        session.selectedBranches,
        {
          turnId: action.turnId,
          userMessageId: action.userMessageId,
          assistantMessageId: action.assistantMessageId,
        },
      );
      if (!result.changed) return state;
      return {
        ...state,
        sessions: {
          ...state.sessions,
          [action.key]: {
            ...session,
            messages: result.messages,
            selectedBranches: result.selectedBranches,
            queuedMessages: renameQuestions(
              session.queuedMessages, session.messages, result.messages,
            ),
            updatedAt: Date.now(),
          },
        },
      };
    }
    case "REPLACE_SAVED_MESSAGE": {
      const session = state.sessions[action.key];
      if (!session || action.message.id == null) return state;
      const messages = session.messages.map((message) =>
        message.id === action.message.id && message.role === "assistant"
          ? {
              ...message,
              content: action.message.content,
              rawContent: action.message.rawContent,
              events: action.message.events,
              trace: action.message.trace,
            }
          : message,
      );
      return {
        ...state,
        sessions: {
          ...state.sessions,
          [action.key]: { ...session, messages, updatedAt: Date.now() },
        },
      };
    }
    case "SET_MESSAGE_TRACE": {
      const session = state.sessions[action.key];
      if (!session) return state;
      const messages = session.messages.map((message) =>
        message.id === action.messageId && message.role === "assistant"
          ? { ...message, events: action.events, trace: action.trace }
          : message,
      );
      return {
        ...state,
        sessions: {
          ...state.sessions,
          [action.key]: { ...session, messages, updatedAt: Date.now() },
        },
      };
    }
    case "SETTLE_MESSAGE_TRACE": {
      // The finished message trades its full event list for the compact
      // preview it keeps in memory. Done here, from the events the reducer
      // holds, rather than from a snapshot taken in the ``done`` handler: that
      // snapshot lags React's commit, and the last round's content, tool call
      // and card arrive in the same burst as ``done`` — a stale snapshot
      // settled the message on a trace without its card.
      const session = state.sessions[action.key];
      if (!session) return state;
      //
      // The compaction is deferred by one turn. The turn that just finished is
      // the one the reader is most likely to open, and trading its events for
      // a preview means the rows they were watching a second ago have to come
      // back from the server: the reasoning vanishes from the trace, the fetch
      // lands, and the whole block jumps. Keeping the newest turn whole costs
      // one turn's events and makes opening it instant; the turn before it is
      // compacted now instead, which is what bounds the memory.
      let changed = false;
      const messages = session.messages.map((message) => {
        const settleAction = traceSettleAction(message, action.messageId);
        if (settleAction === "skip") return message;
        changed = true;
        if (settleAction === "keep") {
          const settled = settleMessageTrace(
            message.events ?? [],
            action.turnId,
            message.trace,
          );
          return {
            ...message,
            // Measured now, over the full stream, exactly as before — only the
            // events are kept. ``truncated`` describes the preview that was
            // not taken, so leaving it set would send the reader on a fetch
            // for rows already in hand.
            trace: { ...settled.trace, truncated: false },
          };
        }
        return {
          ...message,
          ...settleMessageTrace(
            message.events ?? [],
            message.trace?.turn_id ?? "",
            message.trace,
          ),
        };
      });
      if (!changed) return state;
      return {
        ...state,
        sessions: {
          ...state.sessions,
          [action.key]: { ...session, messages, updatedAt: Date.now() },
        },
      };
    }
    case "SET_SELECTED_BRANCH": {
      const session = state.sessions[action.key];
      if (!session) return state;
      return {
        ...state,
        sessions: {
          ...state.sessions,
          [action.key]: {
            ...session,
            selectedBranches: {
              ...session.selectedBranches,
              [action.parentKey]: action.childId,
            },
            updatedAt: Date.now(),
          },
        },
      };
    }
    case "DELETE_TURN": {
      const session = state.sessions[action.key];
      if (!session) return state;
      const idx = session.messages.findIndex((m) => m.id === action.messageId);
      if (idx === -1) return state;
      const msg = session.messages[idx];
      const toRemove = new Set<number>();
      toRemove.add(idx);
      if (msg.role === "user") {
        if (
          idx + 1 < session.messages.length &&
          session.messages[idx + 1].role === "assistant"
        ) {
          toRemove.add(idx + 1);
        }
      } else if (msg.role === "assistant") {
        if (idx - 1 >= 0 && session.messages[idx - 1].role === "user") {
          toRemove.add(idx - 1);
        }
      }
      const nextMessages = session.messages.filter((_, i) => !toRemove.has(i));
      return {
        ...state,
        sessions: {
          ...state.sessions,
          [action.key]: {
            ...session,
            messages: nextMessages,
            isStreaming: false,
            status: "idle",
            updatedAt: Date.now(),
          },
        },
        sidebarRefreshToken: state.sidebarRefreshToken + 1,
      };
    }
    case "BUMP_SIDEBAR_REFRESH":
      return {
        ...state,
        sidebarRefreshToken: state.sidebarRefreshToken + 1,
      };
    case "NEW_SESSION":
      return selectFreshDraft(state, options, action.key, action.configuration);
    case "CONFIGURE_SESSION": {
      const key = action.key || state.selectedKey;
      if (!key) return state;
      const session = state.sessions[key];
      if (!session) return state;
      return {
        ...state,
        sessions: {
          ...state.sessions,
          [key]: applySessionConfiguration(session, action.configuration),
        },
      };
    }
    // A chat page's child effect can create and configure a draft before this
    // provider's mount effect runs. Hydrate that empty draft in place; never
    // replace its configuration or a URL-selected server session. Repeated
    // mount effects are harmless once the failed rows have been attached.
    case "ENSURE_DRAFT_SESSION": {
      const fresh = state.selectedKey && state.sessions[state.selectedKey]
        ? state
        : selectFreshDraft(state, options, action.key);
      const selectedKey = fresh.selectedKey;
      if (!selectedKey || !action.failedRecords?.length) return fresh;
      const selected = fresh.sessions[selectedKey];
      if (selected.sessionId || selected.messages.length) return fresh;
      const messages: MessageItem[] = [];
      for (const record of action.failedRecords) {
        messages.push(restoredFailedMessage(record, messages.at(-1)?.id ?? null));
      }
      return {
        ...fresh,
        sessions: {
          ...fresh.sessions,
          [selectedKey]: {
            ...selected,
            messages,
            status: "failed",
          },
        },
      };
    }
    default:
      return state;
  }
}

/** The conversations a page holds, for the parts that read and change them. */
export interface Conversations {
  /** Always the newest state, also inside a step. */
  get(): ProviderState;
  dispatch(action: Action): void;
  /** See `StepStore`. */
  step<R>(work: () => R): R;
}
