// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/features/chat/ChatStateAdapter.tsx.
/** The state of the conversations a page holds: their messages, settings and running turn. */
import type { AnsweredBy } from "./answered-by";
import type { MessageAttachment } from "./attachments";
import type { BookReferencePayload } from "./book-references";
import type { LLMSelection, StreamEvent } from "./protocol";
import type { CourseProposalUpdate, SessionCourseMeta } from "./session-course";
import type { OrphanedFailedTurn } from "./session-message";
import type { MessageTraceMetadata } from "./trace-memory";
import type { WorkspaceMode } from "./workspace-mode";
import { activeWorkspaceId } from "../workspace";

export type SessionRuntimeStatus =
  "idle" | "running" | "completed" | "failed" | "cancelled" | "rejected";
export type LastTurnOutcome = "completed" | "failed" | "stopped" | "interrupted";

export type HistoryReferencePayload = string[];

export type QuestionNotebookReferencePayload = number[];

export interface SendMessageOptions {
  displayUserMessage?: boolean;
  persistUserMessage?: boolean;
  requestSnapshotOverride?: MessageRequestSnapshot;
  /** Internal resend identity: reuse the original server correlation token. */
  retrySubmissionId?: string;
  replacesSubmissionId?: string;
  replacementRootSubmissionId?: string;
  replacedMessageId?: number;
  bookReferences?: BookReferencePayload[];
  /** Edit-branching: when set, the new user message is inserted as a
   *  sibling under this parent rather than appended to the session tail.
   *  ``null`` means "explicitly attach to the session root". */
  parentMessageId?: number | null;
  /** The saved user message this one replaces, for an edit or a retry. The
   *  turns after that message are discarded; a send without it never
   *  discards any. */
  editedMessageId?: number;
  /** The same as in the snapshot. */
  editedSubmissionId?: string;
  /** Only for an edit whose page rows had to be looked up first; see
   *  ``newestSeenBelow``. Otherwise worked out when the edit is sent. */
  newestSeenMessageId?: number;
  /** Which mastery question this message is answering. Set when the message
   *  came from a question card, so the backend can commit the answer to the
   *  engine before the tutor's first token instead of pairing a bare "C"
   *  with a question from scrollback. */
  masteryAnswer?: { question_id: string; text: string } | null;
  /** Which mastery question this message drops. Set when the learner used the
   *  card's skip control, so the engine is clear of it before the tutor's
   *  first ``mastery_status`` — otherwise the next ``mastery_quiz`` simply
   *  re-presents the question they just declined. */
  masterySkip?: { question_id: string } | null;
  /** Run this one turn in another mode without switching the conversation's
   *  own mode. Recorded in the turn's snapshot, so a regenerate runs in it
   *  again. */
  capability?: string;
}

export type SendMessage = (
  content: string,
  attachments?: MessageAttachment[],
  config?: Record<string, unknown>,
  historyReferences?: HistoryReferencePayload,
  options?: SendMessageOptions,
  questionNotebookReferences?: QuestionNotebookReferencePayload,
  persona?: string,
) => void;

/** Per-conversation narrowing of the workspace's skill and MCP selections.
 *  Both lists are intersected with what the workspace allows, never added to
 *  it, so a conversation can only ever reach less than its workspace. */
export interface ResourceSelection {
  skills: string[];
  mcp: string[];
}

export function emptyResourceSelection(): ResourceSelection {
  return { skills: [], mcp: [] };
}

/**
 * A message sent while a turn was still running.
 *
 * Text-only messages are offered to the running turn (``user_input``), whose
 * agent loop reads them at its next step boundary — after the tool call or
 * model output in flight — and steers by them. Whatever the turn never reads
 * (it ended first, its mode has no steps, or the message carries attachments
 * or references) is sent as the next turn, in order, once the turn ends.
 */
export interface QueuedMessage {
  /** Also the command id it is offered to the running turn under. */
  id: string;
  content: string;
  /** The send it becomes as a turn of its own. */
  send: Parameters<SendMessage>;
  /** Text only, so the running turn can take it. */
  steerable: boolean;
  /** The turn it was offered to; null until offered. */
  offeredTo: string | null;
  /** The question it was written under, which tells the version it is for. */
  question?: { id: number; submissionId?: string };
  /** It is for a version that is not on screen, and waits until that is. */
  isForOtherVersion?: boolean;
  /** Its question is no longer in the conversation, so it cannot be sent, only removed. */
  isQuestionGone?: boolean;
}

/** Another wording of a question that was not sent, because the student went to another
 *  conversation meanwhile. */
export interface UnsentEdit {
  questionId: number;
  submissionId?: string;
  text: string;
}

export interface ChatState {
  /** Local identity, available before the backend assigns a session ID. */
  sessionKey: string;
  /** The draft key this entry had before the server bound it to a session.
   *  Lets per-conversation UI state (the viewer's tabs) follow the draft
   *  across the re-key instead of mistaking it for leaving the draft. */
  boundFromKey?: string | null;
  sessionId: string | null;
  sessionTitle: string;
  enabledTools: string[];
  activeCapability: string | null;
  /** Stable product surface; per-turn capability selection is orthogonal. */
  workspaceMode: WorkspaceMode | null;
  knowledgeBases: string[];
  llmSelection: LLMSelection | null;
  /** Persistent mastery state associated with this conversation. */
  masteryPathId: string | null;
  /** Create mode: the artifact kind ("skill" | "persona") this conversation
   *  is authoring, or null outside create mode. Sent on every turn (never
   *  reset after send — only an explicit removal or mode change clears it)
   *  and persisted on the session. */
  createTarget: string | null;
  /** What this mastery conversation is for — "outline" | "study" | "review".
   *  Durable like the path id and decided when the conversation is opened: it
   *  picks the tutor's prompt block and narrows its tool surface, so a session
   *  that changed it mid-way would hand itself tools its kind withholds. */
  masterySessionMode: string | null;
  /** The conversation's course as the last `SESSION_META {tm_course}` frame
   *  stated it. Undefined until a frame arrives; the course REST
   *  view stays the source of truth after a reload. */
  tmCourse?: SessionCourseMeta | null;
  /** Late course-name suggestions by proposal id
   *  (`SESSION_META {tm_course_proposal_update}`). */
  courseProposalUpdates?: Record<string, CourseProposalUpdate>;
  workspaceId: string | null;
  /** Session-level persona preference; "" = Default (no persona). Applies
   *  to every following message until changed (persisted on the session). */
  personaSelection: string;
  /** Who answers this conversation instead of DeepTutor: `subagent:<name>`;
   *  null when DeepTutor does. Sent with every turn and
   *  kept on the session, so it holds until the learner hands it back. */
  answerBy: string | null;
  /** Skills and MCP servers this conversation narrowed itself to. Empty means
   *  inherit — everything the workspace allows — which is what a conversation
   *  that never opened the pickers keeps sending. */
  resourceSelection: ResourceSelection;
  messages: MessageItem[];
  isStreaming: boolean;
  currentStage: string;
  language: string;
  /** Edit-branching: keyed by stringified parent_message_id (or "null"
   *  for the root). Empty means "default to latest sibling everywhere". */
  selectedBranches: Record<string, number>;
  /** True when the last turn ended in a failure (not a user cancel) and
   *  the session is no longer streaming. Drives the Resend affordance. */
  lastTurnFailed: boolean;
  lastTurnOutcome: LastTurnOutcome;
  /** True when the tail of the transcript is a user row the server never
   *  accepted (#1594). Drives the composer-adjacent error banner; the
   *  error must not render as an assistant reply. */
  submissionFailed: boolean;
  /** The text was recovered without its attachments or other request context. */
  submissionNeedsReview: boolean;
  /** No browser storage accepted even the text. Copy before leaving this tab. */
  submissionNotSaved: boolean;
  /** Messages sent while a turn ran, oldest first. */
  queuedMessages: QueuedMessage[];
  /** The turn that runs is not in the version on screen. */
  isOtherVersionRunning: boolean;
  unsentEdit: UnsentEdit | null;
}

/** What the next questions in a conversation are asked with. */
export type ConversationSettings = Pick<
  ChatState,
  | "enabledTools" | "activeCapability" | "knowledgeBases" | "llmSelection" | "masteryPathId"
  | "masterySessionMode" | "personaSelection" | "answerBy" | "resourceSelection" | "createTarget"
> & Pick<SessionEntry, "webSearch">;

export interface SessionConfiguration {
  capability?: string | null;
  workspaceMode?: WorkspaceMode | null;
  knowledgeBases?: string[];
  masteryPathId?: string | null;
  masterySessionMode?: string | null;
  createTarget?: string | null;
  workspaceId?: string | null;
  enabledTools?: string[];
}

export interface MessageRequestSnapshot {
  /** Exact first-send command: retry identities must never acquire new inputs. */
  submissionRequest?: Record<string, unknown>;
  /** Durable edit intent; replay the exact reserved wire request after a lost acknowledgement. */
  replacesSubmissionId?: string;
  replacementRootSubmissionId?: string;
  replacementRequest?: Record<string, unknown>;
  /** The question this is a new wording of, whose id on this page can be a temporary one. */
  editedSubmissionId?: string;
  resourceSelection?: ResourceSelection;
  content: string;
  capability?: string | null;
  workspaceMode?: WorkspaceMode | null;
  workspaceId?: string | null;
  /** `null` leaves them to the student's own choice; an empty list is none at all. */
  enabledTools: string[] | null;
  knowledgeBases: string[];
  language: string;
  attachments?: MessageAttachment[];
  config?: Record<string, unknown>;
  historyReferences?: HistoryReferencePayload;
  questionNotebookReferences?: QuestionNotebookReferencePayload;
  bookReferences?: BookReferencePayload[];
  masteryPathId?: string;
  masterySessionMode?: string;
  masteryAnswer?: { question_id: string; text: string };
  masterySkip?: { question_id: string };
  persona?: string;
  createTarget?: string | null;
  llmSelection?: LLMSelection | null;
  /** `capability` ran for this turn only (see SendMessageOptions.capability). */
  capabilityOnce?: boolean;
}

export interface MessageItem {
  id?: number;
  role: "user" | "assistant" | "system";
  content: string;
  /** A durable, quiet draft line the transcript keeps but the model history may
   *  pass through (the server stores it as a `system` row with this metadata). */
  draftNotice?: DraftNotice;
  /** Original model text accumulated during a live stream. Kept separate from
   * `content`, which may be Markdown-normalized for display. */
  rawContent?: string;
  capability?: string;
  answeredBy?: AnsweredBy;
  events?: StreamEvent[];
  attachments?: MessageAttachment[];
  requestSnapshot?: MessageRequestSnapshot;
  trace?: MessageTraceMetadata;
  /** Edit-branching: id of the message this row continues. */
  parentMessageId?: number | null;
  /** This submission never reached the server (#1594). Rendered with an
   *  "unsent" marker; its requestSnapshot drives the retry. */
  failedSubmission?: boolean;
  failedSubmissionNeedsReview?: boolean;
  failedSubmissionNotSaved?: boolean;
  failedSubmissionId?: string;
  /** A backend failure with a saved user row and no assistant reply (#1570). */
  orphanedFailedTurn?: OrphanedFailedTurn;
}

/** The draft events the planning conversation shows as one quiet line. */
export interface DraftNotice {
  kind: "draft_edit_summary" | "draft_abandoned" | "draft_restored";
  pathId: string;
  version: number;
  /** draft_restored: the version the learner restored from. */
  restoredFrom?: number;
}

export interface SessionEntry extends Omit<ChatState, "sessionKey"> {
  key: string;
  status: SessionRuntimeStatus;
  /** What the student has chosen here; without it the last question sent counts. Only for an
   *  interface that leaves the tools to the core. */
  webSearch?: boolean;
  /** Runtime status underneath locally restored unsent messages. */
  submissionBaseStatus: SessionRuntimeStatus;
  activeTurnId: string | null;
  lastSeq: number;
  updatedAt: number;
  /** Edit-branching: maps a parent_message_id (stringified, or "null" for
   *  the session root) to the chosen child id at that branch point. */
  selectedBranches: Record<string, number>;
}

export interface ProviderState {
  selectedKey: string | null;
  sessions: Record<string, SessionEntry>;
  sidebarRefreshToken: number;
}

export const initialState: ProviderState = {
  selectedKey: null,
  sessions: {},
  sidebarRefreshToken: 0,
};

export function createSessionEntry(
  key: string,
  /** The language answers are asked for now. */
  language: string,
  sessionId: string | null = null,
): SessionEntry {
  return {
    key,
    sessionId,
    sessionTitle: "",
    enabledTools: [],
    ...(sessionId ? {} : { webSearch: true }),
    activeCapability: null,
    workspaceMode: null,
    knowledgeBases: [],
    llmSelection: null,
    masteryPathId: null,
    masterySessionMode: null,
    createTarget: null,
    workspaceId: activeWorkspaceId() || null,
    personaSelection: "",
    answerBy: null,
    resourceSelection: emptyResourceSelection(),
    messages: [],
    isStreaming: false,
    currentStage: "",
    language,
    status: "idle",
    submissionBaseStatus: "idle",
    activeTurnId: null,
    lastSeq: 0,
    updatedAt: Date.now(),
    selectedBranches: {},
    lastTurnFailed: false,
    lastTurnOutcome: "completed",
    submissionFailed: false,
    submissionNeedsReview: false,
    submissionNotSaved: false,
    queuedMessages: [],
    isOtherVersionRunning: false,
    unsentEdit: null,
  };
}

export function ensureSelectedSession(
  state: ProviderState,
  responseLanguage: () => string,
): SessionEntry {
  if (state.selectedKey && state.sessions[state.selectedKey]) {
    return state.sessions[state.selectedKey];
  }
  return createSessionEntry("draft", responseLanguage());
}
