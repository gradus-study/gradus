// MIT-licensed project file (not derived from DeepTutor sources).
// Conversations and a server for tests that go through `createChat`.
import { createChat, type ChatOptions } from "../../core/turn/chat";
import type { ConversationServer } from "../../core/turn/conversation-server";
import type { SessionDetail, SessionMessage } from "../../core/turn/session-message";
import type { TurnNotice, TurnProblem } from "../../core/turn/turn-report";
import { saved, Socket, type Json } from "./stand-ins";

export const talk = [saved(1, "user", "Why?", null), saved(2, "assistant", "So.", 1)];
export const detail = (
  id: string, messages: SessionMessage[] = [], over: Partial<SessionDetail> = {},
): SessionDetail => ({
  id, session_id: id, title: `Title of ${id}`, created_at: 1, updated_at: 1, status: "completed",
  messages, ...over,
});
/** A new wording of the first question, and what was answered to it. */
export const twoVersions = [...talk, saved(3, "user", "Why not?", null), saved(4, "assistant", "Hm.", 3)];

/** A page on the server's conversations, with nothing open yet. */
export function page({ server, turnSettings, ...over }: Partial<Omit<ChatOptions, "server" | "turnSettings">> & {
  server?: Partial<ConversationServer>; turnSettings?: Partial<NonNullable<ChatOptions["turnSettings"]>>;
} = {}) {
  /** What the server has. */
  const rows: Record<string, SessionDetail> = {
    s1: detail("s1", talk), s2: detail("s2"), s3: detail("s3", twoVersions),
  };
  const problems: TurnProblem[] = [];
  const notices: TurnNotice[] = [];
  const chat = createChat({
    server: {
      getSession: async (id) => rows[id],
      updateBranchSelection: async () => {},
      getMessageTrace: () => Promise.reject(new Error()),
      replaceSubmission: () => Promise.reject(new Error()),
      supportsSubmissionReplacement: async () => false,
      uploadInlineFiles: async (files) => files,
      updateSessionTitle: async (_, title) => ({ title }),
      deleteMessage: async (_, id) => ({ detachedThreadIds: [], deletedMessageIds: [id] }),
      ...server,
    },
    turnSettings: {
      readStudentTools: async () => ({ enabled: ["reason"], canSearchWeb: true }),
      changeLearningMode: async (_path, _id, mode) => mode,
      ...turnSettings,
    },
    language: () => "en",
    answerTimeoutMs: () => 180_000,
    onProblem: (problem) => void problems.push(problem),
    onNotice: (notice) => void notices.push(notice),
    ...over,
  });
  return { chat, leave: chat.begin(), notices, problems, rows };
}
export type Conversation = ReturnType<ReturnType<typeof page>["chat"]["open"]>;
export const texts = ({ messages }: Conversation) => messages.get().map(({ text }) => text);
export const phase = ({ status }: Conversation) => status.get().phase;
/** All that was sent over the connections, of one kind. */
export const commands = (type: string): Json[] =>
  Socket.all.flatMap((socket) => socket.commands).filter((command) => command.type === type);
