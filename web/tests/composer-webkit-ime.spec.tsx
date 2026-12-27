// MIT-licensed project file (not derived from DeepTutor sources).

import { createRef } from "react";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";

import type { ComposerInputHandle } from "@/components/chat/home/ComposerInput";
import { composerText, waitForComposerEditor } from "./helpers/composer-editor";

// The editor chunk is the one thing held back: it arrives when a test says so,
// and the composer's real loader takes it from there.
let editorArrived: () => void = () => undefined;
vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

let ComposerInput: typeof import("@/components/chat/home/ComposerInput").ComposerInput;

beforeEach(async () => {
  // The loader keeps the editor once it has it; each test starts before the chunk.
  vi.resetModules();
  const arrived = new Promise<void>((resolve) => {
    editorArrived = resolve;
  });
  vi.doMock("@/components/editor/MarkdownEditorImpl", async (importOriginal) => {
    await arrived;
    return importOriginal();
  });
  ({ ComposerInput } = await import("@/components/chat/home/ComposerInput"));
});

/** The editor chunk finishes downloading. */
async function editorArrives() {
  await act(async () => {
    editorArrived();
    await vi.dynamicImportSettled();
  });
}

function mountComposer() {
  const ref = createRef<ComposerInputHandle>();
  const onSend = vi.fn();
  const onInputChange = vi.fn();
  const props = {
    ref,
    textareaRef: createRef<HTMLElement>(),
    canSendEmpty: false,
    onSend,
    onInputChange,
    onPaste: vi.fn(),
    selectedCounts: {
      attachments: 0,
      knowledge: 0,
      chatHistory: 0,
      myAgents: 0,


      questionBank: 0,
      persona: 0,
    },
    knowledgeAvailable: false,
    personaAvailable: false,
    onSelectAttach: vi.fn(),

    onSelectHistoryPicker: vi.fn(),
    onSelectQuestionBankPicker: vi.fn(),
    onSelectPersonaPicker: vi.fn(),
  };
  const result = render(<ComposerInput {...props} />);
  return {
    ...result,
    ref,
    onSend,
    onInputChange,
    refresh: async () => {
      await editorArrives();
      result.rerender(<ComposerInput {...props} placeholder="Loaded" />);
    },
  };
}

it.each(["insertText", "insertFromComposition"])(
  "keeps the marked textarea mounted until WebKit's final %s, then hands Chinese to the editor",
  async (inputType) => {
    const { ref, refresh, onSend, onInputChange } = mountComposer();
    const textarea = screen.getByRole("textbox");
    textarea.focus();
    fireEvent.compositionStart(textarea);
    fireEvent.input(textarea, {
      target: { value: "hanzi" },
      inputType: "insertCompositionText",
      isComposing: true,
    });
    // The Enter that picks a candidate, while the text is still marked.
    fireEvent.keyDown(textarea, { key: "Enter", isComposing: true });
    expect(onSend).not.toHaveBeenCalled();

    // The chunk arrives while WebKit still owns the marked text.
    await refresh();
    fireEvent.compositionEnd(textarea, { data: "汉字" });
    // Safari's confirming Enter may also arrive after compositionend.
    fireEvent.keyDown(textarea, { key: "Enter", isComposing: false });
    fireEvent.input(textarea, { target: { value: "汉字" }, inputType });

    await waitFor(() => {
      expect(composerText(screen.getByRole("textbox"))).toBe("汉字");
      expect(document.activeElement).toBe(screen.getByRole("textbox"));
    });
    expect(ref.current?.getValue()).toBe("汉字");
    expect(onInputChange).not.toHaveBeenCalledWith("hanzi");
    expect(onInputChange).toHaveBeenLastCalledWith("汉字");
    expect(onSend).not.toHaveBeenCalled();
    fireEvent.keyDown(await waitForComposerEditor(), { key: "Enter" });
    expect(onSend).toHaveBeenCalledExactlyOnceWith("汉字");
  },
);

it("does not resize or publish a fallback textarea while marked text is active", async () => {
  const { onInputChange, ref } = mountComposer();
  const textarea = screen.getByRole("textbox") as HTMLTextAreaElement;
  fireEvent.compositionStart(textarea);
  const styleWrite = vi.spyOn(textarea.style, "height", "set");
  fireEvent.input(textarea, {
    target: { value: "hanzi" },
    inputType: "insertCompositionText",
    isComposing: true,
  });
  expect(styleWrite).not.toHaveBeenCalled();
  expect(onInputChange).not.toHaveBeenCalled();
  fireEvent.compositionEnd(textarea, { data: "汉字" });
  fireEvent.input(textarea, {
    target: { value: "汉字" },
    inputType: "insertFromComposition",
  });
  await waitFor(() => expect(ref.current?.getValue()).toBe("汉字"));
  expect(onInputChange).toHaveBeenLastCalledWith("汉字");
  expect(styleWrite).toHaveBeenCalled();
});

it("forces a textarea resize after composition cancellation without a value change", async () => {
  mountComposer();
  const textarea = screen.getByRole("textbox") as HTMLTextAreaElement;
  fireEvent.compositionStart(textarea);
  const styleWrite = vi.spyOn(textarea.style, "height", "set");
  fireEvent.blur(textarea);

  await waitFor(() => expect(styleWrite).toHaveBeenCalled());
});

it("defers imperative value, selection and focus writes until the fallback commits", async () => {
  const { ref } = mountComposer();
  const textarea = screen.getByRole("textbox") as HTMLTextAreaElement;
  fireEvent.compositionStart(textarea);
  fireEvent.input(textarea, {
    target: { value: "hanzi" },
    inputType: "insertCompositionText",
    isComposing: true,
  });
  const focus = vi.spyOn(textarea, "focus");
  const selection = vi.spyOn(textarea, "setSelectionRange");
  act(() => {
    ref.current?.setValue("prefill");
  });
  await act(async () => {
    await new Promise((resolve) => requestAnimationFrame(resolve));
  });
  expect(textarea.value).toBe("hanzi");
  expect(focus).not.toHaveBeenCalled();
  expect(selection).not.toHaveBeenCalled();
  fireEvent.compositionEnd(textarea);
  fireEvent.input(textarea, {
    target: { value: "汉字" },
    inputType: "insertText",
  });
  await waitFor(() => expect(textarea.value).toBe("prefill"));
});

it("resets a composition that loses focus before WebKit sends compositionend", async () => {
  const { ref, onInputChange, onSend } = mountComposer();
  const textarea = screen.getByRole("textbox") as HTMLTextAreaElement;
  fireEvent.compositionStart(textarea);
  fireEvent.input(textarea, {
    target: { value: "hanzi" },
    inputType: "insertCompositionText",
    isComposing: true,
  });
  fireEvent.focusOut(textarea);
  fireEvent.input(textarea, {
    target: { value: "汉字" },
    inputType: "insertText",
  });

  await waitFor(() => expect(ref.current?.getValue()).toBe("汉字"));
  expect(onInputChange).toHaveBeenLastCalledWith("汉字");
  fireEvent.keyDown(textarea, { key: "Enter" });
  expect(onSend).toHaveBeenCalledExactlyOnceWith("汉字");
});

it("keeps a paused composition guarded past five seconds and commits final Chinese input", async () => {
  vi.useFakeTimers();
  try {
    const { ref, refresh, onInputChange, onSend } = mountComposer();
    const textarea = screen.getByRole("textbox") as HTMLTextAreaElement;
    fireEvent.compositionStart(textarea);
    fireEvent.input(textarea, {
      target: { value: "hanzi" },
      inputType: "insertCompositionText",
      isComposing: true,
    });
    await refresh();
    act(() => {
      vi.advanceTimersByTime(5001);
    });

    expect(ref.current?.getValue()).toBe("");
    expect(onInputChange).not.toHaveBeenCalled();
    expect(screen.getByRole("textbox")).toBe(textarea);
    expect(textarea.value).toBe("hanzi");
    fireEvent.keyDown(textarea, { key: "Enter", isComposing: true });
    expect(onSend).not.toHaveBeenCalled();
    fireEvent.compositionEnd(textarea, { data: "汉字" });
    act(() => {
      vi.runOnlyPendingTimers();
    });
    expect(screen.getByRole("textbox")).toBe(textarea);
    expect(onInputChange).not.toHaveBeenCalled();
    fireEvent.input(textarea, {
      target: { value: "汉字" },
      inputType: "insertText",
      isComposing: false,
    });
    act(() => {
      vi.runOnlyPendingTimers();
    });
    expect(ref.current?.getValue()).toBe("汉字");
    expect(onInputChange).toHaveBeenLastCalledWith("汉字");
    fireEvent.keyDown(screen.getByRole("textbox"), { key: "Enter" });
    expect(onSend).toHaveBeenCalledExactlyOnceWith("汉字");
  } finally {
    vi.useRealTimers();
  }
});

it("recovers a lost compositionend from the next non-composing keydown", async () => {
  const { ref, onInputChange, onSend } = mountComposer();
  const textarea = screen.getByRole("textbox") as HTMLTextAreaElement;
  fireEvent.compositionStart(textarea);
  fireEvent.input(textarea, {
    target: { value: "汉字" },
    inputType: "insertCompositionText",
    isComposing: true,
  });
  fireEvent.keyDown(textarea, { key: "a", isComposing: false });

  await waitFor(() => expect(ref.current?.getValue()).toBe("汉字"));
  expect(onInputChange).toHaveBeenLastCalledWith("汉字");
  fireEvent.keyDown(textarea, { key: "Enter", isComposing: false });
  expect(onSend).toHaveBeenCalledExactlyOnceWith("汉字");
});

it.each(["keyCode", "which"])(
  "ignores a non-composing keydown with %s 229 while fallback composition is live",
  async (imeKeyCode) => {
    vi.useFakeTimers();
    try {
      const { ref, refresh, onInputChange } = mountComposer();
      const textarea = screen.getByRole("textbox");
      const queuedAction = vi.fn();
      fireEvent.compositionStart(textarea);
      fireEvent.input(textarea, {
        target: { value: "hanzi" },
        inputType: "insertCompositionText",
        isComposing: true,
      });
      ref.current?.runAfterComposition(queuedAction);
      await refresh();
      fireEvent.keyDown(textarea, {
        key: "Enter",
        isComposing: false,
        [imeKeyCode]: 229,
      });
      act(() => vi.runOnlyPendingTimers());
      expect(screen.getByRole("textbox")).toBe(textarea);
      expect(onInputChange).not.toHaveBeenCalled();
      expect(queuedAction).not.toHaveBeenCalled();

      fireEvent.compositionEnd(textarea);
      fireEvent.input(textarea, {
        target: { value: "汉字" },
        inputType: "insertFromComposition",
        isComposing: false,
      });
      act(() => vi.runOnlyPendingTimers());
      expect(ref.current?.getValue()).toBe("汉字");
      expect(queuedAction).toHaveBeenCalledOnce();
    } finally {
      vi.useRealTimers();
    }
  },
);

it("does not restore focus when the fallback lost focus before the lazy swap", async () => {
  const { refresh } = mountComposer();
  const textarea = screen.getByRole("textbox") as HTMLTextAreaElement;
  textarea.focus();
  fireEvent.compositionStart(textarea);
  await refresh();
  await act(async () => {
    textarea.blur();
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
  expect(document.activeElement).toBe(document.body);
  const editor = await waitForComposerEditor();
  expect(document.activeElement).not.toBe(editor);
});

it("keeps the composition guard while a candidate is paused", () => {
  vi.useFakeTimers();
  try {
    const { onInputChange } = mountComposer();
    const textarea = screen.getByRole("textbox");
    fireEvent.compositionStart(textarea);
    act(() => vi.advanceTimersByTime(4000));
    fireEvent.compositionUpdate(textarea, { data: "hanzi" });
    fireEvent.input(textarea, {
      target: { value: "hanzi" },
      inputType: "insertCompositionText",
      isComposing: true,
    });
    act(() => vi.advanceTimersByTime(4000));
    expect(onInputChange).not.toHaveBeenCalled();
  } finally {
    vi.useRealTimers();
  }
});

it("runs click-triggered send actions after the composition commits", async () => {
  vi.useFakeTimers();
  try {
    const { ref, onSend } = mountComposer();
    const textarea = screen.getByRole("textbox") as HTMLTextAreaElement;
    fireEvent.compositionStart(textarea);
    fireEvent.input(textarea, {
      target: { value: "hanzi" },
      inputType: "insertCompositionText",
      isComposing: true,
    });

    act(() => {
      ref.current?.runAfterComposition(() => {
        onSend(ref.current?.getValue() ?? "");
      });
    });
    expect(onSend).not.toHaveBeenCalled();
    act(() => {
      vi.advanceTimersByTime(5001);
    });
    expect(onSend).not.toHaveBeenCalled();

    fireEvent.compositionEnd(textarea);
    fireEvent.input(textarea, {
      target: { value: "汉字" },
      inputType: "insertFromComposition",
      isComposing: false,
    });
    act(() => {
      vi.runOnlyPendingTimers();
    });
    expect(onSend).toHaveBeenCalledExactlyOnceWith("汉字");
  } finally {
    vi.useRealTimers();
  }
});
