// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/features/chat/ChatStateAdapter.tsx.
/** What the student does with a turn that is there already: stop it, answer its question, or have
 *  the answer written again. */
import { newCommandId } from "@/contracts/parse/turn-command";
import { pendingAskUserKeyInMessages } from "./ask-user-state";
import { decideFailedTurnReplay, isFailedTurnVisible } from "./chat-resend";
import type { ConversationReader } from "./conversation-reader";
import type { Conversations } from "./conversation-reducer";
import type { MessageItem, MessageRequestSnapshot, SessionEntry } from "./conversation-state";
import { buildVisiblePath, newestSeenBelow } from "./message-branches";
import type { MessageSender } from "./message-sender";
import type { SessionDetail } from "./session-message";
import { askInTime } from "./time-limit";
import type { TurnClient, TurnConnections } from "./turn-connections";
import type { TurnQueue } from "./turn-queue";
import type { TurnReport } from "./turn-report";
import type { TurnRequests } from "./turn-requests";
import { replyCommand, type TutorReply } from "./tutor-reply";
import { runsInOtherVersion } from "./versions";

export interface TurnActionsOptions {
  conversations: Conversations;
  connections: TurnConnections;
  reader: ConversationReader;
  queue: TurnQueue;
  requests: TurnRequests;
  sender: MessageSender;
  getSession(sessionId: string, signal?: AbortSignal): Promise<SessionDetail>;
  report: TurnReport;
  /** False when the page is gone; an error before it has begun. */
  isRunning(): boolean;
  /** Changes when the account does, or when the page is gone: what was asked before is void. */
  generation(): number;
  language(): string;
}

export interface TurnActions {
  /** Stop the answer. It goes on when the server does not confirm that. */
  stop(): Promise<void>;
  /** Stop the turn of a conversation that the server has named, on screen or not. The server can
   *  still be saving it then. False: it did not confirm that, and the turn goes on. */
  endTurn(key: string): Promise<boolean>;
  /** Answer what the tutor asked in the middle of its turn. False: no turn waits for it any more.
   *  Fails when the server does not say whether it got the reply. */
  reply(reply: TutorReply): Promise<boolean>;
  /** Write the last answer again. With `replay` the question keeps what it was first sent with,
   *  apart from the model and the language. */
  regenerate(replay?: boolean): Promise<void>;
  /** Write the last answer again, or try its question again when it failed. */
  answerAgain(): Promise<void>;
  /** Try a failed question again, whether the server has saved it or not. */
  retryFailed(): Promise<void>;
  /** The account has changed. */
  reset(): void;
}

const isFailed = ({ messages, selectedBranches, status, isStreaming }: SessionEntry) =>
  isFailedTurnVisible(messages, selectedBranches, status, isStreaming);

const lastQuestionToRepeat = ({ messages }: SessionEntry) => messages.findLast(
  (message): message is MessageItem & { requestSnapshot: MessageRequestSnapshot } =>
    message.role === "user" && message.requestSnapshot !== undefined,
);

function lastTurnOf({ messages, selectedBranches }: SessionEntry) {
  const visible = buildVisiblePath(messages, selectedBranches).messages;
  const tip = visible.at(-1);
  return {
    question: visible.findLast((message) => message.role === "user"),
    answer: tip?.role === "assistant" ? tip : undefined,
  };
}

export function createTurnActions(options: TurnActionsOptions): TurnActions {
  const {
    conversations, connections, reader, queue, requests, sender, report, generation,
  } = options;
  const { dispatch, step } = conversations;
  /** Failed questions that the server is being asked about, by conversation. */
  const lookingUp = new Set<string>();
  const openConversation = () => {
    const { selectedKey: key, sessions } = conversations.get();
    const session = key ? sessions[key] : undefined;
    return key && session ? { key, session } : undefined;
  };

  /** Undefined: no confirmation came. False: the server runs no such turn. */
  const cancel = (client: TurnClient, turnId: string) => {
    requests.stoppedTurns.add(turnId);
    return client.sendAwaitingAck({ type: "cancel_turn", turn_id: turnId }).catch(() => undefined);
  };

  async function endTurn(key: string): Promise<boolean> {
    const turnId = conversations.get().sessions[key]?.activeTurnId;
    const client = turnId ? connections.open(key)?.client : undefined;
    if (!turnId || !client) return false;
    const asked = generation();
    const confirmed = await cancel(client, turnId);
    if (asked !== generation() || confirmed === undefined) return false;
    // It can have reported its end before the confirmation.
    if (conversations.get().sessions[key]?.activeTurnId !== turnId) return true;
    step(() => {
      if (confirmed) connections.noteEnding(key, client);
      connections.retire(key, client);
      requests.submissions.delete(key);
      dispatch({ type: "STREAM_END", key, turnId, status: "cancelled" });
    });
    return true;
  }

  async function stop(): Promise<void> {
    const open = openConversation();
    if (!open) return;
    const { key, session } = open;
    const asked = generation();
    const turnId = session.activeTurnId;
    const startedTurns = connections.startedTurns(key);
    const client = connections.get(key)?.client;
    if (client && turnId) {
      const confirmed = await cancel(client, turnId);
      if (asked !== generation()) return;
      if (!confirmed) return report.onProblem({ code: "unreachable", turnEnded: false });
      // The turn was over before the stop was confirmed, and the next one may have begun.
      const live = conversations.get().sessions[key];
      if (connections.startedTurns(key) !== startedTurns ||
          (live?.isStreaming && live.activeTurnId !== turnId)) return;
      if (live?.isStreaming) connections.noteEnding(key, client);
      connections.retire(key, client);
    } else if (client) {
      connections.close(key);
    }
    if (!session.isStreaming) return;
    // The browser's copy of the message stays: only the server can say that it has arrived.
    // Before there is a turn, another tab may even be sending it again under the same id.
    const isUnsent = !turnId && requests.submissions.has(key);
    requests.submissions.delete(key);
    dispatch({
      type: "STREAM_END",
      key, turnId, status: isUnsent ? "failed" : "cancelled", submissionFailed: isUnsent,
    });
  }

  async function reply(given: TutorReply): Promise<boolean> {
    const open = openConversation();
    const message = open && replyCommand(open.session, given);
    // The student cannot mean a question of a version that is not on screen.
    if (!message || runsInOtherVersion(open.session)) return false;
    const { key, session } = open;
    const connection = connections.open(key);
    if (!connection) return false;
    const fingerprint = JSON.stringify([
      message, pendingAskUserKeyInMessages(session.messages, message.turn_id),
    ]);
    // The server may have taken a reply that it was not heard to confirm. Under the same id it
    // recognises it.
    const commandId = connection.replyCommand?.fingerprint === fingerprint
      ? connection.replyCommand.commandId
      : newCommandId();
    connection.replyCommand = { fingerprint, commandId };
    return connections.send(key, { ...message, command_id: commandId }, { awaitAck: true });
  }

  async function writeAgain(replay: boolean): Promise<void> {
    const open = openConversation();
    if (!open?.session.sessionId || open.session.isStreaming) return;
    const { key, session } = open;
    const { sessionId } = session;
    const asked = generation();
    const askedQuestion = lastTurnOf(session).question;
    if (askedQuestion?.id === undefined) return;
    // Only wait when there is something to look up, so that the answer is cleared at the click.
    const view = reader.readSeen(session);
    const { messages, seen, savedIds } = view instanceof Promise ? await view : view;
    const { selectedKey, sessions } = conversations.get();
    const live = sessions[key];
    if (asked !== generation() || selectedKey !== key || !live || live.isStreaming) return;
    // The end of a stopped turn may have given its rows their saved ids meanwhile.
    const { question, answer } = lastTurnOf(live);
    if (question?.id === undefined) return;
    // An id taken over from the server can be a string.
    const ownId = Number(question.id);
    const askedId = Number(askedQuestion.id);
    // A turn of another page may have come instead, and that one was not asked for.
    // A card's answer has no submission id; its text has to do.
    if (ownId !== askedId && ownId !== Number(savedIds.get(askedId)) &&
        (askedQuestion.failedSubmissionId
          ? question.failedSubmissionId !== askedQuestion.failedSubmissionId
          : question.content !== askedQuestion.content)) return;
    const questionId = ownId > 0 ? ownId : savedIds.get(ownId);
    if (questionId === undefined) {
      // The server never saved the question, so there is nothing to run again.
      await reader.read(sessionId!, { revalidate: true, transcriptOnly: true })
        .catch(() => undefined);
      return;
    }
    step(() => {
      if (answer) dispatch({ type: "POP_LAST_ASSISTANT", key, messageId: answer.id });
      requests.begin(key, {
        capability: question.requestSnapshot?.capability ?? question.capability ?? null,
        questionId: ownId,
        previousAnswer: answer && { ...answer },
      });
    });
    const language = options.language();
    void connections.send(key, {
      type: "regenerate",
      session_id: sessionId!,
      message_id: answer?.id !== undefined && answer.id > 0 ? answer.id : questionId,
      newest_seen_message_id: Math.max(
        questionId, Number(answer?.id ?? 0), newestSeenBelow(messages, seen, questionId),
      ),
      overrides: replay
        ? { replay_snapshot: true, llm_selection: session.llmSelection ?? null, language }
        : { language },
    });
  }

  /** Send the failed question at the end again. It stays where it is on screen. */
  function sendFailedAgain(key: string): void {
    const { selectedKey, sessions } = conversations.get();
    const session = sessions[key];
    if (selectedKey !== key || !session || !isFailed(session)) return;
    const question = lastQuestionToRepeat(session);
    if (!question) return;
    if (question.failedSubmission && question.id !== undefined) {
      void sender.retryUnsent(question.id);
      return;
    }
    const tail = session.messages.at(-1);
    const answer = tail?.role === "assistant" ? { ...tail } : undefined;
    const { parentMessageId, requestSnapshot } = question;
    void step(() => {
      dispatch({ type: "POP_LAST_ASSISTANT", key });
      return sender.sendAgain({
        content: requestSnapshot.content,
        options: {
          displayUserMessage: false,
          // Exactly as before: the server may have it under this id already.
          requestSnapshotOverride: requestSnapshot,
          retrySubmissionId: question.failedSubmissionId,
          parentMessageId: typeof parentMessageId === "number" && parentMessageId <= 0
            ? undefined : parentMessageId,
        },
      }, answer);
    });
  }

  async function lookUpFailed(): Promise<void> {
    const open = openConversation();
    if (!open || !isFailed(open.session) || !lastQuestionToRepeat(open.session)) return;
    const { key, session: { sessionId } } = open;
    const unsent = lastQuestionToRepeat(open.session);
    if (unsent?.failedSubmission && unsent.id !== undefined &&
        (unsent.requestSnapshot.upgradedSubmission ||
          unsent.requestSnapshot.replacementIntent === "retry")) {
      void sender.retryUnsent(unsent.id);
      return;
    }
    // The server has nothing of a new conversation.
    if (!sessionId) return sendFailedAgain(key);
    if (lookingUp.has(key)) return;
    // The connection can break after the question was saved but before this page was told, so
    // only the server knows whether to run it again or to send it.
    const asked = generation();
    lookingUp.add(key);
    let remote: SessionDetail;
    try {
      remote = await askInTime((signal) => options.getSession(sessionId, signal));
    } catch {
      if (asked === generation()) report.onProblem({ code: "unreachable", turnEnded: false });
      return;
    } finally {
      if (asked === generation()) lookingUp.delete(key);
    }
    if (asked !== generation()) return;
    const { selectedKey, sessions } = conversations.get();
    const session = sessions[key];
    if (selectedKey !== key || !session || !isFailed(session)) return;
    const question = lastQuestionToRepeat(session);
    if (!question) return;
    const decision = decideFailedTurnReplay(session.messages, question, remote);
    if (decision.kind === "refresh") {
      // In the background: the student may go to another conversation meanwhile.
      return void reader.read(sessionId, { revalidate: true });
    }
    if (decision.kind === "resend") return sendFailedAgain(key);
    if (decision.kind === "reconcile_regenerate") {
      dispatch({
        type: "RECONCILE_TURN",
        // An id taken over from the server can be a string.
        key, turnId: null, userMessageId: decision.userId as number, assistantMessageId: null,
      });
    }
    await regenerate(true);
  }

  const holding = async (work: () => Promise<void>) => {
    if (options.isRunning()) await queue.holdDuring(work);
  };
  const regenerate = (replay = false) => holding(() => writeAgain(replay));
  const retryFailed = () => holding(lookUpFailed);

  return {
    stop,
    endTurn,
    reply,
    regenerate,
    async answerAgain() {
      const open = openConversation();
      if (open) await (isFailed(open.session) ? retryFailed() : regenerate());
    },
    retryFailed,
    reset: () => lookingUp.clear(),
  };
}
