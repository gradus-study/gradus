// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/features/chat/ChatStateAdapter.tsx.
/** One turn from its question to its end: the parts that send, receive, read and follow up, put
 *  together with the state they change. It needs no interface; what it has to say goes out through
 *  ``TurnReport``. */
import { onRecoveryPrincipalChange, recoveryPrincipal } from "../account/recovery-principal";
import type { Readable } from "../store";
import { createAnswerSteps, type AnswerSteps } from "./answer-steps";
import {
  createConversationChanges,
  type ConversationChanges,
} from "./conversation-changes";
import {
  createConversationReader,
  type ConversationReader,
} from "./conversation-reader";
import {
  createConversationReducer,
  type ConversationReducerOptions,
  type Conversations,
} from "./conversation-reducer";
import { conversationServer, type ConversationServer } from "./conversation-server";
import { initialState, type ProviderState } from "./conversation-state";
import {
  createMessageSender,
  type MessageSender,
} from "./message-sender";
import { createStepStore } from "./step-store";
import { createTurnActions, type TurnActions } from "./turn-actions";
import { createTurnConnections, type ConnectTurn } from "./turn-connections";
import { createTurnEvents } from "./turn-events";
import { createTurnQueue, type TurnQueue } from "./turn-queue";
import { createDelayedReport, type TurnReport } from "./turn-report";
import { createTurnRequests } from "./turn-requests";
import { createTurnRoom, type TurnRoom } from "./turn-room";
import { createToolChoice, type TurnSettingsServer } from "./turn-settings";
import { bothReturned, type ReturnedMessage } from "./unsent-message";

export interface TurnFlowOptions extends TurnReport {
  /** Answers what is asked beside the turns. The usual one is where this page came from. */
  server?: ConversationServer;
  /** With it the core works out what a question is sent with: the tools, the tutor of learning mode,
   *  and which course it belongs to. Without it the interface keeps all of that in the
   *  conversation's settings. */
  turnSettings?: TurnSettingsServer;
  /** Opens a connection. The usual one goes to the server this page came from. */
  connect?: ConnectTurn;
  /** The language answers are asked for. Read when it is needed, because it can change. */
  language(): string;
  /** After this long without news a turn is asked about again. */
  answerTimeoutMs(): number;
  problemText?: ConversationReducerOptions["problemText"];
  /** The server has said that a turn of this conversation is over. Called while the state still
   *  changes. */
  onTurnOver?(key: string): void;
}

export interface TurnFlowState {
  conversations: ProviderState;
  /** Messages for the composer to take back, by conversation. */
  returned: Readonly<Record<string, ReturnedMessage>>;
}

export interface TurnFlow
  extends ConversationChanges, Omit<MessageSender, "sendAgain" | "sendWaiting">,
     Omit<TurnActions, "reset" | "endTurn">,
    Pick<TurnQueue, "add" | "withdraw"> {
  state: Readable<TurnFlowState>;
  /** To change what no operation here covers. */
  conversations: Conversations;
  reader: Omit<ConversationReader, "reset">;
  steps: Pick<AnswerSteps, "show" | "hide">;
  /** Keep a message for when the student is in its conversation. */
  giveBack(message: ReturnedMessage): void;
  /** The composer has taken the one of the open conversation. */
  acceptReturned(): void;
  /** What sends or repeats a question stops the turn of another version by itself. This is for who
   *  has to know beforehand whether that works. */
  makeRoom(): Promise<boolean> | undefined;
  /** Drop the new wording that was not sent in the open conversation. */
  forgetEdit(): void;
  /** Begin to work. Returns what ends it. With several users it ends when the last one has left,
   *  and closes everything. Sending before the first `start` is an error, and does nothing after
   *  the end. */
  start(): () => void;
  /** From now on, whenever another account takes over the page, and at once if one already has:
   *  close everything, forget the conversations and whatever else belonged to the last one, and
   *  open a new conversation. Returns what ends it. */
  followAccount(): () => void;
}

const SILENCE_CHECK_MS = 10_000;

export function createTurnFlow(options: TurnFlowOptions): TurnFlow {
  const { server = conversationServer, language, answerTimeoutMs } = options;
  const reduce = createConversationReducer({
    responseLanguage: language, problemText: options.problemText,
  });
  const store = createStepStore<TurnFlowState>(
    { conversations: initialState, returned: {} }, () => followUp(),
  );
  const { step } = store;
  const conversations: Conversations = {
    get: () => store.get().conversations,
    dispatch(action) {
      const state = store.get();
      const next = reduce(state.conversations, action);
      store.set(next === state.conversations ? state : { ...state, conversations: next });
      // Nobody can go back to a new conversation without an id. The question that ended there is
      // offered in the one that is open now.
      if (action.type === "STREAM_END" && action.key !== next.selectedKey &&
          next.sessions[action.key]?.sessionId === null) changes.ensureConversation();
    },
    step,
  };
  const setReturned = (returned: TurnFlowState["returned"]) =>
    store.set({ ...store.get(), returned });
  const giveBack = (message: ReturnedMessage) => {
    const { [message.sessionKey]: before, ...others } = store.get().returned;
    const now = before ? bothReturned(before, message) : message;
    setReturned({ ...others, [message.sessionKey]: now });
  };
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
    receive(key, event) {
      events.receive(key, event);
      if (event.type === "done") options.onTurnOver?.(key);
    },
    receiveRest: (key, event) =>
      conversations.dispatch({ type: "ADD_REST_OF_ANSWER", key, event }),
    settleSavedRows(key, event) {
      events.settleSavedRows(key, event);
      options.onTurnOver?.(key);
    },
    readStoppedAnswer(key, event) {
      events.readStoppedAnswer(key, event);
    },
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
    conversations, connections, reader, requests, report, giveBack,
  });
  const queue = createTurnQueue({
    conversations, connections, sendMessage: (...message) => void sender.sendWaiting(...message),
  });
  const toolChoice = options.turnSettings && createToolChoice(options.turnSettings);
  const sender = createMessageSender({
    conversations, connections, reader, queue, requests, server, report,
    toolChoice, giveBack, newDraftKey, isRunning, generation: getGeneration, language,
  });
  const actions = createTurnActions({
    conversations, connections, reader, queue, requests, sender, report,
    getSession: server.getSession, isRunning, generation: getGeneration, language,
  });

  const room = createTurnRoom({
    conversations, connections, queue, endTurn: actions.endTurn, report, generation: getGeneration,
  });

  async function edit(messageId: number, text: string): Promise<boolean> {
    const asked = generation;
    const { selectedKey: key, sessions } = conversations.get();
    const session = key ? sessions[key] : undefined;
    if (!key || !session) return false;
    conversations.dispatch({ type: "SET_UNSENT_EDIT", key, edit: null });
    const question = session.messages.find(({ id }) => id === messageId);
    const isSent = await room.whenFree(() => sender.edit(messageId, text), false, true);
    if (!isSent && asked === generation && conversations.get().selectedKey !== key &&
        question && text.trim()) {
      step(() => {
        conversations.dispatch({
          type: "SET_UNSENT_EDIT",
          key,
          edit: { questionId: messageId, submissionId: question.failedSubmissionId, text },
        });
        report.onProblem({ code: "editNotSent", title: session.sessionTitle });
      });
    }
    return isSent;
  }

  const changes = createConversationChanges({
    conversations, reader, server, report, newDraftKey, generation: getGeneration,
  });

  const forgetAccount = () => step(() => {
    generation += 1;
    connections.reset();
    requests.reset();
    reader.reset();
    steps.reset();
    queue.reset();
    actions.reset();
    room.reset();
    toolChoice?.reset();
    drop();
    conversations.dispatch({ type: "RESET_ACCOUNT" });
    setReturned({});
  });
  const checkAccount = () => step(() => {
    const now = recoveryPrincipal();
    if (now === account) return;
    account = now;
    // Until the server has said whose page this is, nothing here belongs to another account.
    if (accountKnown) {
      forgetAccount();
      report.onNotice({ code: "accountChanged" });
    }
    if (now !== null) accountKnown = true;
    changes.ensureConversation();
  });

  function followUp(): void {
    const before = store.get();
    deliver();
    const { selectedKey } = conversations.get();
    if (selectedKey && selectedKey !== shownKey) {
      steps.hideOthers(selectedKey);
      if (users > 0) toolChoice?.refresh();
    }
    shownKey = selectedKey;
    if (users > 0) {
      reader.readMissedTurns();
      room.look();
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
    room.reset();
  }

  return {
    state: store,
    conversations,
    reader,
    steps,
    // Skipping a practice question sends words that the student has not written.
    send: (...message) => room.whenFree(
      () => sender.send(...message), false, !message[4]?.masterySkip,
    ),
    edit,
    forgetEdit() {
      const { selectedKey: key } = conversations.get();
      if (key) conversations.dispatch({ type: "SET_UNSENT_EDIT", key, edit: null });
    },
    retryUnsent: (messageId) => room.whenFree(() => sender.retryUnsent(messageId), false),
    discardUnsent: sender.discardUnsent,
    stop: actions.stop,
    reply: actions.reply,
    regenerate: (replay) => room.whenFree(() => actions.regenerate(replay), undefined),
    answerAgain: () => room.whenFree(actions.answerAgain, undefined),
    makeRoom: () => room.make(true),
    retryFailed: actions.retryFailed,
    add: queue.add,
    withdraw: queue.withdraw,
    ...changes,
    giveBack,
    acceptReturned() {
      const { [conversations.get().selectedKey ?? ""]: _taken, ...returned } = store.get().returned;
      setReturned(returned);
    },
    start() {
      wasStarted = true;
      users += 1;
      if (users === 1) {
        // The student may come from the settings.
        toolChoice?.refresh();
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
    followAccount() {
      const stopFollowing = onRecoveryPrincipalChange(checkAccount);
      checkAccount();
      return stopFollowing;
    },
  };
}
