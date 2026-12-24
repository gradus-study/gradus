// MIT-licensed project file (not derived from DeepTutor sources).

import { EditorState } from "@codemirror/state";
import { EditorView } from "@codemirror/view";
import { act, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import MarkdownEditorImpl from "@/components/editor/MarkdownEditorImpl";
import { setImeComposition } from "@/lib/editor/imeComposition";
import {
  markdownEditorExtensions,
  type MarkdownEditorVariant,
} from "@/lib/editor/markdownEditorExtensions";
import { editorViewFor } from "./helpers/composer-editor";

const openViews: EditorView[] = [];

afterEach(() => {
  for (const view of openViews.splice(0)) view.destroy();
});

async function renderComposerEditor(value: string): Promise<EditorView> {
  render(
    <MarkdownEditorImpl
      value={value}
      onChange={() => undefined}
      variant="composer"
    />,
  );
  const input = await screen.findByRole("textbox");
  const view = editorViewFor(input);
  expect(view).not.toBeNull();
  return view!;
}

function moveCaret(view: EditorView, anchor: number): void {
  act(() => {
    view.dispatch({ selection: { anchor } });
  });
}

function isVisible(mark: Element): boolean {
  // Element-level reveal wraps the library's own hidden mark, so a mark is
  // shown when it or one of its wrappers carries the visible class.
  return Boolean(mark.closest(".cm-formatting-inline-visible"));
}

describe("composer live preview", () => {
  it("hides a heading marker while the caret is on another line", async () => {
    const view = await renderComposerEditor("# 测试标题\n正文");
    const headingMark = () =>
      view.contentDOM.querySelector(".cm-formatting-block");
    expect(headingMark()).not.toBeNull();

    moveCaret(view, view.state.doc.length);
    expect(headingMark()?.textContent).toBe("#");
    expect(headingMark()?.classList.contains("cm-formatting-block-visible")).toBe(
      false,
    );

    // Back on the heading line the source returns.
    moveCaret(view, 2);
    expect(headingMark()?.classList.contains("cm-formatting-block-visible")).toBe(
      true,
    );
  });

  it("hides bold markers while the caret is outside the element", async () => {
    const view = await renderComposerEditor("**粗体** 后");
    const marks = () =>
      Array.from(view.contentDOM.querySelectorAll(".cm-formatting-inline"));
    expect(marks()).toHaveLength(2);
    expect(marks().every((mark) => !isVisible(mark))).toBe(true);
    expect(view.contentDOM.querySelector(".cm-strong")).not.toBeNull();

    moveCaret(view, 4);
    expect(marks().every(isVisible)).toBe(true);
  });

  it("hides link syntax but keeps the link text styled", async () => {
    const view = await renderComposerEditor("[链接](https://a.b) 后");
    const marks = () =>
      Array.from(view.contentDOM.querySelectorAll(".cm-formatting-inline"));
    // Four LinkMark tokens and the URL.
    expect(marks()).toHaveLength(5);
    expect(marks().every((mark) => !isVisible(mark))).toBe(true);
    expect(
      Array.from(view.contentDOM.querySelectorAll(".cm-link")).some((node) =>
        node.textContent?.includes("链接"),
      ),
    ).toBe(true);

    moveCaret(view, 2);
    expect(marks().every(isVisible)).toBe(true);
  });

  it.each([
    ["- 项目\n正文", ".cm-md-list-line", "•"],
    ["1. 项目\n正文", ".cm-md-list-line", "1."],
    ["> 引用\n正文", ".cm-md-quote-line", null],
  ])(
    "keeps a visible block symbol for %s",
    async (doc, selector, expectedMark) => {
      const view = await renderComposerEditor(doc);
      moveCaret(view, view.state.doc.length);
      const line = view.contentDOM.querySelector(selector);
      expect(line).not.toBeNull();
      if (expectedMark !== null) {
        expect(line?.getAttribute("data-md-mark")).toBe(expectedMark);
      }
    },
  );

  it("keeps the same decorations for the duration of an IME composition", async () => {
    const view = await renderComposerEditor("- 项目\n正文");
    moveCaret(view, view.state.doc.length);
    const snapshot = () =>
      Array.from(view.contentDOM.querySelectorAll(".cm-md-list-line")).map(
        (line) => [line.className, line.getAttribute("data-md-mark")],
      );
    const before = snapshot();
    expect(before).toHaveLength(1);

    act(() => {
      view.dispatch({ effects: setImeComposition.of(true) });
      view.dispatch({ changes: { from: view.state.doc.length, insert: "字" } });
    });
    expect(snapshot()).toEqual(before);

    act(() => {
      view.dispatch({ effects: setImeComposition.of(false) });
    });
    expect(snapshot()).toEqual(before);
  });

  it("keeps the composing element's source on screen", async () => {
    const view = await renderComposerEditor("**粗体** 后");
    const marks = () =>
      Array.from(view.contentDOM.querySelectorAll(".cm-formatting-inline"));
    moveCaret(view, 4);
    expect(marks().every(isVisible)).toBe(true);

    act(() => {
      view.dispatch({ effects: setImeComposition.of(true) });
      view.dispatch({ changes: { from: 4, insert: "字" } });
    });
    // The candidate window must not see the source markers collapse.
    expect(marks().every(isVisible)).toBe(true);
  });
});

describe("variant parity", () => {
  it.each<MarkdownEditorVariant>(["composer", "panel"])(
    "hides markers in the %s variant",
    (variant) => {
      const view = new EditorView({
        state: EditorState.create({
          doc: "# 标题\n**粗体** 后",
          selection: { anchor: 0 },
          extensions: markdownEditorExtensions({ variant }),
        }),
        parent: document.body,
      });
      openViews.push(view);

      act(() => {
        view.dispatch({ selection: { anchor: view.state.doc.length } });
      });

      const heading = view.contentDOM.querySelector(".cm-formatting-block");
      expect(heading?.textContent).toBe("#");
      expect(
        heading?.classList.contains("cm-formatting-block-visible"),
      ).toBe(false);

      const bold = Array.from(
        view.contentDOM.querySelectorAll(".cm-formatting-inline"),
      );
      expect(bold.length).toBeGreaterThan(0);
      expect(bold.every((mark) => !isVisible(mark))).toBe(true);
    },
  );
});
