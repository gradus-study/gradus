// MIT-licensed project file (not derived from DeepTutor sources).
/** A conversation as an interface draws it: the messages of the version on screen, each with its
 *  state, and the answers of the tutor in the order they were written. */
import { hasVisibleMarkdownContent } from "../answer/markdown-display";
import { presentationMode, type PresentationMode } from "../answer/presentation/types";
import type { AskUserAnswer, AskUserCardData, AskUserQuestion } from "./ask-user-card";
import type { MessageAttachment } from "./attachments";
import type { DraftNotice, MessageItem, SessionEntry } from "./conversation-state";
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
import type { StreamEvent } from "./protocol";
import { presentedPagesLeft, type PresentedPage } from "./source-pages";
import { hasSettledFinalRound } from "./trace-steps";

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
  /** Nothing more is added to the parts with `isWork`, so they can be folded away. */
  isWorkOver: boolean;
  notice?: DraftNotice;
}

/** A key is unique within its message. That of `steps` belongs to its tool calls, so it stays when
 *  all of the work is read in place of its short form. The others count those of their kind, and
 *  stay when the answer is saved and read again; only for text can one then begin elsewhere, when
 *  thoughts that the short form leaves out stand between two pieces.
 *
 *  `isWork` is what led to the answer, and not the answer: text that a step came after, the steps,
 *  and questions already answered. Text is the answer until a step follows it. */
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

type Session = Pick<SessionEntry, "messages" | "selectedBranches" | "isStreaming" | "activeTurnId">;

const PART_KINDS = {
  text: "text", ask_user: "question", mastery_question: "practice", trace: "steps",
  source_view: "pages", user_input: "added",
} as const satisfies Record<MessageSegment["kind"], Part["kind"]>;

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
  const error = events.findLast(({ type, metadata }) =>
    type === "error" && Boolean(metadata?.turn_terminal)) ??
    (hasText ? undefined : events.findLast(({ type }) => type === "error"));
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

/** The calls and rounds that some steps are of. */
const stepIds = (events: StreamEvent[]) => [...new Set(events.flatMap(({ metadata }) =>
  metadata?.call_id ? [String(metadata.call_id)] : []))];

/** Gives the segments their keys. `before` are the pieces of the same answer as last read, whose
 *  steps can have been read in another form. */
function piecesOf(item: MessageItem, isWriting: boolean, before: readonly Part[]): Piece[] {
  const segments = extractMessageSegments(item.events, item.content, { streaming: isWriting });
  const work = new Set(buildMessageBlocks(
    segments, isMasteryCapability(item.capability) && !item.answeredBy,
  ).flatMap((block) => block.kind === "process" ? block.segments : []));
  // A round has several keys when text stands between its runs of steps.
  const stepKeys = new Map<string, string[]>();
  for (const part of before) {
    if (part.kind !== "steps") continue;
    for (const id of stepIds(part.events)) stepKeys.set(id, [...(stepKeys.get(id) ?? []), part.key]);
  }
  const used = new Set<string>();
  const keyOf = (segment: MessageSegment) => {
    const kind = PART_KINDS[segment.kind];
    const isFree = (key: string) => !used.has(key);
    if (segment.kind === "trace") {
      const ids = stepIds(segment.events);
      // A round can go on below its text, so two runs of steps can name the same one.
      const key = ids.flatMap((id) => stepKeys.get(id) ?? []).find(isFree) ??
        ids.map((id) => `${kind}-${id}`).find(isFree);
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

interface Reading {
  isWriting: boolean;
  pieces: Piece[];
  /** Pages that no segment shows. */
  pages: PresentedPage[];
  files: MessageAttachment[];
  end: End;
  isWorkOver: boolean;
}

function readAnswer(item: MessageItem, isWriting: boolean, before: readonly Part[]): Reading {
  const { attachments = [], events = [] } = item;
  const pieces = piecesOf(item, isWriting, before);
  const placed = new Set(pieces.flatMap(({ segment }) => segment.kind === "source_view"
    ? segment.pages.map(({ preview_url }) => preview_url) : []));
  return {
    isWriting, pieces, pages: presentedPagesLeft(events, placed),
    files: mergeGeneratedFiles(attachments, events),
    end: isWriting ? { state: "writing", canRetry: false } : endOf(item),
    isWorkOver: !isWriting || hasSettledFinalRound(events),
  };
}

/** Makes the messages of a conversation, and again after each change. What has not changed since the
 *  last time is the same object, so an interface can tell by that what to draw anew. */
export function createMessageList(): (session: Session) => readonly Message[] {
  let drawn: readonly Message[] = [];
  const known = new WeakMap<MessageItem, Reading>();

  /** An answer that is over does not change, and this reads all of its events. */
  function read(item: MessageItem, isWriting: boolean, before: readonly Part[] = []): Reading {
    let reading = known.get(item);
    if (reading?.isWriting !== isWriting) {
      reading = readAnswer(item, isWriting, before);
      known.set(item, reading);
    }
    return reading;
  }

  return ({ messages, selectedBranches, isStreaming, activeTurnId }) => {
    const { messages: path, siblingsByMessageId } = buildVisiblePath(messages, selectedBranches);
    const last = messages.at(-1);
    const grades = collectMasteryGrades(path);
    const skips = collectMasterySkips(path);
    const refusals = collectMasteryAnswerRejections(path);

    function cardOf(card: AskUserCardData, key: string, isLast: boolean): TutorQuestion {
      const { payload, answers, resolved, streaming, turnId } = card;
      const waits = isLast && activeTurnId !== null && (!turnId || turnId === activeTurnId);
      return {
        key, ...(turnId ? { turnId } : {}), intro: payload.intro ?? "",
        questions: payload.questions, answers: answers ?? [],
        state: resolved ? "answered" : streaming ? "writing" : waits ? "open" : "over",
      };
    }

    function partsOf(item: MessageItem, messageKey: string, { pieces, pages }: Reading): Part[] {
      const mode = presentationMode(item.capability, item.answeredBy);
      const format = mode ? { format: mode } : {};
      const isTextOnly = pieces.every(({ segment }) => segment.kind === "text");
      // Text alone is taken as the message has it, which is where it has been put right.
      const parts = isTextOnly ? (item.content ? [{
        key: "text:0", isWork: false, kind: "text" as const, text: item.content, ...format,
      }] : []) : pieces.map(({ key, isWork, segment }): Part => {
        const base = { key, isWork };
        switch (segment.kind) {
          case "text": return { ...base, kind: "text", text: segment.text, ...format };
          case "trace": return { ...base, kind: "steps", events: segment.events };
          case "source_view": return { ...base, kind: "pages", pages: segment.pages };
          case "user_input": return { ...base, kind: "added", texts: segment.messages };
          case "ask_user": return {
            ...base, kind: "question",
            card: cardOf(segment.data, `${messageKey}:${key}`, item === last),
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
      });
      return pages.length
        ? [...parts, { key: "pages:left", isWork: false, kind: "pages", pages }] : parts;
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
    let questionKey = "";
    const next = path.flatMap((item, index): Message[] => {
      const isQuestion = item.role === "user";
      let key = isQuestion ? `question:${item.failedSubmissionId ?? item.id}`
        : item.role === "assistant" && questionKey ? `answer:${questionKey}`
          : `${item.role}:${item.id}`;
      if (used.has(key)) key = `${key}:${item.id}`;
      used.add(key);
      if (isQuestion) questionKey = key;
      if (isSyntheticUserMessage(item) || (item.role === "system" && !item.draftNotice)) return [];
      const base = {
        key, id: item.id !== undefined && item.id > 0 ? item.id : null, text: item.content,
        files: item.attachments ?? [], versions: null, parts: [], isWorkOver: true, canRetry: false,
      };
      let message: Message;
      if (isQuestion) {
        const siblings = item.id === undefined ? undefined : siblingsByMessageId.get(item.id);
        message = {
          ...base, from: "student", ...questionState(item, path[index + 1]),
          versions: versionsOf(siblings),
        };
      } else if (item.role === "assistant") {
        const reading = read(item, isStreaming && item === last, before.get(key)?.parts);
        const { end, files, isWorkOver } = reading;
        message = {
          ...base, from: "tutor", ...end, files, isWorkOver, parts: partsOf(item, key, reading),
        };
      } else {
        message = { ...base, from: "notice", state: "done", notice: item.draftNotice };
      }
      return [keepSame(before.get(key), message)];
    });
    drawn = keepSame(drawn, next);
    return drawn;
  };
}
