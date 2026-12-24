import {
  EditorState,
  type TransactionSpec,
} from "@codemirror/state";
import { EditorView } from "@codemirror/view";
import type { CompletionContext } from "@codemirror/autocomplete";
import { afterEach, describe, expect, it } from "vitest";

import { latexCompletionSource } from "@/lib/editor/latexCompletion";
import { runAutoFraction } from "@/lib/editor/latexSuite/autofraction";
import { matchSnippet } from "@/lib/editor/latexSuite/snippets";
import {
  groupTabstops,
  moveToTabstop,
  tabstopField,
} from "@/lib/editor/latexSuite/tabstops";
import { tabout, taboutBackwards } from "@/lib/editor/latexSuite/tabout";
import { expandSnippetTemplate } from "@/lib/editor/latexSuite/template";
import { markdownEditorExtensions } from "@/lib/editor/markdownEditorExtensions";

describe("snippet template expansion", () => {
  it("turns $n into tabstops and keeps the text between them", () => {
    expect(expandSnippetTemplate("\\frac{$0}{$1}$2")).toEqual({
      insert: "\\frac{}{}",
      tabstops: [
        { index: [0], from: 6, to: 6 },
        { index: [1], from: 8, to: 8 },
        { index: [2], from: 9, to: 9 },
      ],
    });
  });

  it("selects placeholder text for ${n:default}", () => {
    const { insert, tabstops } = expandSnippetTemplate("\\lim_{${0:n} \\to $1}");
    expect(insert).toBe("\\lim_{n \\to }");
    expect(tabstops[0]).toEqual({ index: [0], from: 6, to: 7 });
  });

  it("fills capture placeholders from a regex trigger", () => {
    const match = matchSnippet("xhat");
    expect(match?.from).toBe(0);
    expect(match?.expansion.insert).toBe("\\hat{x}");
  });

  it("leaves unknown capture placeholders alone", () => {
    expect(expandSnippetTemplate("\\[[0]]").insert).toBe("\\[[0]]");
  });
});

describe("snippet triggers", () => {
  it.each([
    ["sr", "^{2}"],
    ["cb", "^{3}"],
    ["_", "_{}"],
    ["@a", "\\alpha"],
    [":e", "\\varepsilon"],
    ["->", "\\to"],
    [">=", "\\geq"],
    ["ooo", "\\infty"],
  ])("%s expands to %s", (typed, expected) => {
    const match = matchSnippet(typed);
    expect(match?.from).toBe(0);
    expect(match?.expansion.insert).toBe(expected);
  });

  it("matches a trigger only at the end of the typed text", () => {
    expect(matchSnippet("asr")).toMatchObject({ from: 1 });
    expect(matchSnippet("srx")).toBeNull();
  });

  it("expands // into a fraction with the cursor in the numerator", () => {
    const match = matchSnippet("a //");
    expect(match?.from).toBe(2);
    expect(match?.expansion.insert).toBe("\\frac{}{}");
    expect(groupTabstops(match?.expansion.tabstops ?? [])).toHaveLength(3);
  });
});

describe("autofraction", () => {
  it("wraps the run before the cursor in \\frac", () => {
    const { handled, state } = runInFakeView("$ab$", 3, runAutoFraction);
    expect(handled).toBe(true);
    expect(state.doc.toString()).toBe("$\\frac{ab}{}$");
  });

  it("keeps brackets, signs and Greek arguments together", () => {
    expect(runInFakeView("$a+b$", 4).state.doc.toString()).toBe(
      "$a+\\frac{b}{}$",
    );
    expect(runInFakeView("$f(x)$", 5).state.doc.toString()).toBe(
      "$\\frac{f(x)}{}$",
    );
    expect(runInFakeView("$\\alpha x$", 9).state.doc.toString()).toBe(
      "$\\frac{\\alpha x}{}$",
    );
  });

  it("does nothing with an empty numerator or outside maths", () => {
    expect(runInFakeView("$a+$", 3).handled).toBe(false);
    expect(runInFakeView("ab", 2).handled).toBe(false);
  });

  it("uses a selection as the numerator", () => {
    const { handled, state } = runInFakeView("$ab$", 1, runAutoFraction, 3);
    expect(handled).toBe(true);
    expect(state.doc.toString()).toBe("$\\frac{ab}{}$");
  });
});

describe("LaTeX completion tabstops", () => {
  const openViews: EditorView[] = [];

  afterEach(() => {
    for (const view of openViews.splice(0)) view.destroy();
  });

  function editorFor(doc: string, caret: number): EditorView {
    const view = new EditorView({
      state: EditorState.create({
        doc,
        selection: { anchor: caret },
        extensions: markdownEditorExtensions({ variant: "composer" }),
      }),
      parent: document.body,
    });
    openViews.push(view);
    return view;
  }

  function acceptCompletion(view: EditorView, label: string): void {
    const caret = view.state.selection.main.head;
    const from = view.state.doc.toString().lastIndexOf("\\");
    const result = latexCompletionSource({
      view,
      state: view.state,
      pos: caret,
      matchBefore: () => ({
        from,
        to: caret,
        text: view.state.sliceDoc(from, caret),
      }),
    } as unknown as CompletionContext);

    expect(result).not.toBeNull();
    const option = result?.options.find((candidate) => candidate.label === label);
    expect(option).toBeDefined();
    const apply = option?.apply;
    expect(typeof apply).toBe("function");
    if (typeof apply === "function" && option) {
      apply(view, option, result!.from, result!.to ?? caret);
    }
  }

  /** Type over the current selection, the way CodeMirror's input handler does. */
  function typeText(view: EditorView, text: string): void {
    const selection = view.state.selection.main;
    view.dispatch({
      changes: { from: selection.from, to: selection.to, insert: text },
      selection: { anchor: selection.from + text.length },
      userEvent: "input.type",
    });
  }

  /** The pair latexSuite's keymap runs for Tab. */
  function pressTab(view: EditorView): boolean {
    return moveToTabstop(view, 1) || tabout(view);
  }

  /** The pair latexSuite's keymap runs for Shift-Tab. */
  function pressShiftTab(view: EditorView): boolean {
    return moveToTabstop(view, -1) || taboutBackwards(view);
  }

  it("walks \\frac's numerator and denominator, then leaves the command", () => {
    const view = editorFor("$\\frac$", 6);

    acceptCompletion(view, "\\frac");
    expect(view.state.doc.toString()).toBe("$\\frac{}{}$");

    typeText(view, "1");
    expect(view.state.doc.toString()).toBe("$\\frac{1}{}$");

    expect(pressTab(view)).toBe(true);
    typeText(view, "2");
    expect(view.state.doc.toString()).toBe("$\\frac{1}{2}$");

    expect(pressTab(view)).toBe(true);
    expect(view.state.selection.main.head).toBe(12);
    expect(view.state.doc.toString()).toBe("$\\frac{1}{2}$");
  });

  it("walks back through stops with Shift-Tab and leaves at the start", () => {
    const view = editorFor("$\\frac$", 6);

    acceptCompletion(view, "\\frac");
    typeText(view, "1");
    expect(pressTab(view)).toBe(true);

    expect(pressShiftTab(view)).toBe(true);
    expect(view.state.selection.main.from).toBe(7);
    expect(view.state.selection.main.to).toBe(8);

    expect(pressShiftTab(view)).toBe(true);
    expect(view.state.selection.main.head).toBe(6);
  });

  it("leaves \\sqrt after its only tabstop", () => {
    const view = editorFor("$\\sqrt$", 6);

    acceptCompletion(view, "\\sqrt");
    expect(view.state.doc.toString()).toBe("$\\sqrt{}$");

    typeText(view, "2");
    expect(view.state.doc.toString()).toBe("$\\sqrt{2}$");

    expect(pressTab(view)).toBe(true);
    expect(view.state.selection.main.head).toBe(
      view.state.doc.toString().lastIndexOf("$"),
    );
  });

  it("moves through \\sum's subscript, superscript and trailing stop", () => {
    const view = editorFor("$\\sum$", 5);

    acceptCompletion(view, "\\sum");
    expect(view.state.doc.toString()).toBe("$\\sum_{i=1}^{n} $");

    typeText(view, "k");
    expect(view.state.doc.toString()).toBe("$\\sum_{k=1}^{n} $");

    expect(pressTab(view)).toBe(true);
    typeText(view, "1");
    expect(view.state.doc.toString()).toBe("$\\sum_{k=1}^{n} $");

    expect(pressTab(view)).toBe(true);
    typeText(view, "m");
    expect(view.state.doc.toString()).toBe("$\\sum_{k=1}^{m} $");

    expect(pressTab(view)).toBe(true);
    typeText(view, "x");

    expect(view.state.doc.toString()).toBe("$\\sum_{k=1}^{m} x$");
    expect(view.state.selection.main.head).toBe(
      view.state.doc.toString().lastIndexOf("$"),
    );
  });
});

/**
 * `runAutoFraction` only needs the state, `sliceDoc` and `dispatch`; running
 * it against a real `EditorView` in jsdom would need layout and paint, so this
 * applies the dispatched transaction to a state instead.
 */
function runInFakeView(
  doc: string,
  anchor: number,
  run: (view: EditorView) => boolean = runAutoFraction,
  head: number = anchor,
): { handled: boolean; state: EditorState } {
  let state = EditorState.create({
    doc,
    selection: { anchor, head },
    extensions: [tabstopField],
  });

  const view = {
    get state() {
      return state;
    },
    dispatch(...specs: TransactionSpec[]) {
      state = state.update(...specs).state;
    },
  } as unknown as EditorView;

  return { handled: run(view), state };
}
