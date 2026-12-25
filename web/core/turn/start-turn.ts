// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/features/chat/model/start-turn.ts.
import type {
  BookReference,
  LLMSelection,
  MasteryCardAnswer,
  MasteryCardSkip,
  StartTurnCommand,
} from "@/contracts/generated/turn-protocol";

export interface StartTurnInput {
  workspaceId?: string | null;
  content: string;
  clientSubmissionId?: string | null;
  capability?: string | null;
  sessionId?: string | null;
  tools?: string[] | null;
  knowledgeBases?: string[];
  language?: string | null;
  capabilityConfig?: Record<string, unknown>;
  allowedCapabilityConfigKeys?: readonly string[];
  attachments?: StartTurnCommand["attachments"];
  historyReferences?: string[];
  questionNotebookReferences?: number[];
  bookReferences?: BookReference[];
  skills?: string[];
  mcp?: string[];
  persona?: string | null;
  llmSelection?: LLMSelection | null;
  workspaceMode?: string | null;
  masteryPathId?: string | null;
  masterySessionMode?: string | null;
  /** Create mode: the artifact kind this turn authors towards, or null when
   *  off. Sent on every turn, unlike most fields here which are omitted to
   *  preserve the session's value. */
  createTarget?: string | null;
  masteryPathLeaseManaged?: boolean;
  masteryAnswer?: MasteryCardAnswer | null;
  masterySkip?: MasteryCardSkip | null;
  parentMessageId?: number | null;
  /** The saved user message this turn replaces. Only an edit or a retry sets
   *  it: it discards the turns after that message. */
  editedMessageId?: number;
  /** With an edit: the newest saved message this page holds among those the
   *  edit discards. The server refuses the edit when there are newer ones. */
  newestSeenMessageId?: number;
  persistUserMessage?: boolean;
  regenerate?: boolean;
  regeneratedFromMessageId?: number | null;
  supersededTurnId?: string | null;
  followupQuestionContext?: Record<string, unknown> | null;
  selectionTutorContext?: Record<string, unknown> | null;
  subagentConsultBudget?: number | null;
  /** Hand the turn to a connected agent: `subagent:<name>`. */
  answerBy?: string | null;
  autoRoute?: boolean | null;
  /** Run `capability` for this turn only; the session keeps its own mode. */
  capabilityOnce?: boolean;
}

export interface LegacySendMessageArguments {
  content: string;
  attachments?: StartTurnCommand["attachments"];
  config?: Record<string, unknown>;
  historyReferences?: string[];
  questionNotebookReferences?: number[];
  persona?: string;
}
