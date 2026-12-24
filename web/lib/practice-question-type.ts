// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * The name a practice card wears: 单选题, 多选题,
 * 填空题 — and a neutral 题目 for anything that is none of those.
 *
 * The control still follows the stored type exactly as before: a multi-answer
 * type fills checkboxes, anything else with options fills radios, and a card
 * without options takes free text. Only the title is decided here, and a
 * free-text card is called 填空题 only when its type really is a fill-in type;
 * short answers, essays and calculations keep the neutral name.
 */

import { isFillInBlankQuizQuestion } from '@/lib/quiz-question-type'

export type PracticeCardKind = 'single' | 'multi' | 'fill' | 'question'

/** i18n keys; the caller translates them. */
export const PRACTICE_CARD_KIND_LABEL: Record<PracticeCardKind, string> = {
  single: 'Single choice',
  multi: 'Multiple choice',
  fill: 'Fill in the blank',
  question: 'Question',
}

/**
 * Exactly the types the server grades as multi-answer
 * (`deeptutor/services/practice/answers.py`). The importer writes
 * `multi_choice` (`services/practice/importing.py`); `multiple_select` is a
 * legacy spelling the grader still accepts. `multiple_choice` and `mcq` are
 * normalised to `single_choice` on import, so they are not multi here either.
 */
const MULTI_TYPES = new Set(['multi_choice', 'multiple_select'])

/**
 * The fill-in types that actually reach a card: `fill_blank` (importer),
 * `fill_in_blank` (quiz pipeline `QuestionType`) and `fill` (question-bank
 * `QTYPES`). The shared quiz alias table adds the remaining spellings
 * (`cloze`, `fill-in-the-blank`).
 */
const FILL_TYPES = new Set(['fill_blank', 'fill_in_blank', 'fill'])

export function practiceCardKind(
  questionType: string | null | undefined,
  options?: Record<string, string> | null,
): PracticeCardKind {
  const normalized = String(questionType ?? '')
    .trim()
    .toLowerCase()
    .replace(/[\s-]+/g, '_')
  if (MULTI_TYPES.has(normalized)) return 'multi'
  if (Object.keys(options ?? {}).length > 0) return 'single'
  if (FILL_TYPES.has(normalized) || isFillInBlankQuizQuestion(normalized)) return 'fill'
  return 'question'
}
