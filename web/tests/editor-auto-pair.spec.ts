// MIT-licensed project file (not derived from DeepTutor sources).

import { EditorState } from "@codemirror/state";
import { EditorView } from "@codemirror/view";
import { afterEach, describe, expect, it } from "vitest";

import { setImeComposition } from "@/lib/editor/imeComposition";
import { markdownEditorExtensions } from "@/lib/editor/markdownEditorExtensions";
import { deletePairedDelimiters } from "@/lib/editor/mathAutoPair";

const openViews: EditorView[] = [];

afterEach(() => {
  for (const view of openViews.splice(0)) view.destroy();
});

function editorFor(doc: string, anchor: number, head = anchor): EditorView {
  const view = new EditorView({
    state: EditorState.create({
      doc,
      selection: { anchor, head },
      extensions: markdownEditorExtensions({ variant: "composer" }),
    }),
    parent: document.body,
  });
  openViews.push(view);
  return view;
}

/**
 * Type through CodeMirror's input-handler facet, the way the browser does:
 * every registered handler gets the character, and the default insertion runs
 * only when all of them decline.
 */
function typeText(view: EditorView, text: string): void {
  for (const char of [...text]) {
    const selection = view.state.selection.main;
    const insert = () =>
      view.state.update({
        changes: { from: selection.from, to: selection.to, insert: char },
        selection: { anchor: selection.from + char.length },
      });
    let handled = false;
    for (const handler of view.state.facet(EditorView.inputHandler)) {
      if (handler(view, selection.from, selection.to, char, insert)) {
        handled = true;
        break;
      }
    }
    if (handled) continue;
    view.dispatch({
      changes: { from: selection.from, to: selection.to, insert: char },
      selection: { anchor: selection.from + char.length },
      userEvent: "input.type",
    });
  }
}

function pressBackspace(view: EditorView): boolean {
  const event = new KeyboardEvent("keydown", {
    key: "Backspace",
    bubbles: true,
    cancelable: true,
  });
  view.contentDOM.dispatchEvent(event);
  return event.defaultPrevented;
}

function text(view: EditorView): string {
  return view.state.doc.toString();
}

function caret(view: EditorView): number {
  return view.state.selection.main.head;
}

describe("bracket pairing inside a formula", () => {
  it.each([
    ["(", "$x()$"],
    ["[", "$x[]$"],
    ["{", "$x{}$"],
  ])("pairs %s with its closer", (typed, expected) => {
    const view = editorFor("$x$", 2);
    typeText(view, typed);
    expect(text(view)).toBe(expected);
    // The caret sits between the pair.
    expect(caret(view)).toBe(3);
  });

  it.each([
    [")", "$x()$"],
    ["]", "$x[]$"],
    ["}", "$x{}$"],
  ])("skips an existing %s at the caret", (typed, doc) => {
    const view = editorFor(doc, 3);
    typeText(view, typed);
    expect(text(view)).toBe(doc);
    expect(caret(view)).toBe(4);
  });

  it.each(["$x()$", "$x[]$", "$x{}$"])(
    "backspace removes both characters of the empty pair in %s",
    (doc) => {
    const view = editorFor(doc, 3);
    expect(pressBackspace(view)).toBe(true);
    expect(text(view)).toBe("$x$");
    expect(caret(view)).toBe(2);
    },
  );

  it("does not pair brackets outside a formula", () => {
    const view = editorFor("普通文字", 4);
    typeText(view, "(");
    expect(text(view)).toBe("普通文字(");

    // Nor does it skip a closing bracket there.
    const second = editorFor("普通()", 3);
    typeText(second, ")");
    expect(text(second)).toBe("普通())");

    // And backspace is an ordinary single-character delete, not pair removal.
    expect(deletePairedDelimiters(editorFor("()", 1))).toBe(false);
  });

  it("pairs inside an empty $ $ formula, before any range exists", () => {
    const view = editorFor("$$", 1);
    typeText(view, "(");
    expect(text(view)).toBe("$()$");
    expect(caret(view)).toBe(2);
  });

  it("pairs on an empty line of a display formula", () => {
    const view = editorFor("$$\n\n$$", 3);
    typeText(view, "[");
    expect(text(view)).toBe("$$\n[]\n$$");
    expect(caret(view)).toBe(4);
  });
});

describe("$ pairing", () => {
  it("inserts a pair with the caret in the middle", () => {
    const view = editorFor("", 0);
    typeText(view, "$");
    expect(text(view)).toBe("$$");
    expect(caret(view)).toBe(1);
  });

  it("skips the closing $ instead of doubling it", () => {
    const view = editorFor("$x$", 2);
    typeText(view, "$");
    expect(text(view)).toBe("$x$");
    expect(caret(view)).toBe(3);
  });

  it("backspace removes an empty $ pair", () => {
    const view = editorFor("$$", 1);
    expect(pressBackspace(view)).toBe(true);
    expect(text(view)).toBe("");
    expect(caret(view)).toBe(0);
  });

  it("wraps a selection", () => {
    const view = editorFor("abc", 0, 3);
    typeText(view, "$");
    expect(text(view)).toBe("$abc$");
    expect(caret(view)).toBe(5);
  });

  it("turns a second $ into a display formula", () => {
    const view = editorFor("", 0);
    typeText(view, "$$");
    expect(text(view)).toBe("$$\n\n$$");
    expect(caret(view)).toBe(3);
  });

  it("does not fire after a backslash", () => {
    const view = editorFor("\\", 1);
    typeText(view, "$");
    expect(text(view)).toBe("\\$");
    expect(caret(view)).toBe(2);
  });

  it("does not treat the full-width ￥ as a delimiter", () => {
    const view = editorFor("", 0);
    typeText(view, "￥");
    expect(text(view)).toBe("￥");
  });
});

describe("IME composition", () => {
  it("does not pair brackets or dollars while composing", () => {
    const brackets = editorFor("$x$", 2);
    brackets.dispatch({ effects: setImeComposition.of(true) });
    typeText(brackets, "(");
    expect(text(brackets)).toBe("$x($");

    const dollars = editorFor("", 0);
    dollars.dispatch({ effects: setImeComposition.of(true) });
    typeText(dollars, "$");
    expect(text(dollars)).toBe("$");

    // ...and backspace stops consuming pairs for the duration.
    const pair = editorFor("$$", 1);
    pair.dispatch({ effects: setImeComposition.of(true) });
    expect(deletePairedDelimiters(pair)).toBe(false);
    // The browser's own Backspace still deletes one character.
    pressBackspace(pair);
    expect(text(pair)).toBe("$");
  });

  it("pairs again once the composition ends", () => {
    const view = editorFor("$x$", 2);
    view.dispatch({ effects: setImeComposition.of(true) });
    view.dispatch({ effects: setImeComposition.of(false) });
    typeText(view, "(");
    expect(text(view)).toBe("$x()$");
  });
});

describe("currency-like typing", () => {
  it("records the extra paired $ the key sequence produces", () => {
    // The first `$` is paired; the second one lands outside a recognised
    // formula (`$5 和 $` is not maths to the renderer), so the `$` rule pairs
    // it again. The result is one `$` longer than the literal string typed.
    const view = editorFor("", 0);
    typeText(view, "$5 和 $10");
    expect(text(view)).toBe("$5 和 $10$$");
  });
});
