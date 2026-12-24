// Ported from obsidian-latex-suite (MIT).
// Modified by the Gradus project, 2026: CodeMirror 6 port; snippet
// expansion is suppressed for the whole IME composition.
//
// Source: https://github.com/artisticat1/obsidian-latex-suite
// Path:   src/latex_suite.ts (onInput, getKeymaps),
//         src/features/run_snippets.ts (runSnippetCursor)
// Commit: 734110a4cee5ced5d253395ff2e31703a608eb21 (v1.14.5)
// Copyright (c) 2022 artisticat1 — see THIRD_PARTY_NOTICES.md.
// MIT-licensed project file (not derived from DeepTutor sources).
//
// What this port keeps: snippet expansion on typed characters, autofraction,
// tabstop jumping and tabout — inside formulas only.
//
// What it drops, and why:
//  - file watching, settings tabs, i18n and notices: no plugin host here;
//  - user-supplied snippet/variable files and function replacements: arbitrary
//    JavaScript would run inside the app. Replacements are static templates;
//  - the hover tooltip, conceal, bracket colouring, matrix shortcuts, visual
//    snippets, snippet variables and Obsidian's syntax tree: the live-preview
//    plugin already hides markers, and math detection is our own.

import { closeCompletion } from "@codemirror/autocomplete";
import { Prec, type Extension } from "@codemirror/state";
import { EditorView, keymap } from "@codemirror/view";

import { imeCompositionField } from "../imeComposition";
import { findMathRanges, mathRangeAt } from "../mathRanges";
import { runAutoFraction } from "./autofraction";
import {
  BUILT_IN_SNIPPETS,
  matchSnippet,
  type CompiledSnippet,
} from "./snippets";
import { insertSnippet, moveToTabstop, tabstopField } from "./tabstops";
import { tabout, taboutBackwards } from "./tabout";

/**
 * The LaTeX editing extension: `sr` → `^{2}`, `//` → `\frac{}{}`, `/` after a
 * numerator → a fraction, Tab between tabstops, Shift-Tab back — but only when
 * the cursor is inside a formula.
 */
export function latexSuite(
  snippets: readonly CompiledSnippet[] = BUILT_IN_SNIPPETS,
): readonly Extension[] {
  return [
    tabstopField,
    Prec.high(
      keymap.of([
        {
          key: "Tab",
          run: (view) => moveToTabstop(view, 1) || tabout(view),
        },
        {
          key: "Shift-Tab",
          run: (view) => moveToTabstop(view, -1) || taboutBackwards(view),
        },
      ]),
    ),
    Prec.high(
      EditorView.inputHandler.of((view, from, to, text) => {
        // Never expand while an IME is composing: the candidate window owns
        // these keystrokes, and rewriting the text under it breaks the IME.
        if (
          view.composing ||
          view.state.field(imeCompositionField, false)
        ) {
          return false;
        }
        // Visual snippets and paste are out of scope.
        if (from !== to || text.length !== 1) return false;

        const range = mathRangeAt(findMathRanges(view.state.doc), from);
        if (!range) return false;

        const before = view.state.sliceDoc(range.contentFrom, from);
        const match = matchSnippet(before + text, snippets);
        if (match) {
          closeCompletion(view);
          insertSnippet(view, range.contentFrom + match.from, from, match.expansion);
          return true;
        }

        if (text === "/" && runAutoFraction(view)) {
          closeCompletion(view);
          return true;
        }

        return false;
      }),
    ),
  ];
}
