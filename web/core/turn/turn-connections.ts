// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/features/chat/ChatStateAdapter.tsx.
/** The connections turns run over: one for each conversation that needs it, opened when something is
 *  sent or followed, and closed once its turn has reported everything. */
import type { ClientCommand } from "@/contracts/generated/turn-protocol";
import { hasPendingAskUserInMessages } from "./ask-user-state";
import type { Conversations } from "./conversation-reducer";
import type { SessionEntry } from "./conversation-state";
import { decideIdleTurnRecovery } from "./idle-recovery";
import type { ChatMessage, StreamEvent } from "./protocol";
import { SUBMIT_CONNECT_RETRY_INTERVAL_MS, SUBMIT_CONNECT_RETRY_LIMIT } from "./send-retry";
import type { ConnectionProblem, TurnReport } from "./turn-report";
import { UnifiedTurnClient } from "./UnifiedTurnClient";

export type TurnClient = Pick<
  UnifiedTurnClient,
  "connected" | "connect" | "disconnect" | "send" | "sendAwaitingAck" | "setResumeState"
>;
/** For the arguments see ``UnifiedTurnClient``. */
export type ConnectTurn = (
  ...handlers: ConstructorParameters<typeof UnifiedTurnClient>
) => TurnClient;

export interface TurnConnection {
  /** The conversation it serves. */
  key: string;
  client: TurnClient;
  /** The last answer to the tutor's question, with the id it is sent under. */
  replyCommand?: { fingerprint: string; commandId: string };
}

export interface TurnConnectionsOptions {
  conversations: Conversations;
  connect?: ConnectTurn;
  onProblem: TurnReport["onProblem"];
  /** A connection has news of the turn it serves. Called in a step. */
  receive(key: string, event: StreamEvent): void;
  /** A turn that the page has already ended had written this before the server took the stop. */
  receiveRest(key: string, event: StreamEvent): void;
  /** A turn that the page has already ended says under which ids it was saved. In a step. */
  settleSavedRows(key: string, event: StreamEvent): void;
  /** A retired turn may still report a stopped answer after its page state ended. */
  readStoppedAnswer(key: string, event: StreamEvent): void;
  /** Changes when the account does, or when the page is gone: what was asked before is void. */
  generation(): number;
  /** False when the page is gone, so that nothing opens a connection that nobody would close. */
  mayOpen(): boolean;
}

export interface SendOptions {
  /** Resolve with whether the server accepted it, not with whether it was handed over. */
  awaitAck?: boolean;
  /** False when the command itself asks for the turn's events: a new connection must not ask too. */
  resume?: boolean;
}

export interface TurnConnections {
  /** The connection of a conversation, if it has one. */
  get(key: string): TurnConnection | undefined;
  /** The same, opened if needed. Undefined when the page is gone. */
  open(key: string, options?: Pick<SendOptions, "resume">): TurnConnection | undefined;
  /** Hand over a command for the turn that is running here, as soon as there is a connection.
   *  Without one for too long, the turn ends as failed. False: it was not handed over. */
  send(key: string, command: ChatMessage | ClientCommand, options?: SendOptions): Promise<boolean>;
  /** The conversation is known under another key now. */
  move(key: string, newKey: string): void;
  /** Ask again for the news of running turns that have had none for this long. */
  resumeSilent(silentMs: number): void;

  /** A turn starts here. If the one before is not over yet, its connection keeps to itself what
   *  that one still reports. */
  noteTurnStart(key: string): void;
  /** How many turns this page has started here. */
  startedTurns(key: string): number;
  /** The turn has failed or was stopped but is not over: the server is still saving it and takes
   *  no other. `client` will report its end. */
  noteEnding(key: string, client: TurnClient): void;
  isEnding(key: string): boolean;
  /** Like `isEnding`, and still true when the connection was lost before the end was reported. The
   *  connection may come back with it; after a while nobody waits for it any more. */
  hasUnreportedEnd(key: string): boolean;
  /** The turn is over. Its connection stays a while for what the server sends after it. */
  finish(key: string): void;
  /** Let the next turn use a new connection. The old one stays a while: the DONE of its turn names
   *  the rows the server saved, and without them the next message could not name its parent. */
  retire(key: string, client: TurnClient): void;
  close(key: string): void;

  /** Close them all. */
  stop(): void;
  /** Close them all, and forget which turns are not over. */
  reset(): void;
}

/** How long a connection outlives its turn: long enough for the title the server gives the
 *  conversation, which comes up to 20 s after DONE. */
const KEEP_AFTER_TURN_MS = 25_000;
/** How long the connection of a turn that the page has ended waits for the server to end it too. */
const KEEP_RETIRED_MS = 15_000;
/** While a command waits for its connection, how many looks there are to one new attempt. */
const LOOKS_PER_ATTEMPT = 5;

export function createTurnConnections(options: TurnConnectionsOptions): TurnConnections {
  const { conversations, onProblem, generation } = options;
  const connect = options.connect ?? ((...handlers) => new UnifiedTurnClient(...handlers));
  const connections = new Map<string, TurnConnection>();
  /** Connections of turns the page has ended by itself, held until the turn reports what it saved. */
  const retired = new Set<TurnClient>();
  /** The turns that are not over, with the connection that will report their end. */
  const ending = new Map<string, { client: TurnClient; isLost: boolean }>();
  /** Those whose turn is over, held for what comes after it. */
  const finished = new Set<TurnClient>();
  /** Those that a command waits for in `send`, which decides itself when to give up. */
  const awaited = new Set<TurnClient>();
  const started = new Map<string, number>();
  const timers = new Set<ReturnType<typeof setTimeout>>();

  const sessionOf = (key: string) => conversations.get().sessions[key];
  const later = (work: () => void, delay: number) => {
    const timer = setTimeout(() => {
      timers.delete(timer);
      work();
    }, delay);
    timers.add(timer);
  };
  const waitsForStudent = ({ messages, activeTurnId }: SessionEntry) =>
    hasPendingAskUserInMessages(messages, activeTurnId);
  const failed = (key: string, problem: ConnectionProblem, submissionFailed = false) => {
    // What is sent next begins anew: this one has used up its attempts, and would first send
    // what it still holds. That of a turn the server has named goes on trying, and shows the rest
    // of the answer once it is back.
    if (!sessionOf(key)?.activeTurnId) close(key);
    conversations.dispatch({ type: "STREAM_END", key, status: "failed", problem, submissionFailed });
    onProblem(
      problem === "unreachable" ? { code: problem, turnEnded: true } : { code: problem },
    );
  };

  function retire(key: string, client: TurnClient): void {
    if (connections.get(key)?.client === client) connections.delete(key);
    retired.add(client);
    later(() => {
      if (!retired.delete(client)) return;
      client.disconnect();
      if (ending.get(key)?.client === client) conversations.step(() => ending.delete(key));
    }, KEEP_RETIRED_MS);
  }

  function createConnection(key: string): TurnConnection {
    const opened = generation();
    const current = () => opened === generation();
    const connection: TurnConnection = {
      key,
      client: connect(
        (event) => {
          if (!current()) return;
          const { client } = connection;
          // One that was lost and is back reports the end of its turn again, which the page would
          // take for the end of the next one.
          if (finished.has(client) && event.type !== "session_meta") return;
          if (!retired.has(client)) {
            conversations.step(() => options.receive(connection.key, event));
          } else if (event.type === "content") {
            options.receiveRest(connection.key, event);
          } else if (event.type === "done") {
            // The page already shows the turn as ended.
            conversations.step(() => {
              options.settleSavedRows(connection.key, event);
              options.readStoppedAnswer(connection.key, event);
              if (ending.get(connection.key)?.client === client) ending.delete(connection.key);
            });
            retired.delete(client);
            client.disconnect();
          }
        },
        () => {
          const { client } = connection;
          if (!current() || retired.has(client) || awaited.has(client)) return;
          const session = sessionOf(connection.key);
          if (session?.isStreaming && !waitsForStudent(session)) {
            failed(connection.key, "connectionLost");
          }
        },
        () => {
          const { client } = connection;
          // Nobody knows when its end will be reported now, so a waiting message goes.
          const end = ending.get(connection.key);
          if (!current() || !end || end.client !== client || end.isLost) return;
          conversations.step(() => {
            ending.set(connection.key, { client, isLost: true });
            if (!retired.has(client)) retire(connection.key, client);
          });
        },
      ),
    };
    return connection;
  }

  function open(
    key: string, { resume = true }: Pick<SendOptions, "resume"> = {},
  ): TurnConnection | undefined {
    if (!options.mayOpen()) return undefined;
    const session = sessionOf(key);
    const existing = connections.get(key);
    if (existing) {
      if (session) existing.client.setResumeState(session.activeTurnId, session.lastSeq);
      if (!existing.client.connected) existing.client.connect();
      return existing;
    }
    const connection = createConnection(key);
    connections.set(key, connection);
    if (resume && session?.activeTurnId) {
      connection.client.setResumeState(session.activeTurnId, session.lastSeq);
    }
    connection.client.connect();
    return connection;
  }

  function send(
    key: string,
    command: ChatMessage | ClientCommand,
    sendOptions: SendOptions = {},
    attempt = 0,
  ): Promise<boolean> {
    if (attempt > 0 && !sessionOf(key)?.isStreaming) return Promise.resolve(false);
    const isLook = attempt % LOOKS_PER_ATTEMPT > 0;
    const client = (isLook && connections.get(key) || open(key, sendOptions))?.client;
    if (!client) return Promise.resolve(false);
    // The client reconnects by itself and holds on to such a command, so failing to connect must
    // not end the turn, which is already running.
    if (sendOptions.awaitAck) return client.sendAwaitingAck(command);
    if (client.connected) {
      client.send(command);
      return Promise.resolve(true);
    }
    if (attempt >= SUBMIT_CONNECT_RETRY_LIMIT) {
      console.error("WebSocket failed to connect after retries");
      // The command never left this page.
      failed(key, "unreachable", true);
      return Promise.resolve(false);
    }
    awaited.add(client);
    return new Promise((resolve) => {
      later(() => {
        awaited.delete(client);
        // The student has stopped it, and may have sent something else already.
        if (connections.get(key)?.client !== client) return resolve(false);
        resolve(send(key, command, sendOptions, attempt + 1));
      }, SUBMIT_CONNECT_RETRY_INTERVAL_MS);
    });
  }

  function close(key: string): void {
    const connection = connections.get(key);
    connections.delete(key);
    connection?.client.disconnect();
  }

  function resumeSilent(silentMs: number): void {
    for (const [key, session] of Object.entries(conversations.get().sessions)) {
      const decision = decideIdleTurnRecovery({
        isStreaming: session.isStreaming,
        hasPendingUserInput: waitsForStudent(session),
        activeTurnId: session.activeTurnId,
        lastSeq: session.lastSeq,
        updatedAt: session.updatedAt,
        now: Date.now(),
        idleTimeoutMs: silentMs,
      });
      if (decision.kind === "none") continue;
      // Not again at the next look. Silence does not prove that a turn is over, so it goes on.
      conversations.dispatch({ type: "STREAM_TOUCH", key });
      if (decision.kind === "resubscribe") void send(key, decision.message);
    }
  }

  function stop(): void {
    connections.forEach(({ client }) => client.disconnect());
    connections.clear();
    retired.forEach((client) => client.disconnect());
    retired.clear();
    finished.forEach((client) => client.disconnect());
    finished.clear();
    awaited.clear();
    timers.forEach(clearTimeout);
    timers.clear();
  }

  return {
    get: (key) => connections.get(key),
    open,
    send,
    move(key, newKey) {
      const connection = connections.get(key);
      if (key === newKey || !connection) return;
      connections.delete(key);
      connection.key = newKey;
      connections.set(newKey, connection);
    },
    resumeSilent,
    noteTurnStart(key) {
      started.set(key, (started.get(key) ?? 0) + 1);
      const client = ending.get(key)?.client;
      ending.delete(key);
      if (client && !retired.has(client)) retire(key, client);
    },
    startedTurns: (key) => started.get(key) ?? 0,
    noteEnding: (key, client) => void ending.set(key, { client, isLost: false }),
    isEnding: (key) => ending.get(key)?.isLost === false,
    hasUnreportedEnd: (key) => ending.has(key),
    finish(key) {
      ending.delete(key);
      const connection = connections.get(key);
      if (!connection) return;
      connections.delete(key);
      finished.add(connection.client);
      later(() => {
        finished.delete(connection.client);
        connection.client.disconnect();
      }, KEEP_AFTER_TURN_MS);
    },
    retire,
    close,
    stop,
    reset() {
      stop();
      ending.clear();
    },
  };
}
