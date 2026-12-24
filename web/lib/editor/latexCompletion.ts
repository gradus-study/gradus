// MIT-licensed project file (not derived from DeepTutor sources).

import type {
  CompletionContext,
  CompletionResult,
} from "@codemirror/autocomplete";

import { imeCompositionField } from "./imeComposition";
import { LATEX_COMMANDS } from "./latexCommandList";
import { expandSnippetTemplate } from "./latexSuite/template";
import { insertSnippet } from "./latexSuite/tabstops";
import { findMathRanges, mathRangeAt } from "./mathRanges";

/** `\` plus any letters typed so far, directly before the cursor. */
const COMMAND_QUERY = /\\[a-zA-Z]*$/;

/**
 * LaTeX command completion, active only inside a formula.
 *
 * Accepting a command inserts its template and leaves the cursor on the first
 * tabstop, so `\frac` arrives as `\frac{}{}` with the numerator selected
 * rather than as two braces to hunt through.
 */
export function latexCompletionSource(
  context: CompletionContext,
): CompletionResult | null {
  // Never open (or keep) a popup under an IME candidate window: the popup's
  // key handling races the composition and can eat the confirmed candidate.
  if (
    context.view?.composing ||
    context.view?.state.field(imeCompositionField, false)
  ) {
    return null;
  }

  const range = mathRangeAt(findMathRanges(context.state.doc), context.pos);
  if (!range) return null;
  if (context.pos > range.contentTo) return null;

  const query = context.matchBefore(COMMAND_QUERY);
  if (!query) return null;

  return {
    from: query.from,
    to: query.to,
    validFor: COMMAND_QUERY,
    options: LATEX_COMMANDS.map((command) => ({
      label: command.label,
      detail: command.detail,
      type: "keyword",
      apply: (view, _completion, from, to) => {
        insertSnippet(view, from, to, expandSnippetTemplate(command.insert));
      },
    })),
  };
}
