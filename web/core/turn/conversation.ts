// MIT-licensed project file (not derived from DeepTutor sources).
/** The open conversation: what an interface shows of it, and what the student can do in it. */
import { createStore, type Readable } from "../store";
import type { MessageAttachment } from "./attachments";
import { createSessionEntry, type SessionEntry } from "./conversation-state";
import {
  settingsOf, statusOf, type OwnState, type Settings, type Status,
} from "./conversation-status";
import { keepSame } from "./keep-same";
import { createMessageList, type LiveProposals, type Message } from "./messages";
import type { TurnFlow } from "./turn-flow";
import { hasTurn, runsInOtherVersion } from "./versions";

/** Only the conversation that was opened last does anything. Another one stays as it was, and its
 *  functions answer as if nothing had been taken; what its tutor writes arrives all the same. */
export interface Conversation {
  /** Never changes, also not when the server gives a new conversation its id. */
  readonly key: string;
  messages: Readable<readonly Message[]>;
  status: Readable<Status>;
  settings: Readable<Settings>;

  /** Ask something. While another question or its answer is on its way it waits for that. Resolves
   *  with what was taken and can leave the composer; for the rest `status` or a reported problem
   *  has the reason. */
  ask(message: { text: string; files?: MessageAttachment[] }):
    Promise<{ text: boolean; files: boolean }>;
}

export interface ConversationOptions {
  key: string;
  /** The one the server has under this id; a new one otherwise. */
  id: string | null;
  flow: TurnFlow;
  language(): string;
  /** Whether it is the one that was opened last. */
  isCurrent(): boolean;
  liveProposals(): LiveProposals | null;
}

export interface OpenedConversation {
  conversation: Conversation;
  /** Show what the state is now. */
  look(): void;
  /** How far reading it is. */
  setLoad(load: OwnState["load"]): void;
  /** The key it has in the state. */
  stateKey(): string;
  noteTurnOver(): void;
}

export function openConversation(options: ConversationOptions): OpenedConversation {
  const { key, flow, isCurrent, language } = options;
  const drawMessages = createMessageList();
  const empty = createSessionEntry(key, language(), options.id);
  let stateKey = key;
  let load: OwnState["load"] = null;
  let endedTurns = 0;
  let working = 0;

  function find(): SessionEntry | undefined {
    const { sessions } = flow.state.get().conversations;
    const session = sessions[stateKey] ??
      Object.values(sessions).find(({ boundFromKey }) => boundFromKey === stateKey);
    stateKey = session?.key ?? stateKey;
    return session;
  }
  /** Undefined when nothing can be done in it. */
  function here(): SessionEntry | undefined {
    const session = isCurrent() ? find() : undefined;
    return session?.key === flow.state.get().conversations.selectedKey ? session : undefined;
  }
  const isAnswering = (session: SessionEntry | undefined) =>
    Boolean(session && hasTurn(session) && !runsInOtherVersion(session));

  function draw() {
    const found = find();
    const session = found ?? empty;
    const { returned } = flow.state.get();
    const messages = drawMessages(session, options.liveProposals());
    return {
      messages,
      status: statusOf(session, messages, {
        load: found ? null : load,
        isBusy: working > 0, endedTurns,
        returned: returned?.sessionKey === stateKey ? returned : null,
      }),
      settings: settingsOf(session),
    };
  }
  const drawn = draw();
  const messages = createStore(drawn.messages);
  const status = createStore(drawn.status);
  const settings = createStore(drawn.settings);
  const look = () => {
    if (!isCurrent()) return;
    const now = draw();
    messages.set(now.messages);
    status.set(keepSame(status.get(), now.status));
    settings.set(keepSame(settings.get(), now.settings));
  };

  async function busy<R>(work: () => Promise<R>): Promise<R> {
    working += 1;
    look();
    try {
      return await work();
    } finally {
      working -= 1;
      look();
    }
  }
  /** Resolves as soon as the question of `work` is on screen: bringing it to the server can take
   *  longer, and when that fails it stands there as unsent. That a turn runs says nothing: it can
   *  come from another page, or be of a message that waited behind this one. */
  function onScreen(
    work: Promise<boolean>, isShown: () => boolean,
  ): Promise<boolean> {
    return new Promise((resolve, reject) => {
      const check = () => {
        if (isShown()) finish(true);
      };
      const stop = flow.state.subscribe(check);
      const finish = (isTaken: boolean) => {
        stop();
        resolve(isTaken);
      };
      check();
      work.then(finish, (error) => {
        stop();
        reject(error);
      });
    });
  }

  async function ask(
    { text, files = [] }: Parameters<Conversation["ask"]>[0],
  ): ReturnType<Conversation["ask"]> {
    const nothing = { text: false, files: false };
    const session = here();
    if (!session || (!text.trim() && !files.length)) return nothing;
    if (working > 0 || isAnswering(session)) {
      // Words alone can be read by the turn that runs.
      flow.add({
        content: text, send: [text, files], steerable: Boolean(text.trim()) && !files.length,
      });
      return { text: true, files: true };
    }
    const before = new Set(session.messages.map(({ id }) => id));
    // Only this page adds rows without an id from the server; an unsent one has such an id too.
    const isShown = () => Boolean(find()?.messages.some((row) =>
      row.role === "user" && (row.id ?? 0) < 0 && !row.failedSubmission && !before.has(row.id) &&
      row.content === text && (row.attachments?.length ?? 0) === files.length));
    const isSent = await busy(() => onScreen(flow.send(text, files), isShown));
    return isSent ? { text: true, files: true } : nothing;
  }

  return {
    conversation: { key, messages, status, settings, ask },
    look,
    setLoad(now) {
      load = now;
      look();
    },
    stateKey: () => find()?.key ?? stateKey,
    noteTurnOver: () => void (endedTurns += 1),
  };
}
