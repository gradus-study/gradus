// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/lib/quiz-types.ts.
import { decodeEscapedUnicodeForDisplay } from "../answer/markdown-display";
import type { StreamEvent } from "./protocol";
import { normalizeQuizQuestionType, type NormalizedQuizQuestionType } from "./quiz-question-type";

export interface QuizQuestion {
  question_id: string;
  question: string;
  question_type: NormalizedQuizQuestionType;
  options?: Record<string, string>;
  correct_answer: string;
  explanation: string;
  difficulty?: string;
  concentration?: string;
  knowledge_context?: string;
}

/** Decode dense ``\\uXXXX`` runs on learner-facing quiz strings (#973 family). */
function decodeQuizText(value: string | undefined | null): string {
  return decodeEscapedUnicodeForDisplay(String(value ?? ""));
}

function decodeQuizOptions(
  options: Record<string, string> | undefined,
): Record<string, string> | undefined {
  if (!options || typeof options !== "object") return undefined;
  const out: Record<string, string> = {};
  for (const [key, value] of Object.entries(options)) {
    out[key] = decodeQuizText(value);
  }
  return out;
}

function buildQuizQuestionFromQa(qa: Record<string, unknown>): QuizQuestion {
  return {
    question_id: String(qa.question_id ?? ""),
    question: decodeQuizText(qa.question as string | undefined | null),
    question_type: normalizeQuizQuestionType(qa.question_type),
    options: decodeQuizOptions(qa.options as Record<string, string> | undefined),
    correct_answer: decodeQuizText(qa.correct_answer as string | undefined | null),
    explanation: decodeQuizText(qa.explanation as string | undefined | null),
    difficulty: qa.difficulty ? String(qa.difficulty) : undefined,
    concentration: qa.concentration ? String(qa.concentration) : undefined,
    knowledge_context:
      qa.metadata &&
      typeof qa.metadata === "object" &&
      "knowledge_context" in qa.metadata &&
      qa.metadata.knowledge_context
        ? decodeQuizText(String(qa.metadata.knowledge_context))
        : undefined,
  };
}

/**
 * Extract QuizQuestion[] from per-question ``content`` events emitted live
 * by the new ``QuestionPipeline`` while the quizzing phase is running.
 *
 * The backend tags each event with ``metadata.call_kind ===
 * "quiz_question_emitted"`` and the structured ``qa_pair`` payload. We
 * collect them, dedupe by ``question_id``, and order by
 * ``question_index`` so QuizViewer can render each question the moment
 * it lands — without waiting for the final ``result`` event.
 *
 * Returns ``null`` until at least one valid quiz event has arrived, so
 * the caller can fall back to the legacy ``extractQuizQuestions`` shape
 * for older (mimic) result envelopes.
 */
export function extractStreamingQuizQuestions(
  events: Array<{
    type?: string;
    metadata?: Record<string, unknown> | undefined;
  }>,
): QuizQuestion[] | null {
  if (!Array.isArray(events) || events.length === 0) return null;
  const byId = new Map<string, { idx: number; qa: QuizQuestion }>();
  for (const event of events) {
    if (event.type !== "content") continue;
    const meta = (event.metadata ?? {}) as Record<string, unknown>;
    if (meta.call_kind !== "quiz_question_emitted") continue;
    const qa = meta.qa_pair as Record<string, unknown> | undefined;
    if (!qa || typeof qa !== "object" || !qa.question) continue;
    const idx = Number(meta.question_index);
    const question = buildQuizQuestionFromQa(qa);
    const key = question.question_id || String(idx);
    byId.set(key, {
      idx: Number.isFinite(idx) ? idx : byId.size,
      qa: question,
    });
  }
  if (byId.size === 0) return null;
  return Array.from(byId.values())
    .sort((a, b) => a.idx - b.idx)
    .map((entry) => entry.qa);
}

/**
 * Resolve the turn identity of a quiz message from its event stream.
 *
 * Quiz answer state is scoped per turn: the notebook unique key is
 * ``(session_id, turn_id, question_id)`` and positional question ids
 * (``q_1``..``q_N``) repeat across quizzes in one session. During
 * generation the final ``result`` event hasn't landed yet, so the turn id
 * must come from the streamed events themselves — every unified-WS event
 * carries ``turn_id``. The ``result`` event stays authoritative when
 * present so the settled/persisted path is unchanged (issues #487 / #677).
 *
 * Returns ``null`` only for legacy persisted turns whose events predate
 * ``turn_id``; QuizViewer renders those cards local-only (no notebook
 * reads or writes), so they can never inherit another turn's answers.
 */
export function extractQuizTurnId(
  events: Array<{ type?: string; turn_id?: string }> | undefined,
): string | null {
  if (!Array.isArray(events)) return null;
  const result = events.find(
    (event) => event.type === "result" && event.turn_id,
  );
  if (result?.turn_id) return result.turn_id;
  return events.find((event) => event.turn_id)?.turn_id ?? null;
}

/**
 * Extract QuizQuestion[] from the raw `result` event metadata returned by
 * the retired generation capability (legacy data compatibility).
 */
export function extractQuizQuestions(
  resultMetadata: Record<string, unknown> | undefined,
): QuizQuestion[] | null {
  if (!resultMetadata) return null;
  const summary = resultMetadata.summary as Record<string, unknown> | undefined;
  if (!summary) return null;
  const results = summary.results as Array<Record<string, unknown>> | undefined;
  if (!Array.isArray(results) || results.length === 0) return null;

  const parsed: Array<QuizQuestion | null> = results.map((item) => {
    const qa = (item.qa_pair ?? item) as Record<string, unknown>;
    if (!qa.question) return null;
    return buildQuizQuestionFromQa(qa);
  });

  return parsed.filter(
    (question): question is QuizQuestion => question !== null,
  );
}

/** The quiz that a retired capability made; only old conversations have one. It can have been saved
 *  as a whole, or only as the events that gave one question after the other. */
export function quizOf({ capability, events = [] }: {
  capability?: string; events?: StreamEvent[];
}): { turnId: string | null; questions: QuizQuestion[] } | null {
  if (capability !== "deep_question") return null;
  const result = events.find(({ type }) => type === "result");
  const questions = result
    ? extractQuizQuestions(result.metadata) : extractStreamingQuizQuestions(events);
  return questions?.length ? { turnId: extractQuizTurnId(events), questions } : null;
}
