// MIT-licensed project file (not derived from DeepTutor sources).
import { createRef, useState } from "react";
import userEvent from "@testing-library/user-event";
import { fireEvent, render, screen } from "@testing-library/react";
import { renderToString } from "react-dom/server";
import { afterAll, beforeAll, expect, it, vi } from "vitest";

import {
  ComposerInput,
  type ComposerInputHandle,
} from "@/components/chat/home/ComposerInput";
import {
  editorViewFor,
  composerSelection,
  composerText,
  waitForComposerEditor,
} from "./helpers/composer-editor";
import MarkdownEditorImpl from "@/components/editor/MarkdownEditorImpl";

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
  const textareaRef = createRef<HTMLElement>();
  const onSend = vi.fn();
  const onInputChange = vi.fn();
  function Harness() {
    const [input, setInput] = useState("");
    return (
      <>
        <ComposerInput
          ref={ref}
          textareaRef={textareaRef}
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
  render(<Harness />);
  return { ref, textareaRef, onSend, onInputChange };
}

it("server-renders a non-typable busy editor host before hydration", () => {
  const markup = renderToString(
    <MarkdownEditorImpl value="" onChange={vi.fn()} variant="composer" />,
  );
  expect(markup).toContain('aria-busy="true"');
  expect(markup).not.toContain("contenteditable");
  expect(markup).not.toContain('role="textbox"');
});

it("keeps every key typed immediately after opening the composer", async () => {
  const user = userEvent.setup();
  const { ref, textareaRef, onSend, onInputChange } = mountComposer();
  const editor = screen.getByRole("textbox");

  expect(editor).toHaveFocus();
  expect(textareaRef.current).toBe(editor);
  const keys = ["a", "b", "c", "d", "e", "f"];
  for (const [index, key] of keys.entries()) {
    await user.keyboard(key);
    expect(composerText(editor)).toBe(keys.slice(0, index + 1).join(""));
  }

  expect(ref.current?.getValue()).toBe("abcdef");
  expect(composerSelection(editor)?.head).toBe(6);
  expect(onInputChange).toHaveBeenLastCalledWith("abcdef");
  expect(screen.getByRole("button", { name: "Send" })).toBeEnabled();
  expect(screen.getAllByRole("textbox")).toHaveLength(1);

  await user.keyboard("{Enter}");
  expect(onSend).toHaveBeenCalledExactlyOnceWith("abcdef");
});

it("accepts an IME composition immediately after the composer mounts", async () => {
  const user = userEvent.setup();
  const { ref, textareaRef, onSend, onInputChange } = mountComposer();
  const editor = await waitForComposerEditor();
  expect(textareaRef.current).toBe(editor);
  await user.keyboard("ask ");

  fireEvent.compositionStart(editor);
  fireEvent.compositionUpdate(editor, { data: "汉字" });
  fireEvent.compositionEnd(editor, { data: "汉字" });
  const view = editorViewFor(editor);
  if (!view) throw new Error("Composer editor was not mounted");
  view.dispatch({
    changes: { from: 4, insert: "汉字" },
    selection: { anchor: 6 },
  });
  await user.keyboard("!");

  expect(composerText(editor)).toBe("ask 汉字!");
  expect(ref.current?.getValue()).toBe("ask 汉字!");
  expect(composerSelection(editor)?.head).toBe("ask 汉字!".length);
  expect(onInputChange).toHaveBeenLastCalledWith("ask 汉字!");
  expect(screen.getByRole("button", { name: "Send" })).toBeEnabled();
  expect(onSend).not.toHaveBeenCalled();
});
