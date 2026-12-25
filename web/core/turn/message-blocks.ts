// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/features/chat/messages/ChatMessageList.tsx.
import type { MessageSegment } from "./message-segments";

/** Where the work stops and the answer starts: the text after the last thing that is not text. */
export function answerStartOf(segments: MessageSegment[]): number {
  return segments.findLastIndex(({ kind }) => kind !== "text") + 1;
}

/**
 * One row of the assistant message: a run of working-out, a card, or answer
 * prose. Cards and the answer stand on their own; a process run is what the
 * turn did before either of them and folds away once the turn has settled.
 */
export type MessageBlock =
  | { kind: "process"; key: string; segments: MessageSegment[] }
  | { kind: "card"; key: string; segment: MessageSegment }
  | { kind: "answer"; key: string; segment: MessageSegment };

/**
 * Split a message into its blocks.
 *
 * A mastery question ends its turn, so the prose introducing it is teaching,
 * not commentary awaiting a later answer. Keep learner-facing text since the
 * previous card outside the fold even when tool work separates its parts.
 * Reasoning and tool payloads are trace segments and still fold normally.
 * Answered clarifications belong to the same process as the
 * work before and after them; only pending cards stand outside the fold.
 */
export function buildMessageBlocks(
  segments: MessageSegment[],
  isMastery: boolean,
): MessageBlock[] {
  const answerStart = answerStartOf(segments);
  const teaching = new Set<number>();
  const preserveTeachingBefore = (index: number) => {
    let before = index - 1;
    while (before >= 0 && segments[before].kind === "trace") before -= 1;
    // Later tool work cannot demote an already-written lesson into working
    // notes in a Mastery turn. Ordinary chat preserves only the immediate
    // introduction to its question, keeping earlier exploration folded.
    while (before >= 0) {
      const preceding = segments[before];
      if (preceding.kind === "text") teaching.add(before);
      else if (!isMastery || preceding.kind !== "trace") break;
      before -= 1;
    }
  };
  segments.forEach((segment, index) => {
    if (segment.kind === "mastery_question") preserveTeachingBefore(index);
  });
  // Keep Mastery teaching/feedback visible before an assessment arrives and
  // when a turn ends with bookkeeping without posing an assessment at all.
  if (isMastery) preserveTeachingBefore(segments.length);
  const blocks: MessageBlock[] = [];
  let run: MessageSegment[] = [];
  const flush = () => {
    if (!run.length) return;
    blocks.push({ kind: "process", key: `p-${run[0].key}`, segments: run });
    run = [];
  };
  segments.slice(0, answerStart).forEach((segment, index) => {
    if (
      (segment.kind === "ask_user" && !segment.data.resolved) ||
      segment.kind === "mastery_question" ||
      // A presented lesson page is part of the lesson, not working-out.
      segment.kind === "source_view" ||
      // The learner's own words are conversation, not working-out to fold.
      segment.kind === "user_input"
    ) {
      flush();
      blocks.push({ kind: "card", key: segment.key, segment });
      return;
    }
    if (teaching.has(index)) {
      flush();
      blocks.push({ kind: "answer", key: segment.key, segment });
      return;
    }
    run.push(segment);
  });
  flush();
  segments.slice(answerStart).forEach((segment) => {
    blocks.push({ kind: "answer", key: segment.key, segment });
  });
  return blocks;
}
