// MIT-licensed project file (not derived from DeepTutor sources).
/** The open conversation: what an interface shows of it, and what the student can do in it. */
import type { Composer, ComposerPlace, OpenedComposer } from "../composer/composer";
import { ApiError } from "../http/errors";
import { createStore, type Readable } from "../store";
import type { AskUserAnswer } from "./ask-user-card";
import {
  hasPendingAskUserInMessages, isAskUserAnswer, isRepeatedWhole, pendingAskUserCard,
} from "./ask-user-state";
import type { MessageAttachment } from "./attachments";
import type { ConversationServer, turnSettingsServer } from "./conversation-server";
import {
  createSessionEntry, type MessageItem, type SessionEntry,
} from "./conversation-state";
import {
  settingsOf, statusOf, type OwnState, type Settings, type Status,
} from "./conversation-status";
import { keepSame } from "./keep-same";
import type { MasteryMode } from "./mastery-mode";
import { collectMasteryQuestions } from "./mastery-question";
import {
  createMessageList, questionKey, type LiveProposals, type Message, type TutorQuestion,
} from "./messages";
import type { ResearchOutline } from "./research";
import { askInTime } from "./time-limit";
import type { TurnFlow } from "./turn-flow";
import type { TurnReport } from "./turn-report";
import type { TutorReply } from "./tutor-reply";
import { isEditOf, type ReturnedMessage } from "./unsent-message";
import { hasTurn, messagesInView, runsInOtherVersion } from "./versions";
import { MASTERY_WORKSPACE_MODE } from "./workspace-mode";

const RESEARCH = "deep_research";
/** While an answer is written, how long its readers wait at least to hear of the next words. */
const ANSWER_STEP_MS = 50;

/** A message is named by its key: one that is not saved has no id.
 *
 *  Only the conversation that was opened last does anything. Another one stays as it was, and its
 *  functions answer as if nothing had been taken; what its tutor writes arrives all the same. */
export interface Conversation {
  /** Never changes, also not when the server gives a new conversation its id. */
  readonly key: string;
  /** While an answer is written, those who follow it hear of it some twenty times a second. */
  messages: Readable<readonly Message[]>;
  status: Readable<Status>;
  settings: Readable<Settings>;
  /** Where the student writes the next message. Who uses it leaves `status.returned` to it. */
  readonly composer: Composer;

  /** Say something: a question, or in words the answer to what the tutor asks. While another
   *  question or its answer is on its way it waits, or is read by the running turn. Resolves with
   *  what was taken and can leave the composer; for the rest `status` or a reported problem has the
   *  reason. When the student has left meanwhile, it is in `returned` for when they are back.
   *  Asked while `editQuestion` is getting ready, it goes below the old wording. */
  ask(message: { text: string; files?: MessageAttachment[] }): Promise<Taken>;
  /** The turn goes on when the server does not confirm this, and a problem is reported. */
  stop(): Promise<void>;
  /** Write the last answer again, or try its question again when it failed. */
  answerAgain(): Promise<void>;
  /** One of `status.waiting`: its words, files and quotes are in the composer again. */
  takeBack(waitingId: string): void;

  /** False: it was not sent, and the words should stay in the editor. */
  editQuestion(key: string, text: string): Promise<boolean>;
  /** Drop `status.unsentEdit`, and that the next question takes the place of another. */
  forgetEdit(): void;
  /** The id is one of `Message.versions`. */
  showVersion(id: number): void;
  /** Together with its answer. False while a question is on its way. */
  deleteQuestion(key: string): Promise<boolean>;
  sendUnsent(key: string): Promise<boolean>;
  discardUnsent(key: string): boolean;

  /** `accepted`: the question has this answer. `alreadyAnswered`: it has another one, and a
   *  problem is reported. `gone`: it does not wait for one any more. `unconfirmed`: this may have
   *  arrived or not, or another answer is on its way; it can be given again. */
  replyToTutor(card: TutorQuestion, answers: AskUserAnswer[]): Promise<Reply>;
  /** One text, or one for each part of the question. False while a turn runs. */
  answerPractice(questionId: string, answer: string | AskUserAnswer[]): Promise<boolean>;
  /** `words` say in the conversation what the student did. */
  skipPractice(questionId: string, words: string): Promise<boolean>;
  /** Not while a turn runs, and only in learning mode. */
  switchLearningMode(mode: MasteryMode): Promise<boolean>;
  /** Confirm the outline of a research, as the student has changed it. */
  startResearch(key: string, outline: ResearchOutline["sub_topics"]): Promise<boolean>;

  /** Read all the steps behind a saved answer. */
  showSteps(key: string): Promise<void>;
  hideSteps(key: string): void;
  /** For the next questions. */
  change(settings: Partial<Settings>): void;
  /** Fails when the server does. */
  rename(title: string): Promise<void>;
  /** The composer has what was in `status.returned`. */
  tookReturned(): void;
}

export interface Taken { text: boolean; files: boolean }
type Edit = ReturnedMessage["edit"];
/** With the id of a message that waits. */
type Said = Taken & { waitingId?: string };
export type Reply = "accepted" | "alreadyAnswered" | "gone" | "unconfirmed";
const ALL: Taken = { text: true, files: true };
const NOTHING: Taken = { text: false, files: false };

export interface ConversationOptions {
  key: string;
  /** The one the server has under this id; a new one otherwise. */
  id: string | null;
  flow: TurnFlow;
  language(): string;
  /** Whether it is the one that was opened last. */
  isCurrent(): boolean;
  liveProposals(): LiveProposals | null;
  server: Pick<ConversationServer, "getSession"> &
    Pick<typeof turnSettingsServer, "changeLearningMode">;
  openComposer(place: ComposerPlace, id: string | null): OpenedComposer;
  onProblem: TurnReport["onProblem"];
  onNotice: TurnReport["onNotice"];
}

export interface OpenedConversation {
  conversation: Conversation;
  /** Show what the state is now. */
  look(): void;
  /** It is being read from the server. Call the result once all of it is there. */
  reading(): () => void;
  /** How far reading it is. */
  setLoad(load: OwnState["load"]): void;
  /** The key it has in the state. */
  stateKey(): string;
  noteTurnOver(): void;
  /** It is the open one now: what is written from here on is written in it. */
  enter(): void;
  /** Another one is open now, or none. */
  leave(): void;
}

export function openConversation(options: ConversationOptions): OpenedConversation {
  const { key, flow, isCurrent, language, server, onProblem } = options;
  const drawMessages = createMessageList();
  const empty = createSessionEntry(key, language(), options.id);
  let stateKey = key;
  let load: OwnState["load"] = null;
  let endedTurns = 0;
  /** What is being got ready and is not on screen yet. */
  const working = new Set<Promise<unknown>>();
  /** How much of it is a question or an answer. What is asked meanwhile waits for that. */
  let sending = 0;
  let switching: Promise<boolean> | undefined;
  /** Where the next question goes, when it is a new wording that came back. */
  let rewording: Edit;
  let replying: { given: string; outcome: Promise<Reply> } | undefined;
  /** The question that waits, once something was said to it. `isAnswered`: it turned out to have
   *  another answer, which the page does not know yet. */
  let posed: { turnId: string; card: string; said: Set<string>; isAnswered: boolean } | undefined;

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
  const cardOf = (session: SessionEntry | undefined, turnId: string | null | undefined) =>
    pendingAskUserCard(session?.messages.flatMap(({ events = [] }) => events), turnId);
  const isAnswering = (session: SessionEntry | undefined) =>
    Boolean(session && hasTurn(session) && !runsInOtherVersion(session));

  function draw() {
    const found = find();
    const session = found ?? empty;
    const messages = drawMessages(session, options.liveProposals());
    return {
      messages,
      status: statusOf(session, messages, {
        load: found ? null : load,
        isBusy: working.size > 0, endedTurns,
        returned: flow.state.get().returned[stateKey] ?? null, rewording,
      }),
      settings: settingsOf(session),
    };
  }
  let drawn = draw();
  let isOutdated = false;
  let toldAt = 0;
  let telling: ReturnType<typeof setTimeout> | undefined;
  function latest() {
    if (isOutdated && isCurrent()) {
      isOutdated = false;
      const { messages: rows, status: now, settings: chosen } = draw();
      drawn = {
        messages: rows, status: keepSame(drawn.status, now),
        settings: keepSame(drawn.settings, chosen),
      };
    }
    return drawn;
  }
  /** Asking for it always gives the latest; hearing of it can come a little later. */
  const readable = <T>(read: () => T) => {
    const told = createStore(read());
    return { get: read, subscribe: told.subscribe, tell: () => told.set(read()) };
  };
  const messages = readable(() => latest().messages);
  const status = readable(() => latest().status);
  const settings = readable(() => latest().settings);
  function tell() {
    clearTimeout(telling);
    telling = undefined;
    for (const each of [messages, status, settings]) each.tell();
    toldAt = Date.now();
  }
  const look = () => {
    if (!isCurrent()) return;
    const session = find();
    if (session && !messagesInView(session).some((row) => isEditOf(rewording, row))) {
      rewording = undefined;
    }
    // A later question of the turn can have the same id.
    if (posed && cardOf(session, posed.turnId) !== posed.card) posed = undefined;
    isOutdated = true;
    // Each time goes through all of the answer, which grows by many small pieces.
    const wait = session?.isStreaming && drawn.status.phase === "answering"
      ? Math.min(toldAt + ANSWER_STEP_MS - Date.now(), ANSWER_STEP_MS) : 0;
    if (wait <= 0) tell();
    else telling ??= setTimeout(tell, wait);
  };

  async function busy<R>(work: () => Promise<R>): Promise<R> {
    const running = work();
    working.add(running);
    look();
    try {
      return await running;
    } finally {
      working.delete(running);
      look();
    }
  }
  /** Resolves as soon as the question of `work` is on screen: bringing it to the server can take
   *  longer, and when that fails it stands there as unsent. That a turn runs says nothing: it can
   *  come from another page, or be of a message that waited behind this one. */
  function onScreen(work: Promise<boolean>, isShown: () => boolean): Promise<boolean> {
    sending += 1;
    return new Promise<boolean>((resolve, reject) => {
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
    }).finally(() => void (sending -= 1));
  }

  /** Whether a question with these words has come on screen since now. */
  function watchFor(text: string, files?: MessageAttachment[]): () => boolean {
    const before = new Set(find()?.messages.map(({ id }) => id));
    // Only this page adds rows without an id from the server; an unsent one has such an id too.
    return () => Boolean(find()?.messages.some((row) =>
      row.role === "user" && (row.id ?? 0) < 0 && !row.failedSubmission && !before.has(row.id) &&
      row.content === text && (!files || (row.attachments?.length ?? 0) === files.length)));
  }
  /** For what is a turn of its own, and cannot wait for another one. `text` is null when it adds
   *  no question. */
  async function sendNow(text: string | null, send: () => Promise<boolean>): Promise<boolean> {
    const session = here();
    if (!session || isAnswering(session) || working.size) return false;
    const isShown = text === null ? () => isAnswering(find()) : watchFor(text);
    return busy(() => onScreen(send(), isShown));
  }
  function rowOf(messageKey: string): MessageItem | undefined {
    const session = here();
    return session && messagesInView(session).find((row) => row.role === "user" &&
      [questionKey(row), `${questionKey(row)}:${row.id}`].includes(messageKey));
  }
  const idOf = (messageKey: string) =>
    here() && messages.get().find((message) => message.key === messageKey)?.id;

  /** The server also says that nothing waits when the reply came a second time, after the
   *  connection was lost, and it has taken the first. Only the question itself tells. */
  async function outcomeOf(
    said: Exclude<TutorReply, string>, card: string, turnId: string, isUnclear: boolean,
  ): Promise<Reply> {
    const { messages: rows = [], sessionId } = find() ?? {};
    let isTaken = isAskUserAnswer(said, rows, card, turnId);
    if (isTaken === undefined && sessionId) {
      const saved = await askInTime((signal) => server.getSession(sessionId, signal));
      isTaken = isAskUserAnswer(said, saved.messages ?? [], card, turnId);
      if (isTaken === undefined && saved.active_turns?.length) {
        throw new Error("The answer is not saved yet");
      }
    }
    if (isTaken === undefined || !find()) return "gone";
    if (isTaken && !isUnclear) return "accepted";
    if (posed) posed.isAnswered = true;
    onProblem({ code: "alreadyAnswered" });
    return "alreadyAnswered";
  }
  async function giveReply(given: Exclude<TutorReply, string>): Promise<Reply> {
    const session = find();
    // For another turn, or without any, nothing is sent.
    const active = session?.activeTurnId;
    const turnId = (given.turnId ?? active) === active ? active : null;
    const card = cardOf(session, turnId);
    const { text } = given;
    if (card && turnId) {
      if (posed?.card !== card || posed.turnId !== turnId) {
        posed = { turnId, card, said: new Set(), isAnswered: false };
      }
      if (text) posed.said.add(text);
    }
    // The server does not repeat enough to tell two long ones apart.
    const isUnclear = Boolean(text && !isRepeatedWhole(text) && posed && posed.said.size > 1);
    try {
      if (await flow.reply(given)) return "accepted";
      return card && turnId ? await outcomeOf(given, card, turnId, isUnclear) : "gone";
    } catch {
      // Another account has nothing to do with it.
      if (find()) onProblem({ code: "replyUnconfirmed" });
      return "unconfirmed";
    }
  }
  /** One at a time: the server would keep a second one for the next question. */
  function reply(said: Exclude<TutorReply, string>): Promise<Reply> {
    const given = JSON.stringify(said);
    if (replying?.given === given) return replying.outcome;
    if (replying) return Promise.resolve("unconfirmed");
    const outcome = busy(() => giveReply(said)).finally(() => void (replying = undefined));
    replying = { given, outcome };
    return outcome;
  }

  async function say(
    text: string, files: MessageAttachment[], asksBack: boolean, edit: Edit,
  ): Promise<Said> {
    if (asksBack) {
      const outcome = await reply({ text });
      if (outcome !== "gone") return { text: outcome === "accepted", files: false };
    }
    if (switching) await switching;
    const session = here();
    if (!session) return NOTHING;
    // A research or another kind of answer that was asked for once does not go on by itself.
    if (session.activeCapability) flow.change({ activeCapability: null });
    let waitingId: string | undefined;
    const sendQuestion = () => {
      const isShown = watchFor(text, files);
      return onScreen(flow.send(text, files, undefined, undefined, edit && {
        parentMessageId: edit.parentMessageId, editedMessageId: edit.messageId,
        editedSubmissionId: edit.submissionId,
      }), isShown);
    };
    if (isAnswering(session) || sending > 0) {
      // It would lose its place there.
      if (edit) return NOTHING;
      // Words alone can be read by the turn that runs.
      waitingId = flow.add({ content: text, send: [text, files], steerable: !files.length });
    } else if (await sendQuestion()) {
      rewording = undefined;
    } else {
      return NOTHING;
    }
    if (asksBack) options.onNotice({ code: "sentAsMessage" });
    return waitingId ? { ...ALL, waitingId } : ALL;
  }

  const waitsForStudent = (session: SessionEntry) => !runsInOtherVersion(session) &&
    session.activeTurnId !== null && session.status !== "completed" &&
    hasPendingAskUserInMessages(session.messages, session.activeTurnId);
  /** What was not taken stays with the caller, and so does `edit`, the question that it is a wording
   *  of. Such a wording is no answer to the tutor. */
  async function askNow(text: string, files: MessageAttachment[], edit?: Edit): Promise<Said> {
    const session = here();
    if (!session || (!text.trim() && !files.length)) return NOTHING;
    if (edit && !messagesInView(session).some((row) => isEditOf(edit, row))) return NOTHING;
    const card = pendingAskUserCard(messagesInView(session).at(-1)?.events);
    const asksBack = !edit && Boolean(text.trim() && card) && !runsInOtherVersion(session) &&
      !(posed?.isAnswered && posed.card === card && posed.turnId === session.activeTurnId);
    // The question takes one answer in words, and the one before may still arrive.
    if (asksBack ? working.size : !text.trim() && waitsForStudent(session)) return NOTHING;
    return busy(() => say(text, files, asksBack, edit ?? rewording));
  }
  async function ask({ text, files = [] }: Parameters<Conversation["ask"]>[0]): Promise<Taken> {
    if (!here()) return NOTHING;
    const { waitingId: _own, ...taken } = await askNow(text, files);
    if (!taken.text && !here() && find()) {
      flow.giveBack({
        sessionKey: stateKey, content: text, attachments: files, missing: [], edit: rewording,
      });
    }
    return taken;
  }

  async function stop(): Promise<void> {
    // What is on its way to the screen goes out first; it can only be stopped then.
    if (here() && !isAnswering(find())) await Promise.allSettled([...working]);
    if (isAnswering(here())) await flow.stop();
  }

  async function answerPractice(
    questionId: string, answer: string | AskUserAnswer[],
  ): Promise<boolean> {
    const session = here();
    if (!session) return false;
    const parts = typeof answer === "string" ? [] : answer;
    const all = messagesInView(session)
      .map(({ events }) => collectMasteryQuestions(events).get(questionId)?.questions)
      .findLast(Boolean) ?? [];
    const text = typeof answer === "string" ? answer.trim() : parts.map((part) =>
      `${all.findIndex((item) => item.questionId === part.questionId) + 1}. ${part.text}`)
      .join("\n");
    if (!text) return false;
    const masteryAnswer = {
      question_id: questionId, text,
      ...(parts.length
        ? { answers: Object.fromEntries(parts.map((part) => [part.questionId, part.text])) } : {}),
    };
    return sendNow(text, () => flow.send(text, undefined, undefined, undefined, { masteryAnswer }));
  }

  async function changeMode({ sessionId, masteryPathId }: SessionEntry, mode: MasteryMode) {
    let [pathId, agreed] = [masteryPathId, mode];
    if (sessionId) {
      try {
        // The conversation can have been filed under another course since it was read.
        const { preferences } = await askInTime((signal) => server.getSession(sessionId, signal));
        pathId = preferences?.mastery_path_id || null;
        const path = pathId;
        if (path) agreed = await askInTime(() => server.changeLearningMode(path, sessionId, mode));
      } catch (error) {
        const isRefusal = error instanceof ApiError && (error.status ?? 500) < 500;
        if (find()) {
          onProblem(isRefusal
            ? { code: "refused", message: error.message } : { code: "learningModeNotChanged" });
        }
        return false;
      }
    }
    const session = find();
    if (!session) return false;
    flow.configure({ masterySessionMode: agreed, masteryPathId: pathId }, session.key);
    return true;
  }
  async function switchLearningMode(mode: MasteryMode): Promise<boolean> {
    const session = here();
    if (!session || session.workspaceMode !== MASTERY_WORKSPACE_MODE || hasTurn(session) ||
        working.size) return false;
    switching = busy(() => changeMode(session, mode));
    return switching.finally(() => void (switching = undefined));
  }

  async function startResearch(
    messageKey: string, outline: ResearchOutline["sub_topics"],
  ): Promise<boolean> {
    const session = here();
    const research = messages.get().find((message) => message.key === messageKey)?.parts
      .find((part) => part.kind === "research");
    const confirmed_outline = outline.flatMap(({ title, overview }) =>
      title.trim() ? [{ title: title.trim(), overview }] : []);
    if (!session || research?.kind !== "research" ||
        !["editing", "failed"].includes(research.state) || !confirmed_outline.length) return false;
    const { topic } = research;
    const config = { ...research.config, confirmed_outline };
    const asked = rowOf(messageKey.replace(/^answer:/, ""))?.requestSnapshot;
    return sendNow(null, () => flow.send(topic, undefined, config, undefined, {
      displayUserMessage: false, persistUserMessage: false, capability: RESEARCH,
      ...(asked ? { requestSnapshotOverride: {
        ...asked, content: topic, capability: RESEARCH, config,
      } } : {}),
    }));
  }

  function tookReturned(): void {
    if (!here()) return;
    const edit = flow.state.get().returned[stateKey]?.edit;
    // The composer has words for something else too.
    rewording = rewording && rewording.messageId !== edit?.messageId ? undefined : edit;
    flow.acceptReturned();
  }

  const openComposer = () => options.openComposer({
    status, isCurrent, subscribe: flow.state.subscribe, say: askNow,
    isWaiting: (id) => find()?.queuedMessages.some((queued) => queued.id === id) ?? null,
    tookReturned() {
      const edit = flow.state.get().returned[stateKey]?.edit;
      flow.acceptReturned();
      return edit;
    },
    question(messageKey) {
      const { id, failedSubmission, content, attachments = [], parentMessageId = null } =
        rowOf(messageKey) ?? {};
      if (!id || id < 0 || failedSubmission || content === undefined) return null;
      return { edit: { messageId: id, parentMessageId }, text: content, files: attachments };
    },
    find(edit) {
      const session = find();
      const row = session?.messages.find((item) => isEditOf(edit, item));
      return {
        key: questionKey(row ?? { id: edit.messageId }),
        is: !session ? "notLoaded" : !row ? "missing"
          : messagesInView(session).includes(row) ? "inView" : "elsewhere",
      };
    },
    outcome() {
      const session = find();
      if (session?.sessionId) return { id: session.sessionId };
      return session && !hasTurn(session) && !working.size ? "lost" : null;
    },
  }, options.id);
  let composer: OpenedComposer;

  const conversation: Conversation = {
    key, messages, status, settings,
    get composer() {
      return composer.use();
    },
    ask,
    stop,
    async answerAgain() {
      if (!here()) return;
      const again = () => flow.answerAgain().then(() => false);
      await busy(() => onScreen(again(), () => false));
    },
    takeBack(id) {
      const queued = here() && flow.withdraw(id);
      if (queued) composer.putBack({ text: queued.content, files: queued.send[1] ?? [] });
    },
    async editQuestion(messageKey, text) {
      const id = rowOf(messageKey)?.id;
      const words = text.trim();
      return id !== undefined && sendNow(words, () => flow.edit(id, words));
    },
    forgetEdit() {
      if (!here()) return;
      rewording = undefined;
      flow.forgetEdit();
      look();
    },
    showVersion(id) {
      const row = here()?.messages.find((message) => message.id === id);
      if (row) flow.showVersion(row.parentMessageId ?? null, id);
    },
    async deleteQuestion(messageKey) {
      const id = working.size ? undefined : rowOf(messageKey)?.id;
      return id !== undefined && (await flow.deleteQuestion(id)).deletedMessageIds.length > 0;
    },
    async sendUnsent(messageKey) {
      const { id, content = "" } = rowOf(messageKey) ?? {};
      return id !== undefined && sendNow(content, () => flow.retryUnsent(id));
    },
    discardUnsent(messageKey) {
      const id = rowOf(messageKey)?.id;
      return id !== undefined && flow.discardUnsent(id);
    },
    replyToTutor: async ({ turnId }, answers) => here() ? reply({ answers, turnId }) : "gone",
    answerPractice,
    skipPractice: (questionId, words) => sendNow(words, () => flow.send(
      words, undefined, undefined, undefined, { masterySkip: { question_id: questionId } },
    )),
    switchLearningMode,
    startResearch,
    async showSteps(messageKey) {
      const id = idOf(messageKey);
      if (id) await flow.steps.show(stateKey, id);
    },
    hideSteps(messageKey) {
      const id = idOf(messageKey);
      if (id) flow.steps.hide(stateKey, id);
    },
    change({ books, persona, model, webSearch }) {
      if (!here()) return;
      flow.change({
        ...(books !== undefined ? { knowledgeBases: books } : {}),
        ...(persona !== undefined ? { personaSelection: persona } : {}),
        ...(model !== undefined ? { llmSelection: model } : {}),
        ...(webSearch !== undefined ? { webSearch } : {}),
      });
    },
    async rename(title) {
      if (here()) await flow.rename(title);
    },
    tookReturned,
  };

  return {
    conversation,
    look,
    setLoad(now) {
      load = now;
      look();
    },
    stateKey: () => find()?.key ?? stateKey,
    noteTurnOver: () => void (endedTurns += 1),
    enter: () => void (composer = openComposer()),
    reading: () => composer.reading(),
    leave: () => composer.leave(),
  };
}
