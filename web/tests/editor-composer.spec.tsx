// MIT-licensed project file (not derived from DeepTutor sources).

import { createRef } from "react";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterAll, beforeAll, expect, it, vi } from "vitest";

import { ComposerInput } from "@/components/chat/home/ComposerInput";
import {
  composerText,
  editorViewFor,
  replaceComposerText,
  waitForComposerEditor,
} from "./helpers/composer-editor";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

const rangeRects = Object.getOwnPropertyDescriptor(
  Range.prototype,
  "getClientRects",
);
const rangeBounds = Object.getOwnPropertyDescriptor(
  Range.prototype,
  "getBoundingClientRect",
);
beforeAll(() => {
  // DOM-observer tests reach CodeMirror's measurement frame; jsdom has no
  // layout. Stub geometry only, leaving native input/MutationObserver intact.
  Object.defineProperties(Range.prototype, {
    getClientRects: { configurable: true, value: () => [] },
    getBoundingClientRect: { configurable: true, value: () => new DOMRect() },
  });
});
afterAll(() => {
  if (rangeRects)
    Object.defineProperty(Range.prototype, "getClientRects", rangeRects);
  else Reflect.deleteProperty(Range.prototype, "getClientRects");
  if (rangeBounds)
    Object.defineProperty(
      Range.prototype,
      "getBoundingClientRect",
      rangeBounds,
    );
  else Reflect.deleteProperty(Range.prototype, "getBoundingClientRect");
});

async function renderComposer() {
  const onSend = vi.fn();
  const onInputChange = vi.fn();
  render(
    <ComposerInput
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
  const input = await waitForComposerEditor();
  return {
    input,
    onSend,
    onInputChange,
  };
}

it("sends the editor document verbatim, without escaping or rewriting maths", async () => {
  const { input, onSend, onInputChange } = await renderComposer();
  const document =
    "行内 $x^2$；价格 $5 和 $10；字面量 \\$；全角 ￥ 不触发。";

  replaceComposerText(input, document);
  expect(onInputChange).toHaveBeenLastCalledWith(document);

  fireEvent.keyDown(input, { key: "Enter" });

  expect(onSend).toHaveBeenCalledExactlyOnceWith(document);
  expect(composerText(input)).toBe("");
});

it("leaves Shift+Enter to the editor so it becomes a newline", async () => {
  const { input, onSend, onInputChange } = await renderComposer();
  replaceComposerText(input, "first line");

  fireEvent.keyDown(input, {
    key: "Enter",
    shiftKey: true,
  });
  expect(onSend).not.toHaveBeenCalled();
  // CodeMirror's own keymap inserts the line; the composer only sees the
  // resulting document change.
  expect(composerText(input)).toBe("first line\n");
  expect(onInputChange).toHaveBeenLastCalledWith("first line\n");
});

it("does not send on Enter while an IME is composing", async () => {
  const { input, onSend } = await renderComposer();
  replaceComposerText(input, "中文");

  fireEvent.compositionStart(input);
  // jsdom has no real IME: mark the view as composing the way CodeMirror's
  // DOM observer does after the first composition change, then the Enter key
  // must reach the candidate window rather than the composer.
  (editorViewFor(input) as unknown as { inputState: { composing: number } })
    .inputState.composing = 1;
  fireEvent.keyDown(input, { key: "Enter" });
  expect(onSend).not.toHaveBeenCalled();
  expect(composerText(input)).toBe("中文");
  fireEvent.compositionEnd(input);

  // Some IMEs report only the legacy 229 key code; that must not send either.
  fireEvent.keyDown(input, { key: "Enter", keyCode: 229 });
  expect(onSend).not.toHaveBeenCalled();
});

it.each(["insertText", "insertFromComposition"])(
  "reads Chinese from the mounted editor after WebKit's final %s",
  async (inputType) => {
    const { input, onSend, onInputChange } = await renderComposer();
    // jsdom has no keyboard IME. Mutate the text node as the browser does,
    // then let CodeMirror's real DOM observer consume it (no setValue).
    const line = input.querySelector(".cm-line")!;
    fireEvent.compositionStart(input);
    await act(async () => {
      line.textContent = "hanzi";
      fireEvent.input(input, {
        inputType: "insertCompositionText",
        data: "hanzi",
        isComposing: true,
      });
    });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(onSend).not.toHaveBeenCalled();
    expect(onInputChange).not.toHaveBeenCalledWith("hanzi");
    await act(async () => {
      fireEvent.compositionEnd(input, { data: "汉字" });
      fireEvent.keyDown(input, { key: "Enter", isComposing: false });
      input.querySelector(".cm-line")!.textContent = "汉字";
      fireEvent.input(input, { inputType, data: "汉字" });
      await new Promise((resolve) => setTimeout(resolve, 30));
    });
    await waitFor(() => expect(composerText(input)).toBe("汉字"));
    expect(onInputChange).toHaveBeenLastCalledWith("汉字");
    expect(onSend).not.toHaveBeenCalled();
  },
);
