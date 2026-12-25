// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/features/chat/ChatStateAdapter.tsx.
import type { AnswerText, AnswerTextContext } from "@/core/turn/conversation-reducer";
import { appendWithEmphasisRepair, repairChineseEmphasis } from "@/lib/markdown-display";
import { presentationMode } from "@/lib/presentation/types";

/** What teaching wrote is shown as it is; its format is read when the answer is drawn. */
function followsPresentation({ capability, answeredBy }: AnswerTextContext): boolean {
  return presentationMode(capability, answeredBy) === "tm.presentation.v2";
}

export const answerText: AnswerText = {
  extend: (shown, delta, raw, answer) =>
    followsPresentation(answer)
      ? raw
      : appendWithEmphasisRepair(shown, delta, raw, answer.language),
  finish: (raw, answer) =>
    followsPresentation(answer) ? raw : repairChineseEmphasis(raw, answer.language),
};
