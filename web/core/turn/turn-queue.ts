// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/features/chat/ChatStateAdapter.tsx.
/** Messages written while an answer is running. The turn can read some of them between its steps;
 *  each of the others becomes a turn of its own once the one before is over. */
import { newCommandId, PROTOCOL_VERSION } from "@/contracts/parse/turn-command";
import type { Conversations } from "./conversation-reducer";
import type { QueuedMessage, SendMessage, SessionEntry } from "./conversation-state";
import type { TurnConnections } from "./turn-connections";
import { isUnsent } from "./unsent-message";
import { belongsTo, hasTurn, messagesInView, pathTo, questionInView } from "./versions";

export interface TurnQueueOptions {
  conversations: Conversations;
  connections: TurnConnections;
  /** Send a message in the selected conversation, as a turn of its own. */
  sendMessage: SendMessage;
}

export interface TurnQueue {
  /** While `work` gets a message or a retry ready, nothing else is sent in this conversation. */
  holdDuring<R>(work: () => Promise<R>): Promise<R>;
  /** Keep a message until the turn that runs in the open conversation reads it or is over. Returns its id. */
  add(message: Pick<QueuedMessage, "content" | "send" | "steerable">): string | undefined;
  /** Take a waiting message back, from the running turn too if it has not read it yet. */
  withdraw(id: string): QueuedMessage | undefined;
  /** Hand over what the state of the selected conversation allows now. */
  advance(): void;
  /** The account has changed. */
  reset(): void;
}

export function createTurnQueue(options: TurnQueueOptions): TurnQueue {
  const { conversations, connections, sendMessage } = options;
  /** What is being prepared and not handed over yet, by its conversation. */
  const preparing = new Set<{ key: string }>();

  // Offer what can steer to the turn running now; it reads them between steps.
  function offer(key: string, session: SessionEntry): void {
    const turnId = session.activeTurnId;
    if (!session.isStreaming || !turnId) return;
    const waiting = (session.queuedMessages ?? []).filter(
      (queued) => queued.steerable && queued.offeredTo !== turnId,
    );
    if (!waiting.length) return;
    const { messages } = session;
    const running = pathTo(messages, messages.at(-1));
    const offers = waiting.filter((queued) => belongsTo(queued, running));
    if (!offers.length) return;
    conversations.dispatch({
      type: "OFFER_QUEUED", key, ids: offers.map((queued) => queued.id), turnId,
    });
    for (const queued of offers) {
      connections.send(key, {
        type: "user_input",
        turn_id: turnId,
        content: queued.content,
        command_id: queued.id,
        protocol_version: PROTOCOL_VERSION,
      }, { awaitAck: true })
        // Unconfirmed, it stays in the queue: the server says when the turn has read it, and
        // otherwise it goes as the next turn.
        .catch(() => {});
    }
  }

  // Once the turn has ended, what it never read goes as the next turn — one
  // at a time, so later messages can steer that one in turn. It goes below
  // what is on screen, so one of another version waits until that is.
  function sendNext(key: string, session: SessionEntry): void {
    const waiting = session.queuedMessages;
    if (
      !waiting?.length ||
      // Also one that waits for the student, unless the server has completed it.
      (hasTurn(session) && (session.isStreaming || session.status !== "completed")) ||
      session.status === "running" ||
      // A send the server never received is retried by hand, not queued past.
      isUnsent(session) ||
      connections.isEnding(key) ||
      // The one before is still on its way out: its files, or what the server has by now.
      [...preparing].some((message) => message.key === key || message.key === session.boundFromKey)
    ) return;
    const inView = messagesInView(session);
    const next = waiting.find((queued) => belongsTo(queued, inView));
    if (!next) return;
    // One step: with the message out of the queue but not taken yet, the one after it would go.
    conversations.step(() => {
      conversations.dispatch({ type: "DROP_QUEUED", key, ids: [next.id] });
      sendMessage(...next.send);
    });
  }

  return {
    async holdDuring(work) {
      const message = { key: conversations.get().selectedKey ?? "" };
      preparing.add(message);
      try {
        return await work();
      } finally {
        conversations.step(() => preparing.delete(message));
      }
    },
    add(message) {
      const { selectedKey: key, sessions } = conversations.get();
      const session = key ? sessions[key] : undefined;
      if (!key || !session) return undefined;
      const id = newCommandId();
      conversations.dispatch({
        type: "QUEUE_MESSAGE",
        key,
        message: {
          id, ...message, offeredTo: null, question: questionInView(session),
        },
      });
      return id;
    },
    withdraw(id) {
      const { selectedKey: key, sessions } = conversations.get();
      const session = key ? sessions[key] : undefined;
      const queued = session?.queuedMessages?.find((item) => item.id === id);
      if (!key || !session || !queued) return undefined;
      conversations.dispatch({ type: "DROP_QUEUED", key, ids: [id] });
      if (!queued.offeredTo || queued.offeredTo !== session.activeTurnId) return queued;
      // Before the turn's next step reads it.
      void connections.send(key, {
        type: "user_input",
        turn_id: queued.offeredTo,
        content: "",
        withdraw: id,
        command_id: newCommandId(),
        protocol_version: PROTOCOL_VERSION,
      });
      return queued;
    },
    advance() {
      const { selectedKey: key, sessions } = conversations.get();
      const session = key ? sessions[key] : undefined;
      if (!key || !session) return;
      offer(key, session);
      sendNext(key, session);
    },
    reset: () => preparing.clear(),
  };
}
