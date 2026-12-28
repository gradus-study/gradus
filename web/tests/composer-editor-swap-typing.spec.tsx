// MIT-licensed project file (not derived from DeepTutor sources).

import { createRef, useState } from "react";
import userEvent from "@testing-library/user-event";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterAll, beforeAll, beforeEach, expect, it, vi } from "vitest";

import type { ComposerInputHandle } from "@/components/chat/home/ComposerInput";
import {
  composerText,
  composerSelection,
  waitForComposerEditor,
} from "./helpers/composer-editor";

let releaseEditor: () => void = () => undefined;
let ComposerInput: typeof import("@/components/chat/home/ComposerInput").ComposerInput;
const rangeRects = Object.getOwnPropertyDescriptor(
  Range.prototype,
  "getClientRects",
);
const rangeBounds = Object.getOwnPropertyDescriptor(
  Range.prototype,
  "getBoundingClientRect",
);

beforeAll(() => {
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
    Object.defineProperty(Range.prototype, "getBoundingClientRect", rangeBounds);
  else Reflect.deleteProperty(Range.prototype, "getBoundingClientRect");
});

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

beforeEach(async () => {
  vi.resetModules();
  const editorModule = new Promise<void>((resolve) => {
    releaseEditor = resolve;
  });
  vi.doMock("@/components/editor/MarkdownEditorImpl", async (importOriginal) => {
    await editorModule;
    return importOriginal();
  });
  ({ ComposerInput } = await import("@/components/chat/home/ComposerInput"));
});

function mountComposer() {
  const ref = createRef<ComposerInputHandle>();
  const onSend = vi.fn();
  const onInputChange = vi.fn();
  function Harness() {
    const [input, setInput] = useState("");
    return (
      <>
        <ComposerInput
          ref={ref}
          textareaRef={createRef<HTMLElement>()}
          autoFocus
          canSendEmpty={false}
          onSend={onSend}
          onInputChange={(value) => {
            setInput(value);
            onInputChange(value);
          }}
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
        />
        <button type="button" disabled={!input.trim()} onClick={() => onSend(input)}>
          Send
        </button>
      </>
    );
  }
  return { ...render(<Harness />), ref, onSend, onInputChange };
}

it("preserves every typed character across the fallback-to-editor swap", async () => {
  const user = userEvent.setup();
  const { ref, onSend, onInputChange } = mountComposer();

  const fallback = screen.getByRole("textbox") as HTMLTextAreaElement;
  expect(fallback).toBeInstanceOf(HTMLTextAreaElement);
  await user.type(fallback, "ab");
  expect(fallback.value).toBe("ab");
  expect(ref.current?.getValue()).toBe("ab");
  expect(screen.getByRole("button", { name: "Send" })).toBeEnabled();

  fallback.focus();
  expect(document.activeElement).toBe(fallback);
  expect(fallback.selectionStart).toBe(2);

  // user-event already wraps each key in act; wrapping it again in an outer act
  // makes React warn that the environment does not support act when the editor
  // finishes loading in the middle of the keys.
  releaseEditor();
  await user.keyboard("cd");
  await waitForComposerEditor();
  await user.keyboard("ef");

  const editor = screen.getByRole("textbox");
  await waitFor(() => {
    expect(composerText(editor)).toBe("abcdef");
    expect(ref.current?.getValue()).toBe("abcdef");
  });
  expect(onInputChange).toHaveBeenLastCalledWith("abcdef");
  expect(screen.getByRole("button", { name: "Send" })).toBeEnabled();
  expect(document.activeElement).toBe(editor);
  expect(composerSelection(editor)?.head).toBe(6);

  fireEvent.keyDown(editor, { key: "Enter" });
  expect(onSend).toHaveBeenCalledExactlyOnceWith("abcdef");
});

it("keeps the fallback through an active IME composition at the swap moment", async () => {
  const user = userEvent.setup();
  const { ref, onSend, onInputChange } = mountComposer();

  const fallback = screen.getByRole("textbox") as HTMLTextAreaElement;
  await user.type(fallback, "ask ");
  fireEvent.compositionStart(fallback);
  fireEvent.input(fallback, {
    target: { value: "ask hanzi" },
    inputType: "insertCompositionText",
    isComposing: true,
  });

  await act(async () => {
    releaseEditor();
    await vi.dynamicImportSettled();
  });
  expect(screen.getByRole("textbox")).toBe(fallback);
  expect(fallback.value).toBe("ask hanzi");
  expect(ref.current?.getValue()).toBe("ask ");

  fireEvent.compositionEnd(fallback, { data: "汉字" });
  fireEvent.input(fallback, {
    target: { value: "ask 汉字" },
    inputType: "insertFromComposition",
  });
  await waitForComposerEditor();
  await user.keyboard("!");

  const editor = screen.getByRole("textbox");
  await waitFor(() => {
    expect(composerText(editor)).toBe("ask 汉字!");
    expect(ref.current?.getValue()).toBe("ask 汉字!");
  });
  expect(onInputChange).toHaveBeenLastCalledWith("ask 汉字!");
  expect(screen.getByRole("button", { name: "Send" })).toBeEnabled();
  expect(onSend).not.toHaveBeenCalled();
});
