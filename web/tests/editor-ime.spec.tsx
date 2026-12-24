// MIT-licensed project file (not derived from DeepTutor sources).

import { act, fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import type { CompletionContext } from "@codemirror/autocomplete";

import MarkdownEditorImpl, {
  type MarkdownEditorApi,
} from "@/components/editor/MarkdownEditorImpl";
import { editorViewFor } from "./helpers/composer-editor";
import { latexCompletionSource } from "@/lib/editor/latexCompletion";
import {
  imeCompositionField,
  setImeComposition,
} from "@/lib/editor/imeComposition";
import { markdownMathField } from "@/lib/editor/markdownMath";

it("freezes the maths decorations for the duration of an IME composition", async () => {
  render(
    <MarkdownEditorImpl
      value="前 $x$ 后"
      onChange={() => undefined}
      variant="composer"
    />,
  );
  const input = await screen.findByRole("textbox");
  const view = editorViewFor(input)!;
  expect(view).not.toBeNull();

  const before = view.state.field(markdownMathField);
  act(() => {
    view.dispatch({ effects: setImeComposition.of(true) });
    view.dispatch({ changes: { from: 4, insert: "y" } });
  });
  expect(view.state.doc.toString()).toBe("前 $xy$ 后");
  expect(view.state.field(markdownMathField)).toBe(before);

  act(() => {
    view.dispatch({ effects: setImeComposition.of(false) });
  });
  expect(view.state.field(markdownMathField)).not.toBe(before);
});

it("keeps LaTeX completion closed for the whole IME composition", async () => {
  render(
    <MarkdownEditorImpl
      value="$\\f$"
      onChange={() => undefined}
      variant="composer"
    />,
  );
  const input = await screen.findByRole("textbox");
  const view = editorViewFor(input)!;

  const completionContext = (): CompletionContext =>
    ({
      view,
      state: view.state,
      pos: 3,
      matchBefore: () => ({ from: 1, to: 3, text: "\\f" }),
    }) as unknown as CompletionContext;

  act(() => {
    view.dispatch({ effects: setImeComposition.of(true) });
  });
  expect(latexCompletionSource(completionContext())).toBeNull();

  act(() => {
    view.dispatch({ effects: setImeComposition.of(false) });
  });
  expect(latexCompletionSource(completionContext())).not.toBeNull();
});

it("keeps the decoration guard until after WebKit's final input", async () => {
  render(<MarkdownEditorImpl value="" onChange={vi.fn()} variant="composer" />);
  const input = screen.getByRole("textbox");
  const view = editorViewFor(input)!;
  fireEvent.compositionStart(input);
  fireEvent.compositionEnd(input);
  expect(view.state.field(imeCompositionField)).toBe(true);
  fireEvent.input(input, { inputType: "insertFromComposition", data: "汉字" });
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 30));
  });
  expect(view.state.field(imeCompositionField)).toBe(false);
});

it("releases the CodeMirror decoration guard on blur if compositionend is lost", async () => {
  render(<MarkdownEditorImpl value="" onChange={vi.fn()} variant="composer" />);
  const input = screen.getByRole("textbox");
  const view = editorViewFor(input)!;
  fireEvent.compositionStart(input);
  expect(view.state.field(imeCompositionField)).toBe(true);
  fireEvent.blur(input);
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 30));
  });
  expect(view.state.field(imeCompositionField)).toBe(false);
});

it("defers controlled or imperative content/selection changes until composition commits", async () => {
  let api: MarkdownEditorApi | null = null;
  const onReady = (next: MarkdownEditorApi | null) => {
    api = next;
  };
  const onChange = vi.fn();
  const { rerender } = render(
    <MarkdownEditorImpl
      value=""
      onChange={onChange}
      onReady={onReady}
      variant="composer"
    />,
  );
  const input = screen.getByRole("textbox");
  const view = editorViewFor(input)!;
  fireEvent.compositionStart(input);
  const dispatch = vi.spyOn(view, "dispatch");
  rerender(
    <MarkdownEditorImpl
      value="external"
      onChange={onChange}
      onReady={onReady}
      variant="composer"
    />,
  );
  act(() => {
    api?.setValue("prefill", { anchor: 2, head: 2 });
    api?.setSelection({ anchor: 0, head: 0 });
    api?.focus();
  });
  expect(dispatch).not.toHaveBeenCalled();
  expect(view.state.doc.toString()).toBe("");
  fireEvent.compositionEnd(input);
  fireEvent.input(input, {
    inputType: "insertFromComposition",
    data: "汉字",
  });
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 30));
  });
  expect(view.state.doc.toString()).toBe("prefill");
  expect(view.state.selection.main).toMatchObject({ anchor: 0, head: 0 });
});

it("uses CodeMirror's composing state even when compositionstart was missed", async () => {
  let api: MarkdownEditorApi | null = null;
  const onChange = vi.fn();
  render(
    <MarkdownEditorImpl
      value=""
      onChange={onChange}
      onReady={(next) => { api = next; }}
      variant="composer"
    />,
  );
  const input = screen.getByRole("textbox");
  const view = editorViewFor(input)!;
  const composing = vi.spyOn(view, "composing", "get").mockReturnValue(true);
  const dispatch = vi.spyOn(view, "dispatch");
  act(() => api?.setValue("prefill"));
  expect(dispatch).not.toHaveBeenCalled();
  composing.mockReturnValue(false);
  fireEvent.compositionEnd(input);
  fireEvent.input(input, { inputType: "insertText", data: "汉字" });
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 30));
  });
  expect(view.state.doc.toString()).toBe("prefill");
  expect(onChange).toHaveBeenLastCalledWith("prefill", expect.any(Object));
});

it("recovers a lost CodeMirror compositionend on a non-composing keydown", async () => {
  render(
    <MarkdownEditorImpl
      value=""
      onChange={() => undefined}
      variant="composer"
    />,
  );
  const input = screen.getByRole("textbox");
  const view = editorViewFor(input)!;
  const composing = vi.spyOn(view, "composing", "get").mockReturnValue(true);
  fireEvent.compositionStart(input);
  expect(view.state.field(imeCompositionField)).toBe(true);

  composing.mockReturnValue(false);
  fireEvent.keyDown(input, { key: "a", isComposing: false });
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 30));
  });

  expect(view.state.field(imeCompositionField)).toBe(false);
  composing.mockRestore();
});

it("keeps a paused CodeMirror composition guarded past five seconds", () => {
  vi.useFakeTimers();
  try {
    let api: MarkdownEditorApi | null = null;
    const onChange = vi.fn();
    render(
      <MarkdownEditorImpl
        value=""
        onChange={onChange}
        onReady={(next) => {
          api = next;
        }}
        variant="composer"
      />,
    );
    const input = screen.getByRole("textbox");
    const view = editorViewFor(input)!;
    fireEvent.compositionStart(input);
    const composing = vi.spyOn(view, "composing", "get").mockReturnValue(true);

    act(() => {
      view.dispatch({ changes: { from: 0, insert: "hanzi" } });
      api?.setValue("prefill", { anchor: 0, head: 0 });
      vi.advanceTimersByTime(5001);
    });

    expect(view.state.doc.toString()).toBe("hanzi");
    expect(view.state.field(imeCompositionField)).toBe(true);
    composing.mockReturnValue(false);
    act(() => {
      view.dispatch({
        changes: { from: 0, to: view.state.doc.length, insert: "汉字" },
      });
    });
    fireEvent.input(input, { inputType: "insertText", data: "汉字", isComposing: false });
    act(() => {
      vi.runOnlyPendingTimers();
    });
    expect(view.state.doc.toString()).toBe("prefill");
    expect(onChange).toHaveBeenLastCalledWith("prefill", {
      anchor: 0,
      head: 0,
    });
    expect(onChange).toHaveBeenCalledWith("汉字", {
      anchor: 0,
      head: 0,
    });
    expect(onChange).not.toHaveBeenCalledWith("hanzi", expect.any(Object));
    expect(view.state.field(imeCompositionField)).toBe(false);
    composing.mockRestore();
  } finally {
    vi.useRealTimers();
  }
});
