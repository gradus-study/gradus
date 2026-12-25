// MIT-licensed project file (not derived from DeepTutor sources).
/** A conversation as an interface draws it: the messages of the version on screen, each with its
 *  state, and the answers of the tutor in the order they were written. */
import { hasVisibleMarkdownContent } from "../answer/markdown-display";
import { presentationMode, type PresentationMode } from "../answer/presentation/types";
import { sourcesOf, type Source } from "../answer/sources";
import { answererOf, type Answerer } from "./answerer";
import type { AskUserAnswer, AskUserCardData, AskUserQuestion } from "./ask-user-card";
import type { MessageAttachment } from "./attachments";
import type { DraftNotice, MessageItem, SessionEntry } from "./conversation-state";
import { openProposals, type CourseProposal } from "./course-proposals";
import { extractCreationDraft, type CreationDraft } from "./creation-draft";
import { consultationsOf, type Consultation } from "./consultations";
import { mergeGeneratedFiles } from "./generated-files";
import { keepSame } from "./keep-same";
import { isMasteryCapability } from "./mastery-capability";
import {
  collectMasteryAnswerRejections,
  collectMasteryGrades,
  collectMasterySkips,
  type MasteryGradeResult,
  type MasteryQuestion,
} from "./mastery-question";
import { buildMessageBlocks } from "./message-blocks";
import { buildVisiblePath, type SiblingInfo } from "./message-branches";
import { isSyntheticUserMessage } from "./message-content";
import { extractMessageSegments, type MessageSegment } from "./message-segments";
import { extractSetupCredential, type NeededCredential } from "./needed-credential";
import type { StreamEvent } from "./protocol";
import { quizOf, type QuizQuestion } from "./quiz-questions";
import {
  authoritativeResearchReport, researchOutlineOf, researchReports, researchFollowupStatus,
  type ResearchOutline,
} from "./research";
import { visualOf, type SavedVisual } from "./saved-visual";
import { presentedPagesLeft, type PresentedPage } from "./source-pages";
import { studyLinksOf, type StudyLink } from "./study-links";
import { hasSettledFinalRound } from "./trace-steps";
import { combineUsage, messageUsage, type UsageSummary } from "./usage-summary";

export interface Message {
  /** The same from the moment it is sent, also once it is saved and when it is read again. Only
   *  the answer to a practice question gets another one when it is saved. */
  key: string;
  /** Null until the server has saved it. */
  id: number | null;
  /** A notice is a line about the course plan that nobody said. */
  from: "student" | "tutor" | "notice";
  /** A question has failed when it was saved and its turn ended before there was any answer. */
  state: "sending" | "unsent" | "sent" | "writing" | "done" | "stopped" | "failed";
  /** Why it failed, in the server's words. Absent when it gave no reason. */
  problem?: string;
  /** It is unsent or has failed, and may be tried again. Only the last one can be. */
  canRetry: boolean;
  /** Only when unsent. `review`: its files or settings were lost, so it has to be looked at before
   *  it is sent. `notSaved`: the browser could not store it, and it is gone with the page. */
  caution?: "review" | "notSaved";
  /** The wordings of a question; null when there is only one. */
  versions: { index: number; total: number; previous: number | null; next: number | null } | null;
  text: string;
  /** Of the student, what was sent along; of the tutor, what the answer has made. */
  files: MessageAttachment[];
  /** The tutor's answer in the order it was written; empty for the others. */
  parts: Part[];
  /** What the marks in the text refer to, by the mark as it is written: `1` or `rag-1`. One that
   *  cannot be opened is missing. The marks are the model's words, so look only for own keys. */
  sources: Readonly<Record<string, Source>>;
  /** Nothing more is added to the parts with `isWork`, so they can be folded away. */
  isWorkOver: boolean;
  notice?: DraftNotice;
  /** The outside agent that answered in place of the tutor. */
  answeredBy?: Answerer;
  /** What this answer has used, and the conversation up to and with it. */
  usage?: { answer: UsageSummary; soFar: UsageSummary };
}

/** The text and what belongs to a place in it come in the order they were written, and the cards
 *  below them. An interface can leave out a kind that it does not know.
 *
 *  A key is unique within its message. That of `steps` belongs to its tool calls, so it stays when
 *  all of the work is read in place of its short form. The others count those of their kind, and
 *  stay when the answer is saved and read again; only for text can one then begin elsewhere, when
 *  thoughts that the short form leaves out stand between two pieces.
 *
 *  `isWork` is what led to the answer, and not the answer: text that a step came after, the steps,
 *  questions already answered and what an outside agent was asked. Text is the answer until a step follows it. */
export type Part = { key: string; isWork: boolean } & (
  /** With a `format` it is written in the markup of teaching; otherwise it is Markdown. */
  | { kind: "text"; text: string; format?: PresentationMode }
  | { kind: "question"; card: TutorQuestion }
  /** The server refused an answer, and the question is open again. `refusal` only tells one such
   *  refusal from the next; it is an identifier and not for the student to read. */
  | { kind: "practice"; question: MasteryQuestion; grade: MasteryGradeResult | null;
      skipped: boolean; refusal: string | null }
  | { kind: "steps"; events: StreamEvent[] }
  | { kind: "pages"; pages: PresentedPage[] }
  /** What the student said while the answer was being written, where the tutor read it. */
  | { kind: "added"; texts: string[] }
  /** Stands below the steps with its call, which hold what the agent did meanwhile. */
  | ({ kind: "consultation" } & Consultation)
  /** What a research will look into. Its report follows it in the same message. While it is
   *  `editing` it waits to be confirmed, and `config` goes back with it as it is. */
  | { kind: "research"; topic: string; outline: ResearchOutline["sub_topics"];
      state: "editing" | "researching" | "done" | "failed"; config: ResearchOutline["research_config"] }
  /** Only in old conversations. The text is there as well. */
  | { kind: "quiz"; turnId: string | null; questions: QuizQuestion[] }
  | { kind: "visual"; visual: SavedVisual }
  | { kind: "credential"; credential: NeededCredential }
  | { kind: "creationDraft"; draft: CreationDraft }
  /** A place to go on studying. */
  | { kind: "studyLink"; link: StudyLink }
  /** Still to be decided. */
  | { kind: "courseProposal"; proposal: CourseProposal }
);

/** A question the tutor stopped to ask. */
export interface TutorQuestion {
  key: string;
  turnId?: string;
  intro: string;
  questions: AskUserQuestion[];
  /** `over`: it was not answered, and its turn does not wait any more. */
  state: "writing" | "open" | "answered" | "over";
  answers: AskUserAnswer[];
}

type Session = Pick<SessionEntry,
  "messages" | "selectedBranches" | "isStreaming" | "activeTurnId" | "courseProposalUpdates">;
/** The course proposals of the conversation as the server has them now, by their id. */
export type LiveProposals = Readonly<Record<string, Partial<CourseProposal>>>;

const PART_KINDS = {
  text: "text", ask_user: "question", mastery_question: "practice", trace: "steps",
  source_view: "pages", user_input: "added",
} as const satisfies Record<MessageSegment["kind"], Part["kind"]>;

/** The key of a question. In the rare case that two on screen have the same, the later one has its
 *  id behind it. */
export const questionKey = (
  { id, failedSubmissionId }: Pick<MessageItem, "id" | "failedSubmissionId">,
) => `question:${failedSubmissionId ?? id}`;

function versionsOf(siblings: SiblingInfo | undefined): Message["versions"] {
  if (!siblings) return null;
  const { index, total, siblingIds } = siblings;
  return {
    index, total, previous: siblingIds[index - 2] ?? null, next: siblingIds[index] ?? null,
  };
}

type End = Pick<Message, "state" | "problem" | "canRetry">;

/** How an answer that is not being written any more has ended. */
function endOf({ content, attachments, events = [] }: MessageItem): End {
  const hasText = hasVisibleMarkdownContent(content);
  // The page can lose touch with a turn and say so, and still get the rest of the answer later.
  const wentOn = events.findLastIndex(({ type }) => type === "result");
  const errors = events.filter(({ type, metadata }, index) =>
    type === "error" && !(metadata?.problem && index < wentOn));
  const error = errors.findLast(({ metadata }) => Boolean(metadata?.turn_terminal)) ??
    (hasText ? undefined : errors.at(-1));
  if (error?.metadata?.status === "cancelled" || events.some(({ type, metadata }) =>
    type === "done" && metadata?.status === "cancelled")) return { state: "stopped", canRetry: false };
  if (error) {
    return {
      state: "failed", canRetry: true,
      ...(error.content ? { problem: error.content } : {}),
    };
  }
  const isEmpty = !hasText && !attachments?.length && !events.some(({ type }) =>
    ["result", "tool_call", "tool_result", "wait_for_input"].includes(type));
  return { state: isEmpty ? "failed" : "done", canRetry: false };
}

interface Piece { key: string; isWork: boolean; segment: MessageSegment }

/** The calls and rounds that some events are of. */
const stepIds = (events: StreamEvent[]) => [...new Set(events.flatMap(({ metadata }) =>
  metadata?.call_id ? [String(metadata.call_id)] : []))];

/** Gives the segments their keys. `before` are the pieces of the same answer as last read, whose
 *  steps can have been read in another form. */
function piecesOf(
  segments: MessageSegment[], item: MessageItem, before: readonly Part[],
): Piece[] {
  const work = new Set(buildMessageBlocks(
    segments, isMasteryCapability(item.capability) && !item.answeredBy,
  ).flatMap((block) => block.kind === "process" ? block.segments : []));
  const callsOf = (events: StreamEvent[]) =>
    stepIds(events.filter(({ type }) => type === "tool_call"));
  // The keys that the steps of each id had, in their order: a round has several when text stands
  // between its runs of steps.
  const keysBy = (idsOf: (events: StreamEvent[]) => string[]) => {
    const keys = new Map<string, string[]>();
    for (const part of before) {
      if (part.kind !== "steps") continue;
      for (const id of idsOf(part.events)) keys.set(id, [...(keys.get(id) ?? []), part.key]);
    }
    return keys;
  };
  const used = new Set<string>();
  const known = (ids: string[], keys: Map<string, string[]>) =>
    ids.flatMap((id) => keys.get(id) ?? []).find((key) => !used.has(key));
  // Steps with a call are there however the work is read, and those with only thoughts are not. So
  // the first choose their keys first, also when the others stand above them.
  const ofCalls = keysBy(callsOf);
  const callKeys = new Map<MessageSegment, string>();
  for (const segment of segments) {
    if (segment.kind !== "trace") continue;
    const key = known(callsOf(segment.events), ofCalls);
    if (key === undefined) continue;
    callKeys.set(segment, key);
    used.add(key);
  }
  const ofAll = keysBy(stepIds);
  const keyOf = (segment: MessageSegment) => {
    const kind = PART_KINDS[segment.kind];
    if (segment.kind === "trace") {
      const ids = stepIds(segment.events);
      // A round can go on below its text, so two runs of steps can name the same one.
      const key = callKeys.get(segment) ?? known(ids, ofAll) ??
        ids.map((id) => `${kind}-${id}`).find((name) => !used.has(name));
      if (key !== undefined) return key;
    }
    let count = 0;
    while (used.has(`${kind}:${count}`)) count += 1;
    return `${kind}:${count}`;
  };
  const pieces: Piece[] = [];
  for (const segment of segments) {
    const isWork = work.has(segment);
    const last = pieces.at(-1);
    // Between two texts there was only the end of a round. Together they are what is read when the
    // answer has been saved, and what a step after them leaves as it is.
    if (last?.segment.kind === "text" && segment.kind === "text") {
      last.segment = { ...last.segment, text: last.segment.text + segment.text };
      continue;
    }
    const key = keyOf(segment);
    used.add(key);
    pieces.push({ key, isWork, segment });
  }
  return pieces;
}

/** What an answer holds besides its text and its steps, which it has as a whole. */
function cardsOf(item: MessageItem, pages: PresentedPage[]): Part[] {
  const base = { isWork: false } as const;
  const cards: Part[] = [];
  const quiz = quizOf(item);
  const visual = visualOf(item);
  const credential = extractSetupCredential(item.events);
  const draft = extractCreationDraft(item.events);
  if (quiz) cards.push({ ...base, key: "quiz", kind: "quiz", ...quiz });
  if (visual) cards.push({ ...base, key: "visual", kind: "visual", visual });
  if (pages.length) cards.push({ ...base, key: "pages:left", kind: "pages", pages });
  if (credential) cards.push({ ...base, key: "credential", kind: "credential", credential });
  if (draft) cards.push({ ...base, key: "creationDraft", kind: "creationDraft", draft });
  studyLinksOf(item.events).forEach((link, index) =>
    cards.push({ ...base, key: `studyLink:${index}`, kind: "studyLink", link }));
  return cards;
}

interface Reading {
  isWriting: boolean;
  isReport: boolean;
  pieces: Piece[];
  /** The text, when it does not stand between the pieces but below them. */
  text: string | null;
  consultations: Map<string, Consultation>;
  cards: Part[];
  outline: ResearchOutline | null;
  files: MessageAttachment[];
  end: End;
  isWorkOver: boolean;
  sources: Record<string, Source>;
  answeredBy: Answerer | undefined;
  usage: UsageSummary | null;
}

/** `isReport`: it is the second of the two turns of a research. */
function readAnswer(
  item: MessageItem, isWriting: boolean, isReport: boolean, before: readonly Part[],
): Reading {
  const { attachments = [], events = [], content } = item;
  const outline = researchOutlineOf(item);
  const all = extractMessageSegments(events, content, { streaming: isWriting });
  const others = all.filter(({ kind }) => kind !== "text");
  const placed = new Set(all.flatMap((segment) => segment.kind === "source_view"
    ? segment.pages.map(({ preview_url }) => preview_url) : []));
  const cards = cardsOf(item, presentedPagesLeft(events, placed));
  // Text alone is taken as the message has it, which is where it has been put right. So is that of
  // the kinds whose events hold more than what they say to the student.
  const isWhole = !others.length || isReport || outline !== null ||
    cards.some(({ kind }) => kind === "quiz" || kind === "visual");
  // An outline says all of its text itself.
  const text = outline?.sub_topics.length ? ""
    : isReport ? authoritativeResearchReport(events, content) : content;
  return {
    isWriting, isReport, cards, outline, text: isWhole ? text : null,
    pieces: piecesOf(isWhole ? others : all, item, before),
    consultations: consultationsOf(events, isWriting),
    files: mergeGeneratedFiles(attachments, events),
    end: isWriting ? { state: "writing", canRetry: false } : endOf(item),
    isWorkOver: !isWriting || hasSettledFinalRound(events),
    // The format of teaching only knows the numbers that the server gave.
    sources: sourcesOf(events, {
      explicitNumbersOnly: presentationMode(item.capability, item.answeredBy) !== undefined,
    }),
    answeredBy: answererOf(events), usage: messageUsage(events),
  };
}

/** Stands before the keys of the parts of a report: the outline above it can have the same ones. */
const REPORT = "report/";

/** Makes the messages of a conversation, and again after each change. What has not changed since the
 *  last time is the same object, so an interface can tell by that what to draw anew. Course
 *  proposals are left out until it is known how they stand: a saved answer always has them open. */
export function createMessageList():
  (session: Session, liveProposals?: LiveProposals | null) => readonly Message[] {
  let drawn: readonly Message[] = [];
  const known = new WeakMap<MessageItem, Reading>();

  /** An answer that is over does not change, and this reads all of its events. */
  function read(
    item: MessageItem, isWriting: boolean, isReport = false, before: readonly Part[] = [],
  ): Reading {
    let reading = known.get(item);
    if (reading?.isWriting !== isWriting || reading.isReport !== isReport) {
      reading = readAnswer(item, isWriting, isReport, before);
      known.set(item, reading);
    }
    return reading;
  }

  return ({
    messages, selectedBranches, isStreaming, activeTurnId, courseProposalUpdates,
  }, liveProposals) => {
    const { messages: path, siblingsByMessageId } = buildVisiblePath(messages, selectedBranches);
    const last = messages.at(-1);
    const grades = collectMasteryGrades(path);
    const skips = collectMasterySkips(path);
    const refusals = collectMasteryAnswerRejections(path);
    const reports = researchReports(path);
    const outlines = new Map([...reports].flatMap(([outline, places]) =>
      places.map((place) => [place, outline] as const)));
    const proposals = new Map<number, Part[]>();
    for (const { proposal, messageIndex } of
      openProposals(path, liveProposals, courseProposalUpdates)) {
      const index = outlines.get(messageIndex) ?? messageIndex;
      proposals.set(index, [...(proposals.get(index) ?? []), {
        key: `courseProposal:${proposal.proposal_id}`, isWork: false, kind: "courseProposal", proposal,
      }]);
    }

    function cardOf(card: AskUserCardData, key: string, isLast: boolean): TutorQuestion {
      const { payload, answers, resolved, streaming, turnId } = card;
      const waits = isLast && activeTurnId !== null && (!turnId || turnId === activeTurnId);
      return {
        key, ...(turnId ? { turnId } : {}), intro: payload.intro ?? "",
        questions: payload.questions, answers: answers ?? [],
        state: resolved ? "answered" : streaming ? "writing" : waits ? "open" : "over",
      };
    }

    function partsOf(item: MessageItem, messageKey: string, reading: Reading, prefix = ""): Part[] {
      const { pieces, text, consultations, cards } = reading;
      const mode = presentationMode(item.capability, item.answeredBy);
      const format = mode ? { format: mode } : {};
      const parts = pieces.flatMap((piece): Part[] => {
        const { segment, isWork } = piece;
        const key = `${prefix}${piece.key}`;
        const part = partOf(segment, { key, isWork });
        if (part.kind !== "steps") return [part];
        return [part, ...part.events.flatMap(({ type, metadata }): Part[] => {
          const id = String(metadata?.call_id ?? "");
          const consultation = type === "tool_call" ? consultations.get(id) : undefined;
          return consultation ? [{
            key: `${prefix}consultation:${id}`, isWork: true, kind: "consultation", ...consultation,
          }] : [];
        })];
      });
      if (text) parts.push({ key: `${prefix}text:0`, isWork: false, kind: "text", text, ...format });
      return [...parts, ...(prefix
        ? cards.map((card) => ({ ...card, key: `${prefix}${card.key}` })) : cards)];

      function partOf(segment: MessageSegment, base: Pick<Part, "key" | "isWork">): Part {
        switch (segment.kind) {
          case "text": return { ...base, kind: "text", text: segment.text, ...format };
          case "trace": return { ...base, kind: "steps", events: segment.events };
          case "source_view": return { ...base, kind: "pages", pages: segment.pages };
          case "user_input": return { ...base, kind: "added", texts: segment.messages };
          case "ask_user": return {
            ...base, kind: "question",
            card: cardOf(segment.data, `${messageKey}:${base.key}`, item === last),
          };
          case "mastery_question": {
            const { question } = segment;
            const { questionId } = question;
            return {
              ...base, kind: "practice", question, grade: grades.get(questionId) ?? null,
              skipped: skips.has(questionId), refusal: refusals.get(questionId)?.retryKey ?? null,
            };
          }
        }
      }
    }

    /** An answer with its cards. An outline and its report make one, which ends as the report does. */
    function answerOf(item: MessageItem, index: number, key: string) {
      const isWriting = (answer: MessageItem) => isStreaming && answer === last;
      const drawnParts = before.get(key)?.parts ?? [];
      const reading = read(item, isWriting(item), false,
        drawnParts.filter((part) => !part.key.startsWith(REPORT)));
      const parts = partsOf(item, key, reading);
      const { outline } = reading;
      const report = path[reports.get(index)?.at(-1) ?? -1];
      let ending = reading;
      if (report) {
        ending = read(report, isWriting(report), true, drawnParts.flatMap((part) =>
          part.key.startsWith(REPORT) ? [{ ...part, key: part.key.slice(REPORT.length) }] : []));
      }
      if (outline) {
        const { topic, sub_topics, research_config } = outline;
        const status = report ? researchFollowupStatus(report.events) : "editing";
        parts.push({
          key: "research", isWork: false, kind: "research", topic, outline: sub_topics,
          // Without an end of its turn a report that nobody writes any more has failed.
          state: status === "researching" && !ending.isWriting ? "failed" : status,
          config: research_config,
        });
      }
      if (report) parts.push(...partsOf(report, key, ending, REPORT));
      const usage = report && reading.usage && ending.usage
        ? combineUsage([reading.usage, ending.usage]) : ending.usage ?? reading.usage;
      if (usage) soFar = { ...combineUsage([soFar, usage]), call_details: [] };
      const { answeredBy } = reading;
      return {
        ...ending.end, isWorkOver: ending.isWorkOver, sources: ending.sources,
        ...(report ? { text: ending.text ?? "" } : {}),
        files: report ? [...reading.files, ...ending.files] : reading.files,
        parts: [...parts, ...(proposals.get(index) ?? [])],
        ...(answeredBy ? { answeredBy } : {}),
        ...(usage ? { usage: { answer: usage, soFar } } : {}),
      };
    }

    function questionState(item: MessageItem, reply: MessageItem | undefined):
      End & Pick<Message, "caution"> {
      if (item.failedSubmission) {
        const caution = item.failedSubmissionNotSaved ? "notSaved"
          : item.failedSubmissionNeedsReview ? "review" : undefined;
        return { state: "unsent", canRetry: caution !== "review", ...(caution ? { caution } : {}) };
      }
      if (item.orphanedFailedTurn && reply?.role !== "assistant") {
        const { error, retryable } = item.orphanedFailedTurn;
        return { state: "failed", canRetry: retryable, ...(error ? { problem: error } : {}) };
      }
      const isOnItsWay = (item.id ?? 0) < 0 && isStreaming && activeTurnId === null &&
        (item === last || reply === last);
      return { state: isOnItsWay ? "sending" : "sent", canRetry: false };
    }

    const before = new Map(drawn.map((message) => [message.key, message]));
    const used = new Set<string>();
    let lastQuestion = "";
    let soFar: UsageSummary = {};
    const next = path.flatMap((item, index): Message[] => {
      const isQuestion = item.role === "user";
      let key = isQuestion ? questionKey(item)
        : item.role === "assistant" && lastQuestion ? `answer:${lastQuestion}`
          : `${item.role}:${item.id}`;
      if (used.has(key)) key = `${key}:${item.id}`;
      used.add(key);
      if (isQuestion) lastQuestion = key;
      if (outlines.has(index) || isSyntheticUserMessage(item) ||
        (item.role === "system" && !item.draftNotice)) return [];
      const base = {
        key, id: item.id !== undefined && item.id > 0 ? item.id : null, text: item.content,
        files: item.attachments ?? [], versions: null, parts: [], sources: {},
        isWorkOver: true, canRetry: false,
      };
      let message: Message;
      if (isQuestion) {
        const siblings = item.id === undefined ? undefined : siblingsByMessageId.get(item.id);
        message = {
          ...base, from: "student", ...questionState(item, path[index + 1]),
          versions: versionsOf(siblings),
        };
      } else if (item.role === "assistant") {
        message = { ...base, from: "tutor", ...answerOf(item, index, key) };
      } else {
        message = { ...base, from: "notice", state: "done", notice: item.draftNotice };
      }
      return [keepSame(before.get(key), message)];
    });
    drawn = keepSame(drawn, next);
    return drawn;
  };
}
