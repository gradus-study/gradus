// MIT-licensed project file (not derived from DeepTutor sources).
/** What an interface shows of the open conversation beside its messages. */
import { hasVisibleMarkdownContent } from "../answer/markdown-display";
import { hasPendingAskUserInMessages } from "./ask-user-state";
import type { MessageAttachment } from "./attachments";
import type { SessionEntry } from "./conversation-state";
import { TM_MASTERY_CAPABILITY_VALUE } from "./mastery-capability";
import { normalizeMasteryMode, type MasteryMode } from "./mastery-mode";
import { questionKey, type Message } from "./messages";
import { describeOpenConversation } from "./open-conversation";
import type { LLMSelection } from "./protocol";
import { searchesWeb } from "./turn-settings";
import { isEditOf, type ReturnedMessage } from "./unsent-message";
import { hasTurn, messagesInView } from "./versions";
import { MASTERY_WORKSPACE_MODE } from "./workspace-mode";

export interface Status {
  /** Null until the server has saved the conversation. */
  id: string | null;
  title: string;
  /** Of the version on screen. `unavailable`: opening it again is the way to try again.
   *  `accountChanged`: this belonged to another account and does not come back; go on with
   *  `Chat.start`. `sending`: not with the tutor yet, or something else has to be over first.
   *  `waitingForStudent`: the tutor has stopped to ask something. */
  phase: "loading" | "unavailable" | "accountChanged" | "idle" | "sending" | "answering" |
    "waitingForStudent";
  canAnswerAgain: boolean;
  /** Null in normal mode. The tutor changes the mode as well. */
  learning: { mode: MasteryMode; pathId: string | null } | null;
  /** The version on screen is idle, and another one is being written. What is sent now stops it. */
  isOtherVersionRunning: boolean;
  /** Messages for after the running answer. `otherVersion`: goes when the student is back in the
   *  version it was written in. `questionGone`: can only be taken back. */
  waiting: { id: string; text: string; state: "waiting" | "otherVersion" | "questionGone" }[];
  /** A new wording that was not sent because the student went away, with the key of its question. */
  unsentEdit: { key: string; text: string } | null;
  /** A message for the composer to take back. That can have other words by now, so add it to them.
   *  `refused`: the server did not take the message because of its files, and these have to be added
   *  again; empty when all are too large together. Null when it could just not go out.
   *  `edits`: the key of the question it was a new wording of. */
  returned: {
    text: string; files: MessageAttachment[]; refused: string[] | null; edits?: string;
  } | null;
  /** The key of the question that the next one asked takes the place of: a wording of it was taken
   *  back. Until that is sent or dropped, or the question is not on screen any more. */
  rewording: string | null;
  /** As the tutor last said it. Null does not mean that there is none: after the conversation was
   *  read again, only the server's list of courses tells. */
  course: { id: string; name: string; discipline: string } | null;
  /** Grows with each turn that ended while this was open: what depends on them can be read
   *  again. */
  endedTurns: number;
}

/** What the next questions are asked with. Learning mode uses the persona only. */
export interface Settings {
  books: string[];
  /** Empty for none. */
  persona: string;
  /** Null for the usual one. */
  model: LLMSelection | null;
  webSearch: boolean;
}

/** What only the open conversation itself knows. */
export interface OwnState {
  /** Set while there is nothing to show. */
  load: "loading" | "unavailable" | "accountChanged" | null;
  isBusy: boolean;
  endedTurns: number;
  returned: ReturnedMessage | null;
  rewording: ReturnedMessage["edit"];
}

/** The tutors whose last answer can be written again. */
const REPEATABLE = new Set(["", "chat", TM_MASTERY_CAPABILITY_VALUE]);

function canAnswerAgain(session: SessionEntry, last: Message | undefined): boolean {
  // An unsent question has its own way to go out again.
  if (!last || last.state === "unsent") return false;
  if (last.canRetry) return true;
  const rows = messagesInView(session);
  const answer = rows.at(-1);
  const question = rows.findLast(({ role }) => role === "user");
  return answer?.role === "assistant" && question !== undefined &&
    REPEATABLE.has(question.capability ?? "") && hasVisibleMarkdownContent(answer.content);
}

export function statusOf(
  session: SessionEntry, messages: readonly Message[], own: OwnState,
): Status {
  const {
    sessionId, sessionTitle, masterySessionMode, masteryPathId, activeTurnId, isStreaming, tmCourse,
  } = session;
  const { queuedMessages, isOtherVersionRunning, unsentEdit } = describeOpenConversation(
    { selectedKey: session.key, sessions: { [session.key]: session }, sidebarRefreshToken: 0 },
    () => session.language,
  );
  const phaseNow = (): Status["phase"] => {
    if (own.load) return own.load;
    if (hasTurn(session) && !isOtherVersionRunning) {
      if (activeTurnId && hasPendingAskUserInMessages(session.messages, activeTurnId)) {
        return "waitingForStudent";
      }
      if (isStreaming && activeTurnId) return "answering";
      return "sending";
    }
    return own.isBusy ? "sending" : "idle";
  };
  const phase = phaseNow();
  const keyOf = (questionId: number) =>
    questionKey(session.messages.find(({ id }) => id === questionId) ?? { id: questionId });
  const { returned, rewording } = own;
  const editedKey = (edit: NonNullable<OwnState["rewording"]>) =>
    questionKey(session.messages.find((row) => isEditOf(edit, row)) ?? { id: edit.messageId });
  return {
    id: sessionId,
    title: sessionTitle,
    phase,
    canAnswerAgain: phase === "idle" && canAnswerAgain(session, messages.at(-1)),
    learning: session.workspaceMode === MASTERY_WORKSPACE_MODE
      ? { mode: normalizeMasteryMode(masterySessionMode), pathId: masteryPathId } : null,
    isOtherVersionRunning,
    waiting: queuedMessages.map(({ id, content, isForOtherVersion, isQuestionGone }) => ({
      id, text: content,
      state: isQuestionGone ? "questionGone" : isForOtherVersion ? "otherVersion" : "waiting",
    })),
    unsentEdit: unsentEdit && { key: keyOf(unsentEdit.questionId), text: unsentEdit.text },
    returned: returned && {
      text: returned.content, files: returned.attachments,
      refused: returned.isRefused ? returned.missing : null,
      ...(returned.edit ? { edits: editedKey(returned.edit) } : {}),
    },
    rewording: rewording ? editedKey(rewording) : null,
    course: tmCourse?.status === "bound" ? {
      id: tmCourse.course_id, name: tmCourse.canonical_name,
      discipline: tmCourse.discipline,
    } : null,
    endedTurns: own.endedTurns,
  };
}

export const settingsOf = (session: SessionEntry): Settings => ({
  books: session.knowledgeBases,
  persona: session.personaSelection,
  model: session.llmSelection,
  webSearch: searchesWeb(session),
});
