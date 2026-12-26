// MIT-licensed project file (not derived from DeepTutor sources).
/** The one entry that an interface needs to hold conversations with the tutor.
 */
import { createComposers } from "../composer/composer";
import { createDrafts } from "../composer/drafts";
import { createStore, type Readable } from "../store";
import {
  conversationServer, turnSettingsServer, type ConversationServer,
} from "./conversation-server";
import { openConversation, type Conversation, type OpenedConversation } from "./conversation";
import type { SessionConfiguration } from "./conversation-state";
import type { MasteryMode } from "./mastery-mode";
import type { LiveProposals } from "./messages";
import { runningConversations } from "./open-conversation";
import type { ConnectTurn } from "./turn-connections";
import { createTurnFlow, type TurnFlowOptions } from "./turn-flow";
import type { TurnReport } from "./turn-report";
import type { TurnSettingsServer } from "./turn-settings";
import { MASTERY_WORKSPACE_MODE } from "./workspace-mode";

export interface ChatOptions extends TurnReport,
  Pick<TurnFlowOptions, "language" | "problemText">,
  Partial<Pick<TurnFlowOptions, "answerTimeoutMs">> {
  /** The usual ones are where this page came from. */
  server?: ConversationServer;
  turnSettings?: TurnSettingsServer & Pick<typeof turnSettingsServer, "changeLearningMode">;
  connect?: ConnectTurn;
  /** How the course proposals in the answers stand by now. Without it none are shown. */
  courseProposals?: Readable<LiveProposals | null>;
}

/** In learning mode the course brings its own books. `begin` is `study` when it is left out. */
export type NewConversation =
  | { mode?: "normal"; books?: string[]; webSearch?: boolean }
  | { mode: "learning"; begin?: MasteryMode; pathId?: string };

export interface Chat {
  /** Open a saved conversation. For the one that is open already this gives the same object, and
   *  reads it again when that had failed. After another account has taken over, the objects from
   *  before do nothing any more: `start` a new conversation, or open one of the new account. */
  open(id: string): Conversation;
  start(options?: NewConversation): Conversation;
  /** The ids of the conversations with an answer on its way. */
  answering: Readable<ReadonlySet<string>>;
  /** Begin to work, after `checkAccount()` and before anything is opened. Returns what ends it. */
  begin(): () => void;
}

const LOAD_LIMIT_MS = 30_000;
/** What the server has for a student who has not chosen another time (`chat_response_timeout`). */
const ANSWER_TIMEOUT_MS = 180_000;

export function createChat(options: ChatOptions): Chat {
  const {
    language, courseProposals, server = conversationServer, turnSettings = turnSettingsServer,
  } = options;
  const answering = createStore<ReadonlySet<string>>(new Set());
  let current: OpenedConversation | null = null;
  let loading: AbortController | undefined;
  const drafts = createDrafts();
  const openComposer = createComposers(drafts, options.onProblem);

  const flow = createTurnFlow({
    ...options,
    server,
    answerTimeoutMs: options.answerTimeoutMs ?? (() => ANSWER_TIMEOUT_MS),
    turnSettings,
    onNotice(notice) {
      if (notice.code === "accountChanged") {
        // What it still shows is not for this account.
        loading?.abort();
        current?.setLoad("accountChanged");
        const before = current;
        current = null;
        before?.leave();
      }
      options.onNotice(notice);
    },
    onTurnOver(key) {
      if (key !== current?.stateKey()) return;
      current.noteTurnOver();
      // The end of a stopped turn can change nothing else.
      queueMicrotask(look);
    },
  });
  function look() {
    current?.look();
    const running = Object.keys(runningConversations(flow.state.get().conversations.sessions));
    const before = answering.get();
    if (running.length !== before.size || running.some((id) => !before.has(id))) {
      answering.set(new Set(running));
    }
  }
  flow.state.subscribe(look);

  function show(key: string, id: string | null): OpenedConversation {
    // Reading it takes in what came last; from here on the one before no longer changes.
    current?.conversation.status.get();
    const before = current;
    const opened: OpenedConversation = openConversation({
      key, id, flow, language, isCurrent: () => current === opened, openComposer,
      server: {
        getSession: server.getSession, changeLearningMode: turnSettings.changeLearningMode,
      },
      onProblem: options.onProblem, onNotice: options.onNotice,
      liveProposals: () => courseProposals?.get() ?? null,
    });
    current = opened;
    before?.leave();
    opened.enter();
    return opened;
  }

  function load(opened: OpenedConversation, id: string): void {
    const request = new AbortController();
    loading = request;
    const isRead = opened.reading();
    const isInMemory = flow.reader.showCached(id);
    opened.setLoad("loading");
    let isLate = false;
    const timer = setTimeout(() => {
      isLate = true;
      request.abort();
    }, LOAD_LIMIT_MS);
    const failed = () => {
      if (current === opened && (isLate || !request.signal.aborted)) opened.setLoad("unavailable");
    };
    // The server may not end a request that was given up.
    request.signal.addEventListener("abort", failed);
    flow.reader.read(id, { signal: request.signal, revalidate: isInMemory })
      .then((rows) => rows ? isRead() : failed(), failed)
      .finally(() => clearTimeout(timer));
  }

  return {
    answering,
    open(id) {
      const { sessions } = flow.state.get().conversations;
      const key = current?.stateKey();
      const isOpen = current && (key === id || (key && sessions[key]?.sessionId === id));
      if (current && isOpen) {
        if (current.conversation.status.get().phase === "unavailable") load(current, id);
        return current.conversation;
      }
      loading?.abort();
      const opened = show(id, id);
      load(opened, id);
      return opened.conversation;
    },
    start(given = {}) {
      loading?.abort();
      const configuration: SessionConfiguration = given.mode === "learning" ? {
        workspaceMode: MASTERY_WORKSPACE_MODE, masterySessionMode: given.begin ?? "study",
        masteryPathId: given.pathId ?? null,
      } : { knowledgeBases: given.books };
      const opened = show(flow.startConversation(configuration), null);
      if (given.mode !== "learning" && given.webSearch !== undefined) {
        flow.change({ webSearch: given.webSearch });
      }
      opened.look();
      return opened.conversation;
    },
    begin() {
      const stops = [drafts.begin(), flow.start(), flow.followAccount(), courseProposals?.subscribe(look)];
      look();
      return () => stops.reverse().forEach((stop) => stop?.());
    },
  };
}
