// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/features/chat/ChatStateAdapter.tsx.
/** One turn from its question to its end: the parts that send, receive, read and follow up, put
 *  together. It needs no interface; what it has to say goes out through ``TurnReport``. */
import { createAnswerSteps, type AnswerSteps, type AnswerStepsServer } from "./answer-steps";
import {
  createConversationReader,
  type ConversationReader,
  type ConversationReaderServer,
} from "./conversation-reader";
import type { Conversations } from "./conversation-reducer";
import type { SendMessage } from "./conversation-state";
import { createTurnConnections, type ConnectTurn, type TurnConnections } from "./turn-connections";
import { createPendingRequests, createTurnEvents, type PendingRequests } from "./turn-events";
import { createTurnQueue, type TurnQueue } from "./turn-queue";
import type { TurnReport } from "./turn-report";
import type { ReturnedMessage } from "./unsent-message";

export interface TurnFlowOptions extends TurnReport {
  conversations: Conversations;
  server: ConversationReaderServer & AnswerStepsServer;
  /** Opens a connection. The usual one goes to the server this page came from. */
  connect?: ConnectTurn;
  /** Sends a waiting message. */
  sendMessage: SendMessage;
  giveBack(message: ReturnedMessage): void;
  language(): string;
  /** After this long without news a turn is asked about again. */
  answerTimeoutMs(): number;
}

export interface TurnFlow {
  reader: ConversationReader;
  steps: AnswerSteps;
  connections: TurnConnections;
  queue: TurnQueue;
  requests: PendingRequests;
  /** Compare it with an earlier one after waiting for anything: when it has changed, so has the
   *  account, or the page is gone, and the result is not wanted any more. */
  generation(): number;
  /** To run after every step of the conversations. Does nothing until `start`. */
  followUp(): void;
  /** Begin to follow up and to watch for silence. Returns what ends that and closes everything. */
  start(): () => void;
  /** The account has changed: close everything and forget what belonged to the last one. */
  reset(): void;
}

const SILENCE_CHECK_MS = 10_000;

export function createTurnFlow(options: TurnFlowOptions): TurnFlow {
  const { conversations, server, answerTimeoutMs } = options;
  const requests = createPendingRequests();
  let generation = 0;
  let running = false;

  const steps = createAnswerSteps(conversations, server);
  const connections = createTurnConnections({
    conversations,
    connect: options.connect,
    onProblem: options.onProblem,
    receive: (key, event) => events.receive(key, event),
    settleSavedRows: (key, event) => events.settleSavedRows(key, event),
    generation: () => generation,
  });
  const reader = createConversationReader({
    conversations,
    server,
    steps,
    follow(key, turnId, { parked }) {
      const command = { type: "subscribe_turn", turn_id: turnId, after_seq: 0 } as const;
      // `send` drops a command once the conversation is not streaming, and a parked turn is
      // exactly that.
      if (parked) connections.open(key, { resume: false }).client.send(command);
      else void connections.send(key, command, { resume: false });
    },
    generation: () => generation,
    language: options.language,
    answerTimeoutMs,
  });
  const events = createTurnEvents({
    conversations, connections, reader, requests, report: options, giveBack: options.giveBack,
  });
  const queue = createTurnQueue({ conversations, connections, sendMessage: options.sendMessage });

  return {
    reader, steps, connections, queue, requests,
    generation: () => generation,
    followUp() {
      if (!running) return;
      reader.readMissedTurns();
      queue.advance();
    },
    start() {
      running = true;
      const watch = setInterval(
        () => connections.resumeSilent(answerTimeoutMs()), SILENCE_CHECK_MS,
      );
      return () => {
        running = false;
        clearInterval(watch);
        generation += 1;
        connections.stop();
        steps.stop();
      };
    },
    reset() {
      generation += 1;
      connections.reset();
      steps.reset();
      reader.reset();
      queue.reset();
      requests.submissions.clear();
      requests.regenerated.clear();
      requests.resent.clear();
    },
  };
}
