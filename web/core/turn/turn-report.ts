// MIT-licensed project file (not derived from DeepTutor sources).
/** What the parts that run a turn tell the interface, which has the words for it. */
import type { MessageAttachment } from "./attachments";

/** Why a turn ended without the server saying so. */
export type ConnectionProblem = "connectionLost" | "unreachable";

/** Something the student has to know. */
export type TurnProblem =
  | { code: ConnectionProblem }
  /** The browser's copies of unsent messages could not follow into the conversation the server
   *  made of the draft. A new chat still offers them. */
  | { code: "unsentNotMoved" }
  /** The server refused a request and says why. */
  | { code: "refused"; message: string };

/** Something the rest of the page can act on. */
export type TurnNotice =
  /** The server no longer speaks this page's protocol. Only loading the page again helps. */
  | { code: "pageOutdated" }
  /** The server has taken a message, and its files now belong to the conversation. */
  | { code: "filesTaken"; sessionId: string; files: MessageAttachment[] };

export interface TurnReport {
  onProblem(problem: TurnProblem): void;
  onNotice(notice: TurnNotice): void;
}
