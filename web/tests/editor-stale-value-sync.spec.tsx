// MIT-licensed project file (not derived from DeepTutor sources).

import { act, render } from "@testing-library/react";
import { afterAll, beforeAll, expect, it, vi } from "vitest";

import MarkdownEditorImpl from "@/components/editor/MarkdownEditorImpl";
import { editorViewFor, waitForEditor } from "./helpers/composer-editor";

const rangeRects = Object.getOwnPropertyDescriptor(Range.prototype, "getClientRects");
const rangeBounds = Object.getOwnPropertyDescriptor(Range.prototype, "getBoundingClientRect");
beforeAll(() => {
  Object.defineProperties(Range.prototype, {
    getClientRects: { configurable: true, value: () => [] },
    getBoundingClientRect: { configurable: true, value: () => new DOMRect() },
  });
});
afterAll(() => {
  if (rangeRects) Object.defineProperty(Range.prototype, "getClientRects", rangeRects);
  if (rangeBounds) Object.defineProperty(Range.prototype, "getBoundingClientRect", rangeBounds);
});

// On iOS the committed IME text is reported from a timer, and
// Backspace edits the document before the parent renders that report. The
// render that finally carries the older report must not write it back.
it("does not restore an older report over a newer edit", async () => {
  const onChange = vi.fn();
  const { container, rerender } = render(
    <MarkdownEditorImpl value="" onChange={onChange} />,
  );
  await waitForEditor(container.firstElementChild as HTMLElement);
  const view = editorViewFor(container.querySelector(".cm-content") as HTMLElement)!;

  act(() => {
    view.dispatch({ changes: { from: 0, insert: "ab" }, selection: { anchor: 2 } });
    view.dispatch({ changes: { from: 1, to: 2 }, selection: { anchor: 1 }, userEvent: "delete.backward" });
  });
  expect(onChange.mock.calls.map(([doc]) => doc)).toEqual(["ab", "a"]);

  rerender(<MarkdownEditorImpl value="ab" onChange={onChange} />);
  await act(async () => {});
  expect(view.state.doc.toString()).toBe("a");
  expect(view.state.selection.main.head).toBe(1);

  rerender(<MarkdownEditorImpl value="a" onChange={onChange} />);
  await act(async () => {});
  expect(view.state.doc.toString()).toBe("a");

  // A value the editor never reported is the parent's and still applies.
  rerender(<MarkdownEditorImpl value="" onChange={onChange} />);
  await act(async () => {});
  expect(view.state.doc.toString()).toBe("");
});

it("does not let an old report mask a value the parent sets later", async () => {
  let now = 1000;
  const clock = vi.spyOn(performance, "now").mockImplementation(() => now);
  try {
    const onChange = vi.fn();
    const { container, rerender } = render(
      <MarkdownEditorImpl value="" onChange={onChange} />,
    );
    await waitForEditor(container.firstElementChild as HTMLElement);
    const view = editorViewFor(container.querySelector(".cm-content") as HTMLElement)!;

    // "a" then "" are reported and React batches them: the parent stays at "".
    act(() => {
      view.dispatch({ changes: { from: 0, insert: "a" }, selection: { anchor: 1 } });
      view.dispatch({ changes: { from: 0, to: 1 }, selection: { anchor: 0 } });
    });
    expect(onChange.mock.calls.map(([doc]) => doc)).toEqual(["a", ""]);

    // Later the parent restores a draft that happens to read "a".
    now += 5000;
    rerender(<MarkdownEditorImpl value="a" onChange={onChange} />);
    await act(async () => {});
    expect(view.state.doc.toString()).toBe("a");
  } finally {
    clock.mockRestore();
  }
});

it("still applies a value the parent replaced", async () => {
  const onChange = vi.fn();
  const { container, rerender } = render(<MarkdownEditorImpl value="ab" onChange={onChange} />);
  await waitForEditor(container.firstElementChild as HTMLElement);
  const view = editorViewFor(container.querySelector(".cm-content") as HTMLElement)!;

  rerender(<MarkdownEditorImpl value="" onChange={onChange} />);
  await act(async () => {});
  expect(view.state.doc.toString()).toBe("");

  rerender(<MarkdownEditorImpl value="draft" onChange={onChange} />);
  await act(async () => {});
  expect(view.state.doc.toString()).toBe("draft");
});
