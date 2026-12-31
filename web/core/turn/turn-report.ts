// MIT-licensed project file (not derived from DeepTutor sources).
/** What the parts that run a turn tell the interface, which has the words for it. */
import type { MessageAttachment } from "./attachments";

/** Why a turn ended without the server saying so. */
export type ConnectionProblem = "connectionLost" | "unreachable";

/** Something the student has to know. */
export type TurnProblem =
  | { code: "connectionLost" }
  /** Nothing could be handed to the server. The turn is over, or goes on when it could not be
   *  stopped or asked about. */
  | { code: "unreachable"; turnEnded: boolean }
  /** The files of a message did not get through, and the message was not sent. */
  | { code: "filesNotUploaded" }
  /** The server refused a message for these files; none named: all are too large together. The
   *  message is unsent in its conversation, which is not open. */
  | { code: "filesRefused"; missing: string[] }
  /** The browser could not keep a copy of a message until it has arrived. An edit is not sent
   *  then; any other message is. */
  | { code: "unsentNotSaved"; sent: boolean }
  /** The browser's copies of unsent messages could not follow into the conversation the server
   *  made of the draft. A new chat still offers them. */
  | { code: "unsentNotMoved" }
  | { code: "submissionRecoveryPending" }
  | { code: "submissionRecoveryReview" }
  /** The turn of another version did not end, so nothing was sent in the one on screen.
   *  `hasWords`: the student had written something, and it is still there. */
  | { code: "otherVersionNotStopped"; hasWords: boolean }
  /** The student went to another conversation before a reworded question was sent in this one.
   *  The words are kept there. */
  | { code: "editNotSent"; title: string }
  /** A question is still there, or may be. */
  | { code: "deleteFailed" }
  /** Nobody knows whether an answer to the tutor's question has arrived. It can be given again. */
  | { code: "replyUnconfirmed" }
  /** What the tutor asked has another answer by now, so this one was not taken. */
  | { code: "alreadyAnswered" }
  /** The server could not be asked to change the learning mode. */
  | { code: "learningModeNotChanged" }
  /** The server refused a request and says why. */
  | { code: "refused"; message: string };

/** Something the rest of the page can act on. */
export type TurnNotice =
  /** The server no longer speaks this page's protocol. Only loading the page again helps. */
  | { code: "pageOutdated" }
  /** The server has taken a message, and its files now belong to the conversation. */
  | { code: "filesTaken"; sessionId: string; files: MessageAttachment[] }
  /** A question was deleted, so lists of conversations and side chats are out of date. */
  | { code: "conversationsChanged" }
  /** The tutor's question was over, so the words meant for it went as a message of their own. */
  | { code: "sentAsMessage" }
  /** Another account has taken over the page, and nothing of the last one is open any more. */
  | { code: "accountChanged" };

export interface TurnReport {
  onProblem(problem: TurnProblem): void;
  onNotice(notice: TurnNotice): void;
}

/**
 * Holds back what the parts report until `deliver`, so that the interface hears of it when the
 * state shows it too. An error in the interface's own function stays there.
 */
export function createDelayedReport(target: TurnReport, step: (work: () => void) => void) {
  let waiting: (() => void)[] = [];
  const later = (tell: () => void) => step(() => void waiting.push(tell));
  return {
    report: {
      onProblem: (problem) => later(() => target.onProblem(problem)),
      onNotice: (notice) => later(() => target.onNotice(notice)),
    } satisfies TurnReport,
    deliver() {
      const due = waiting;
      waiting = [];
      for (const tell of due) {
        try {
          tell();
        } catch (error) {
          console.error("The interface could not take a report", error);
        }
      }
    },
    /** The account has changed: what waits is none of the next one's business. */
    drop: () => void (waiting = []),
  };
}
