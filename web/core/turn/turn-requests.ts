// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/features/chat/ChatStateAdapter.tsx.
/** How a turn starts, and what is remembered of its request until the server has settled it. */
import type { MessageAttachment } from "./attachments";
import type { Conversations } from "./conversation-reducer";
import type { MessageItem, MessageRequestSnapshot } from "./conversation-state";
import type { TurnConnections } from "./turn-connections";

/** A message on its way to the server, with where the browser keeps a copy until it has arrived. */
export interface PendingSubmission {
  storageKey: string;
  /** The draft's place, when the copy has followed into the conversation. */
  sourceStorageKey?: string;
  submissionId: string;
  /** This one and the unsent ones on screen, which follow into the conversation together. */
  visibleSubmissionIds: string[];
}

export interface TurnStart {
  capability: string | null;
  /** The question to put on screen; none when it is there already. */
  question?: {
    content: string;
    attachments?: MessageAttachment[];
    requestSnapshot: MessageRequestSnapshot;
    parentMessageId: number | null;
    failedSubmissionId?: string;
  };
  /** The question that is answered, when it is not the last message. */
  questionId?: number;
  submission?: PendingSubmission;
  /** The answer that was taken off the screen for this one, to put back when it is refused. */
  previousAnswer?: MessageItem;
}

export interface TurnRequests {
  /** Start a turn on this page; its request goes out after it. What was remembered of the turn
   *  before is forgotten, so that it cannot be taken for this one's. */
  begin(key: string, start: TurnStart): void;
  submissions: Map<string, PendingSubmission>;
  previousAnswers: Map<string, MessageItem>;
  /** Turns the student asked to stop. A stop can still end as a failure, when the server shuts
   *  down meanwhile. */
  stoppedTurns: Set<string>;
  /** The account has changed. */
  reset(): void;
}

export function createTurnRequests(
  { step, dispatch }: Conversations,
  connections: Pick<TurnConnections, "noteTurnStart">,
): TurnRequests {
  const submissions = new Map<string, PendingSubmission>();
  const previousAnswers = new Map<string, MessageItem>();
  const stoppedTurns = new Set<string>();
  const remember = <T>(map: Map<string, T>, key: string, value: T | undefined) =>
    void (value === undefined ? map.delete(key) : map.set(key, value));
  return {
    submissions,
    previousAnswers,
    stoppedTurns,
    begin(key, { capability, question, questionId, submission, previousAnswer }) {
      step(() => {
        if (question) dispatch({ type: "ADD_USER_MSG", key, capability, ...question });
        connections.noteTurnStart(key);
        dispatch({
          type: "STREAM_START", key, startedAt: Date.now() / 1000, capability, questionId,
        });
        remember(submissions, key, submission);
        remember(previousAnswers, key, previousAnswer);
      });
    },
    reset() {
      submissions.clear();
      previousAnswers.clear();
      stoppedTurns.clear();
    },
  };
}
