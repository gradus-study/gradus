// MIT-licensed project file (not derived from DeepTutor sources).
/** The one entry that an interface needs to hold conversations with the tutor. */
import { createStore, type Readable } from "../store";
import type { ConversationServer } from "./conversation-server";
import { turnSettingsServer } from "./conversation-server";
import { openConversation, type Conversation, type OpenedConversation } from "./conversation";
import type { SessionConfiguration } from "./conversation-state";
import type { MasteryMode } from "./mastery-mode";
import type { LiveProposals } from "./messages";
import { runningConversations } from "./open-conversation";
import type { ConnectTurn } from "./turn-connections";
import { createTurnFlow, type TurnFlowOptions } from "./turn-flow";
import type { TurnReport } from "./turn-report";
import type { TurnSettingsServer } from "./turn-settings";
import type { ReturnedMessage } from "./unsent-message";
import { MASTERY_WORKSPACE_MODE } from "./workspace-mode";

export interface ChatOptions extends TurnReport,
  Pick<TurnFlowOptions, "language" | "answerTimeoutMs" | "problemText"> {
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
   *  reads it again when that had failed. */
  open(id: string): Conversation;
  start(options?: NewConversation): Conversation;
  /** The ids of the conversations with an answer on its way. */
  answering: Readable<ReadonlySet<string>>;
  /** Begin to work, before anything is opened. Returns what ends it. */
  begin(): () => void;
}

const LOAD_LIMIT_MS = 30_000;

export function createChat(options: ChatOptions): Chat {
  const { language, courseProposals, turnSettings = turnSettingsServer } = options;
  const answering = createStore<ReadonlySet<string>>(new Set());
  const left = new Map<string, ReturnedMessage>();
  let current: OpenedConversation | null = null;
  let loading: AbortController | undefined;

  const flow = createTurnFlow({
    ...options,
    turnSettings,
    onNotice(notice) {
      if (notice.code === "accountChanged") {
        // What it still shows is not for this account.
        left.clear();
        loading?.abort();
        current?.setLoad("unavailable");
        current = null;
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
    const opened: OpenedConversation = openConversation({
      key, id, flow, language, left, isCurrent: () => current === opened,
      liveProposals: () => courseProposals?.get() ?? null,
    });
    current = opened;
    return opened;
  }

  function load(opened: OpenedConversation, id: string): void {
    const request = new AbortController();
    loading = request;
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
      .then((rows) => rows ? undefined : failed(), failed)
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
      const stops = [flow.start(), flow.followAccount(), courseProposals?.subscribe(look)];
      look();
      return () => stops.reverse().forEach((stop) => stop?.());
    },
  };
}
