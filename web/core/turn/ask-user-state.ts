// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/lib/ask-user-state.ts.
import type { AskUserAnswer } from "./ask-user-card";
import type { StreamEvent } from "./protocol";
import {
  MASTERY_QUESTION_KIND,
  readPosedQuestion,
} from "./mastery-question";
import { toolResultPayload } from "./tool-event";

type MessageWithEvents = {
  events?: StreamEvent[];
};

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function eventBelongsToTurn(
  event: StreamEvent,
  turnId?: string | null,
): boolean {
  if (!turnId) return true;
  return !event.turn_id || event.turn_id === turnId;
}

function askUserPayloadFrom(
  event: StreamEvent,
): Record<string, unknown> | null {
  return asRecord(toolResultPayload(event.metadata, "ask_user"));
}

/**
 * A mastery card posed before mastery questions got their own event key: it
 * arrived on the `ask_user` channel with a `kind` marker.
 *
 * It must not count as a live pause. `mastery_quiz` ends its turn and the
 * answer opens the next one (see `MasteryStudy`'s `answerMasteryQuestion`),
 * so no `ask_user_resolved` ever arrives for it — and treating one as a pause
 * left every composer permanently convinced the learner owed a same-turn
 * reply, routing their next message (a question about the material included)
 * into a `submit_user_reply` for a turn that had already finished. The backend
 * refused it, and the learner got "this question is no longer active".
 *
 * Cards posed now cannot reach this code at all: they are not `ask_user`
 * payloads.
 */
function isLegacyMasteryCard(payload: Record<string, unknown>): boolean {
  return payload.kind === MASTERY_QUESTION_KIND;
}

function askUserToolCallId(event: StreamEvent): string {
  const meta = asRecord(event.metadata);
  return typeof meta?.tool_call_id === "string" ? meta.tool_call_id.trim() : "";
}

function pendingCards(
  events: StreamEvent[] | undefined,
  turnId: string | null | undefined,
  includeMastery: boolean,
): Set<string> {
  const pending = new Set<string>();
  let anonymousCount = 0;

  for (const event of events ?? []) {
    if (!eventBelongsToTurn(event, turnId)) continue;
    const meta = asRecord(event.metadata);

    if (event.type === "tool_result") {
      const posed = readPosedQuestion(event);
      if (posed) {
        // A posed question waits on the learner, but not on this turn.
        if (includeMastery) pending.add(`mastery:${posed.questionId}`);
        continue;
      }
      const payload = askUserPayloadFrom(event);
      if (payload && (includeMastery || !isLegacyMasteryCard(payload))) {
        const toolCallId = askUserToolCallId(event);
        pending.add(
          toolCallId ? `id:${toolCallId}` : `anon:${anonymousCount++}`,
        );
      }
      continue;
    }

    if (event.type === "progress" && meta?.ask_user_resolved === true) {
      const resolvedId =
        typeof meta.ask_user_tool_call_id === "string"
          ? meta.ask_user_tool_call_id.trim()
          : "";
      if (resolvedId) {
        pending.delete(`id:${resolvedId}`);
      } else {
        pending.clear();
      }
    }
  }

  return pending;
}

/**
 * Returns true when a stream contains an ask_user card that has not yet
 * emitted the matching ask_user_resolved progress event.
 *
 * This is the *pause* question: is the turn parked, waiting for a reply that
 * belongs to it? Mastery cards are excluded — see `isLegacyMasteryCard`.
 */
export function hasPendingAskUser(
  events: StreamEvent[] | undefined,
  turnId?: string | null,
): boolean {
  return pendingCards(events, turnId, false).size > 0;
}

export function hasPendingAskUserInMessages(
  messages: MessageWithEvents[],
  turnId?: string | null,
): boolean {
  return messages.some((message) => hasPendingAskUser(message.events, turnId));
}

/** Distinguish retries from a later question with the same answer (#1648). */
export function pendingAskUserKeyInMessages(
  messages: MessageWithEvents[],
  turnId?: string | null,
): string {
  return JSON.stringify(messages
    .map((message) => [...pendingCards(message.events, turnId, false)])
    .filter((keys) => keys.length > 0));
}

/** The last question that waits for the student among these events. */
export const pendingAskUserCard = (events: StreamEvent[] | undefined, turnId?: string | null) =>
  [...pendingCards(events, turnId, false)].at(-1);

/** The server repeats the answers, or this many characters of a text. */
const REPEATED = 200;
export const isRepeatedWhole = (text: string) => Array.from(text).length <= REPEATED;

/** Whether the answer that this question has is `said`, as far as the server repeats it. Undefined
 *  when none is among these messages. */
export function isAskUserAnswer(
  said: { text?: string; answers?: AskUserAnswer[] },
  messages: MessageWithEvents[], card: string, turnId?: string | null,
): boolean | undefined {
  const events = messages.flatMap((message) => message.events ?? []);
  const asked = events.filter(({ type }) => type === "tool_result");
  if (pendingCards(events, turnId, false).has(card) ||
      !pendingCards(asked, turnId, false).has(card)) return undefined;
  const { answers, reply_preview: preview } = events.findLast((event) => {
    const { type, metadata } = event;
    return type === "progress" && metadata?.ask_user_resolved === true &&
      eventBelongsToTurn(event, turnId) &&
      ["", card.slice("id:".length)].includes(String(metadata.ask_user_tool_call_id ?? "").trim());
  })?.metadata ?? {};
  const words = (all: unknown) => JSON.stringify(Array.isArray(all) && all.length
    ? all.map(({ questionId, text }) => [questionId, text]) : null);
  return words(answers) === words(said.answers) && (Boolean(said.answers?.length) ||
    Array.from(said.text ?? "").slice(0, REPEATED).join("") === preview);
}

/**
 * Returns true when *any* card is still waiting on the user — a paused
 * `ask_user` or a mastery question that ended its turn.
 *
 * For surfaces that only care that something on screen wants the user's
 * attention (keeping it scrolled into view), not for anything that decides
 * where their next message is sent.
 */
export function hasPendingUserCard(
  events: StreamEvent[] | undefined,
  turnId?: string | null,
): boolean {
  return pendingCards(events, turnId, true).size > 0;
}
