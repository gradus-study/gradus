// MIT-licensed project file (not derived from DeepTutor sources).
import { createRef } from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterAll, beforeAll, expect, it, vi } from "vitest";

import {
  ComposerInput,
  type ComposerInputHandle,
} from "@/components/chat/home/ComposerInput";
import {
  composerText,
  editorViewFor,
  waitForComposerEditor,
} from "./helpers/composer-editor";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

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
  else Reflect.deleteProperty(Range.prototype, "getClientRects");
  if (rangeBounds) Object.defineProperty(Range.prototype, "getBoundingClientRect", rangeBounds);
  else Reflect.deleteProperty(Range.prototype, "getBoundingClientRect");
});

function mountComposer() {
  const ref = createRef<ComposerInputHandle>();
  const onSend = vi.fn();
  const onInputChange = vi.fn();
  render(
    <ComposerInput
      ref={ref}
      textareaRef={createRef<HTMLElement>()}
      canSendEmpty={false}
      onSend={onSend}
      onInputChange={onInputChange}
      onPaste={vi.fn()}
      selectedCounts={{
        attachments: 0,
        knowledge: 0,
        chatHistory: 0,
        myAgents: 0,
        questionBank: 0,
        persona: 0,
      }}
      knowledgeAvailable={false}
      personaAvailable={false}
      onSelectAttach={vi.fn()}
      onSelectHistoryPicker={vi.fn()}
      onSelectQuestionBankPicker={vi.fn()}
      onSelectPersonaPicker={vi.fn()}
    />,
  );
  return { ref, onSend, onInputChange };
}

it("does not send marked WebKit composition text and submits its committed value", async () => {
  const { ref, onSend, onInputChange } = mountComposer();
  const editor = await waitForComposerEditor();
  vi.useFakeTimers();
  try {
  const view = editorViewFor(editor);
  if (!view) throw new Error("Composer editor was not mounted");

  fireEvent.compositionStart(editor);
  fireEvent.compositionUpdate(editor, { data: "hanzi" });
  fireEvent.keyDown(editor, { key: "Enter", isComposing: true });
  expect(onSend).not.toHaveBeenCalled();
  expect(onInputChange).not.toHaveBeenCalled();

  fireEvent.compositionEnd(editor, { data: "汉字" });
  fireEvent.keyDown(editor, { key: "Enter", isComposing: false });
  act(() => vi.runOnlyPendingTimers());
  act(() => {
    view.dispatch({
      changes: { from: 0, to: view.state.doc.length, insert: "汉字" },
      selection: { anchor: 2 },
    });
  });
  expect(composerText(editor)).toBe("汉字");
  expect(onInputChange).toHaveBeenLastCalledWith("汉字");
  fireEvent.keyDown(editor, { key: "Enter", isComposing: false });
  expect(onSend).toHaveBeenCalledExactlyOnceWith("汉字");
  expect(ref.current?.getValue()).toBe("");
  } finally {
    vi.useRealTimers();
  }
});

it("holds actions queued during a paused composition until the composition commits", async () => {
  const { ref, onSend, onInputChange } = mountComposer();
  const editor = await waitForComposerEditor();
  vi.useFakeTimers();
  try {
    const view = editorViewFor(editor);
    if (!view) throw new Error("Composer editor was not mounted");
    const queued = vi.fn();

    fireEvent.compositionStart(editor);
    fireEvent.compositionUpdate(editor, { data: "hanzi" });
    act(() => {
      ref.current?.runAfterComposition(queued);
      vi.advanceTimersByTime(5001);
    });
    expect(queued).not.toHaveBeenCalled();
    expect(onInputChange).not.toHaveBeenCalled();
    expect(onSend).not.toHaveBeenCalled();

    fireEvent.compositionEnd(editor, { data: "汉字" });
    fireEvent.keyDown(editor, { key: "Enter", isComposing: false });
    act(() => {
      vi.runOnlyPendingTimers();
      view.dispatch({
        changes: { from: 0, to: view.state.doc.length, insert: "汉字" },
        selection: { anchor: 2 },
      });
    });
    expect(composerText(editor)).toBe("汉字");
    expect(onInputChange).toHaveBeenLastCalledWith("汉字");
    expect(queued).toHaveBeenCalledOnce();
  } finally {
    vi.useRealTimers();
  }
});
