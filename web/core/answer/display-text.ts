// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/features/chat/ChatStateAdapter.tsx.
import type { AnsweredBy } from "../turn/answered-by";
import { appendWithEmphasisRepair, repairChineseEmphasis } from "./markdown-display";
import { presentationMode } from "./presentation/types";

export interface AnswerSource {
  capability?: string;
  answeredBy?: AnsweredBy;
  language: string;
}

/** What teaching wrote is shown as it is; its format is read when the answer is drawn. */
function followsPresentation({ capability, answeredBy }: AnswerSource): boolean {
  return presentationMode(capability, answeredBy) === "tm.presentation.v2";
}

/** The displayed text after ``delta`` arrived; ``raw`` is all the model wrote so far. */
export function extendAnswerText(
  shown: string,
  delta: string,
  raw: string,
  source: AnswerSource,
): string {
  return followsPresentation(source)
    ? raw
    : appendWithEmphasisRepair(shown, delta, raw, source.language);
}

/** The displayed text of an answer that has ended. */
export function finishAnswerText(raw: string, source: AnswerSource): string {
  return followsPresentation(source) ? raw : repairChineseEmphasis(raw, source.language);
}
