// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/features/chat/ChatStateAdapter.tsx.
/** One turn from its question to its end: the parts that send, receive, read and follow up, put
 *  together with the state they change. It needs no interface; what it has to say goes out through
 *  ``TurnReport``. */
import { onRecoveryPrincipalChange, recoveryPrincipal } from "../account/recovery-principal";
import type { Readable } from "../store";
import { createAnswerSteps, type AnswerSteps, type AnswerStepsServer } from "./answer-steps";
import {
  createConversationChanges,
  type ConversationChanges,
  type ConversationChangesServer,
} from "./conversation-changes";
import {
  createConversationReader,
  type ConversationReader,
  type ConversationReaderServer,
} from "./conversation-reader";
import {
  createConversationReducer,
  type ConversationReducerOptions,
  type Conversations,
} from "./conversation-reducer";
import { initialState, type ProviderState } from "./conversation-state";
import {
  createMessageSender,
  type MessageSender,
  type MessageSenderServer,
} from "./message-sender";
import { createStepStore } from "./step-store";
import { createTurnActions, type TurnActions } from "./turn-actions";
import { createTurnConnections, type ConnectTurn } from "./turn-connections";
import { createTurnEvents } from "./turn-events";
import { createTurnQueue, type TurnQueue } from "./turn-queue";
import { createDelayedReport, type TurnReport } from "./turn-report";
import { createTurnRequests } from "./turn-requests";
import type { ReturnedMessage } from "./unsent-message";

export interface TurnFlowOptions extends TurnReport {
  server: ConversationReaderServer & ConversationChangesServer & AnswerStepsServer &
    MessageSenderServer;
  /** Opens a connection. The usual one goes to the server this page came from. */
  connect?: ConnectTurn;
  /** The language answers are asked for. Read when it is needed, because it can change. */
  language(): string;
  /** After this long without news a turn is asked about again. */
  answerTimeoutMs(): number;
  problemText?: ConversationReducerOptions["problemText"];
}

export interface TurnFlowState {
  conversations: ProviderState;
  /** A message for the composer to take back. */
  returned: ReturnedMessage | null;
}

export interface TurnFlow
  extends ConversationChanges, Omit<MessageSender, "sendAgain">, Omit<TurnActions, "reset">,
    Pick<TurnQueue, "add" | "withdraw"> {
  state: Readable<TurnFlowState>;
  /** To change what no operation here covers. */
  conversations: Conversations;
  reader: Omit<ConversationReader, "reset">;
  steps: Pick<AnswerSteps, "show" | "hide">;
  /** The composer has taken the returned message. */
  acceptReturned(): void;
  /** Begin to work. Returns what ends it. With several users it ends when the last one has left,
   *  and closes everything. Sending before the first `start` is an error, and does nothing after
   *  the end. */
  start(): () => void;
  /** The account has changed: close everything, and forget the conversations and whatever else
   *  belonged to the last one. */
  changeAccount(): void;
  /** Change the account whenever another one takes over the page, from now on. There is an open
   *  conversation again after it. Returns what ends it. */
  followAccount(): () => void;
}

const SILENCE_CHECK_MS = 10_000;

export function createTurnFlow(options: TurnFlowOptions): TurnFlow {
  const { server, language, answerTimeoutMs } = options;
  const reduce = createConversationReducer({
    responseLanguage: language, problemText: options.problemText,
  });
  const store = createStepStore<TurnFlowState>(
    { conversations: initialState, returned: null }, () => followUp(),
  );
  const { step } = store;
  const conversations: Conversations = {
    get: () => store.get().conversations,
    dispatch(action) {
      const state = store.get();
      const next = reduce(state.conversations, action);
      store.set(next === state.conversations ? state : { ...state, conversations: next });
    },
    step,
  };
  const setReturned = (returned: ReturnedMessage | null) => store.set({ ...store.get(), returned });
  const { report, deliver, drop } = createDelayedReport(options, step);

  let account = recoveryPrincipal();
  let accountKnown = account !== null;
  let generation = 0;
  let users = 0;
  let wasStarted = false;
  let watch: ReturnType<typeof setInterval> | undefined;
  let drafts = 0;
  let shownKey: string | null = null;
  const newDraftKey = () => `draft_${Date.now()}_${++drafts}`;
  const getGeneration = () => generation;
  const isRunning = () => {
    if (!wasStarted) throw new Error("Call start() before sending or following a turn");
    return users > 0;
  };

  const steps = createAnswerSteps(conversations, server);
  const connections = createTurnConnections({
    conversations,
    connect: options.connect,
    onProblem: report.onProblem,
    receive: (key, event) => events.receive(key, event),
    settleSavedRows: (key, event) => events.settleSavedRows(key, event),
    generation: getGeneration,
    mayOpen: isRunning,
  });
  const requests = createTurnRequests(conversations, connections);
  const reader = createConversationReader({
    conversations,
    server,
    steps,
    follow(key, turnId, { parked }) {
      const command = { type: "subscribe_turn", turn_id: turnId, after_seq: 0 } as const;
      // `send` drops a command once the conversation is not streaming, and a parked turn is
      // exactly that.
      if (parked) connections.open(key, { resume: false })?.client.send(command);
      else void connections.send(key, command, { resume: false });
    },
    generation: getGeneration,
    language,
    answerTimeoutMs,
  });
  const events = createTurnEvents({
    conversations, connections, reader, requests, report, giveBack: setReturned,
  });
  const queue = createTurnQueue({
    conversations, connections, sendMessage: (...message) => void sender.send(...message),
  });
  const sender = createMessageSender({
    conversations, connections, reader, queue, requests, server, report,
    giveBack: setReturned, newDraftKey, isRunning, generation: getGeneration, language,
  });
  const actions = createTurnActions({
    conversations, connections, reader, queue, requests, sender, report,
    getSession: server.getSession, isRunning, generation: getGeneration, language,
  });

  const changes = createConversationChanges({
    conversations, reader, server, report, newDraftKey, generation: getGeneration,
  });

  const changeAccount = () => step(() => {
    generation += 1;
    connections.reset();
    requests.reset();
    reader.reset();
    steps.reset();
    queue.reset();
    actions.reset();
    drop();
    conversations.dispatch({ type: "RESET_ACCOUNT" });
    setReturned(null);
  });
  const checkAccount = () => step(() => {
    const now = recoveryPrincipal();
    if (now === account) return;
    account = now;
    // Until the server has said whose page this is, nothing here belongs to another account.
    if (accountKnown) {
      changeAccount();
      report.onNotice({ code: "accountChanged" });
    }
    if (now !== null) accountKnown = true;
    changes.ensureConversation();
  });

  function followUp(): void {
    const before = store.get();
    deliver();
    const { selectedKey } = conversations.get();
    if (selectedKey && selectedKey !== shownKey) steps.hideOthers(selectedKey);
    shownKey = selectedKey;
    if (users > 0) {
      reader.readMissedTurns();
      queue.advance();
    }
    // After a change this runs once more, when the change is shown.
    if (store.get() === before) deliver();
  }

  function stop(): void {
    clearInterval(watch);
    generation += 1;
    connections.stop();
    steps.stop();
    actions.reset();
  }

  return {
    state: store,
    conversations,
    reader,
    steps,
    send: sender.send,
    edit: sender.edit,
    retryUnsent: sender.retryUnsent,
    discardUnsent: sender.discardUnsent,
    stop: actions.stop,
    reply: actions.reply,
    regenerate: actions.regenerate,
    retryFailed: actions.retryFailed,
    add: queue.add,
    withdraw: queue.withdraw,
    ...changes,
    acceptReturned: () => setReturned(null),
    start() {
      wasStarted = true;
      users += 1;
      if (users === 1) {
        watch = setInterval(() => connections.resumeSilent(answerTimeoutMs()), SILENCE_CHECK_MS);
      }
      let isUsed = true;
      return () => {
        if (!isUsed) return;
        isUsed = false;
        users -= 1;
        if (users === 0) stop();
      };
    },
    changeAccount,
    followAccount() {
      const stopFollowing = onRecoveryPrincipalChange(checkAccount);
      checkAccount();
      return stopFollowing;
    },
  };
}
