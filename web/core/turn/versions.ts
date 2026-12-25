// MIT-licensed project file (not derived from DeepTutor sources).
/** Which version of a conversation a turn or a waiting message belongs to. A reworded question makes
 *  another version of everything after it, and the student looks at one of them at a time. */
import { hasPendingAskUserInMessages } from "./ask-user-state";
import type { MessageItem, QueuedMessage, SessionEntry } from "./conversation-state";
import { buildVisiblePath } from "./message-branches";

type Transcript = Pick<SessionEntry, "messages" | "selectedBranches">;
type Running = Transcript & Pick<SessionEntry, "isStreaming" | "activeTurnId">;

export const messagesInView = ({ messages, selectedBranches }: Transcript) =>
  buildVisiblePath(messages, selectedBranches).messages;

/** A turn that waits for the student's answer runs as well, even when it is shown as over. */
export const hasTurn = ({ isStreaming, activeTurnId, messages }: Running) =>
  isStreaming || Boolean(activeTurnId && hasPendingAskUserInMessages(messages, activeTurnId));

/** The turn that runs writes the last row. */
export function isLastRowInView(session: Transcript): boolean {
  const last = session.messages.at(-1);
  return !last || messagesInView(session).includes(last);
}

/** Whether the turn that runs is not the one the student is looking at. */
export const runsInOtherVersion = (session: Running) =>
  hasTurn(session) && !isLastRowInView(session);

/** A message and all that came before it, in its version. */
export function pathTo(messages: MessageItem[], last: MessageItem | undefined): MessageItem[] {
  const byId = new Map(messages.map((message) => [message.id, message]));
  const path = new Set<MessageItem>();
  for (let row = last; row && !path.has(row);) {
    path.add(row);
    row = row.parentMessageId == null ? undefined : byId.get(row.parentMessageId);
  }
  return [...path].reverse();
}

/** The question under which a message was written, which tells the version. */
export function questionInView(session: Transcript): QueuedMessage["question"] {
  const question = messagesInView(session).findLast(({ role }) => role === "user");
  return question?.id === undefined
    ? undefined : { id: question.id, submissionId: question.failedSubmissionId };
}

type Question = NonNullable<QueuedMessage["question"]>;
const isQuestion = (question: Question) => ({ role, id, failedSubmissionId }: MessageItem) =>
  role === "user" && (id === question.id ||
    (question.submissionId !== undefined && failedSubmissionId === question.submissionId));

/** Whether a waiting message was written in the version that these rows are of. One written before
 *  there was any question belongs to all of them, and one whose question is gone to none. */
export const belongsTo = ({ question }: QueuedMessage, rows: MessageItem[]): boolean =>
  !question || rows.some(isQuestion(question));

/** The rows have other ids now: `before` are the same rows with the ones they had. */
export function renameQuestions(
  queued: QueuedMessage[] = [], before: MessageItem[], after: MessageItem[],
): QueuedMessage[] {
  return queued.map((message) => {
    const { question } = message;
    const id = question && after[before.findIndex((row) => row.id === question.id)]?.id;
    return id === undefined || id === question?.id
      ? message : { ...message, question: { ...question, id } };
  });
}

/** The conversation was read again, and the server has given ids to rows that had none. */
export function findQuestionsAgain(
  queued: QueuedMessage[] = [], before: MessageItem[], after: MessageItem[],
): QueuedMessage[] {
  const known = new Set(before.map(({ id }) => id));
  return queued.map((message) => {
    const { question } = message;
    if (!question || after.some(isQuestion(question))) return message;
    // The answer to a practice question has no submission id. Its text has to do, below the same
    // message: the same words may stand in another version, or be from another time.
    const asked = before.find(({ id }) => id === question.id);
    const id = asked && after.findLast((row) => row.role === "user" && !known.has(row.id) &&
      row.content === asked.content &&
      (row.parentMessageId ?? null) === (asked.parentMessageId ?? null))?.id;
    return id === undefined ? message : { ...message, question: { ...question, id } };
  });
}
