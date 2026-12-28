// Modified by the Gradus project, 2026.
import { createRef, type ComponentProps } from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterAll, afterEach, beforeAll, beforeEach, expect, it, vi } from "vitest";
import { MessageSquare } from "lucide-react";

import { ComposerDraftStore } from "@/lib/editor/composerDraft";
import { updateRecoveryPrincipal } from "@/core/account/recovery-principal";

import ChatComposer from "@/components/chat/home/ChatComposer";
import {
  composerText,
  replaceComposerText,
  waitForComposerEditor,
} from "./helpers/composer-editor";
import { draftsSettled, installDraftStore, leaveDraftStore } from "./helpers/draft-store";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));
// Drafts go to the real store, over a stand-in browser database.
/** Who the server says is signed in. */
let account = "u1";
beforeEach(() => {
  account = "u1";
  installDraftStore({ user: () => account });
});
afterEach(async () => {
  await leaveDraftStore();
  vi.unstubAllGlobals();
});

const originalRangeRects = Object.getOwnPropertyDescriptor(
  Range.prototype,
  "getClientRects",
);
const originalRangeBounds = Object.getOwnPropertyDescriptor(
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
  if (originalRangeRects)
    Object.defineProperty(Range.prototype, "getClientRects", originalRangeRects);
  else Reflect.deleteProperty(Range.prototype, "getClientRects");
  if (originalRangeBounds)
    Object.defineProperty(
      Range.prototype,
      "getBoundingClientRect",
      originalRangeBounds,
    );
  else Reflect.deleteProperty(Range.prototype, "getBoundingClientRect");
});

async function composer(overrides: Partial<ComponentProps<typeof ChatComposer>> = {}) {
  const onSend = vi.fn();
  const onRequestConfigConfirm = vi.fn();
  const onCancelStreaming = vi.fn();
  const noop = () => undefined;
  const props: ComponentProps<typeof ChatComposer> = {
    composerRef: createRef(), capMenuRef: createRef(), capBtnRef: createRef(),
    spaceMenuRef: createRef(), spaceBtnRef: createRef(), dragCounter: { current: 0 },
    dragging: false, capMenuOpen: false, spaceMenuOpen: false, hasMessages: true,
    attachments: [], attachmentError: null,
    activeCap: { value: "", label: "Chat", description: "Chat", icon: MessageSquare,
      allowedTools: [] },
    knowledgeBases: [], llmOptions: [], activeLLMDefault: null, llmSelection: null,
    llmOptionsLoading: false, llmOptionsError: false,
    selectedPersona: null, selectedKnowledgeBases: [],
    selectedHistorySessions: [], selectedAgentSessions: [], selectedQuestionEntries: [],
    isStreaming: false, capabilityNeedsConfig: false,
    capabilityConfigConfirmed: false, onRequestConfigConfirm, capabilities: [],
    onSetCapMenuOpen: noop, onSetSpaceMenuOpen: noop, onToggleKB: noop, onSelectLLM: noop,
    onSelectHistoryPicker: noop, onSelectAgentsPicker: noop, onSelectQuestionBankPicker: noop,
    onSelectPersonaPicker: noop, onClearPersona: noop,
    onSend, onRemoveAttachment: noop, onRemoveHistory: noop, onRemoveAgent: noop,
    onRemoveQuestion: noop, onDragEnter: noop, onDragLeave: noop, onDragOver: noop,
    onDrop: noop, onPaste: noop, onAddFiles: noop, onRestoreAttachments: noop, onSelectCapability: noop,
    onCancelStreaming,
    ...overrides,
  };
  const view = render(<ChatComposer {...props} />);
  const input = await waitForComposerEditor();
  // The box starts from the stored draft; type once it has been read.
  await draftsSettled();
  replaceComposerText(input, "Explain limits");
  return {
    input,
    onSend,
    onRequestConfigConfirm,
    onCancelStreaming,
    rerender: (patch: Partial<ComponentProps<typeof ChatComposer>>) =>
      view.rerender(<ChatComposer {...props} {...patch} />),
  };
}

it("opens the required configuration on Enter and preserves the unsent draft", async () => {
  const { input, onSend, onRequestConfigConfirm } = await composer({ capabilityNeedsConfig: true });
  fireEvent.keyDown(input, { key: "Enter" });
  await waitFor(() => expect(onRequestConfigConfirm).toHaveBeenCalledOnce());
  expect(onSend).not.toHaveBeenCalled();
  expect(composerText(input)).toBe("Explain limits");
});

it("sends an answer with Enter while the streaming turn awaits the user", async () => {
  const { input, onSend } = await composer({ isStreaming: true, awaitingUserReply: true });
  fireEvent.keyDown(input, { key: "Enter" });
  expect(onSend).toHaveBeenCalledExactlyOnceWith("Explain limits");
  expect(composerText(input)).toBe("");
});

it("preserves text while an ordinary turn is streaming", async () => {
  const { input, onSend } = await composer({ isStreaming: true });
  fireEvent.keyDown(input, { key: "Enter" });
  expect(onSend).not.toHaveBeenCalled();
  expect(composerText(input)).toBe("Explain limits");
});

it("sends confirmed configuration and keeps Shift Enter available", async () => {
  const { input, onSend } = await composer({ capabilityNeedsConfig: true, capabilityConfigConfirmed: true });
  fireEvent.keyDown(input, { key: "Enter", shiftKey: true });
  expect(onSend).not.toHaveBeenCalled();
  fireEvent.keyDown(input, { key: "Enter" });
  expect(onSend).toHaveBeenCalledExactlyOnceWith("Explain limits");
});

it("queues a send-button click until WebKit's final input is committed", async () => {
  const { input, onSend } = await composer();
  const line = input.querySelector(".cm-line")!;

  fireEvent.compositionStart(input);
  line.textContent = "hanzi";
  fireEvent.input(input, {
    inputType: "insertCompositionText",
    data: "hanzi",
    isComposing: true,
  });
  fireEvent.compositionEnd(input, { data: "汉字" });
  line.textContent = "汉字";
  fireEvent.input(input, {
    inputType: "insertFromComposition",
    data: "汉字",
  });
  fireEvent.click(screen.getByRole("button", { name: "Send" }));

  expect(onSend).not.toHaveBeenCalled();
  await waitFor(() => expect(onSend).toHaveBeenCalledExactlyOnceWith("汉字"));
});

it("rechecks streaming admission when a queued click finally flushes", async () => {
  const { input, onSend, onCancelStreaming, rerender } = await composer();
  const line = input.querySelector(".cm-line")!;

  fireEvent.compositionStart(input);
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
  rerender({ isStreaming: true });
  line.textContent = "汉字";
  fireEvent.input(input, {
    inputType: "insertFromComposition",
    data: "汉字",
    isComposing: false,
  });

  await waitFor(() => expect(onCancelStreaming).toHaveBeenCalledOnce());
  expect(onSend).not.toHaveBeenCalled();
});

it("keeps a Send-button click queued through a paused CodeMirror composition", async () => {
  const { input, onSend } = await composer();
  vi.useFakeTimers();
  try {
    fireEvent.compositionStart(input);
    act(() => vi.advanceTimersByTime(5001));
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    act(() => vi.advanceTimersByTime(5001));
    expect(onSend).not.toHaveBeenCalled();

    await act(async () => {
      fireEvent.compositionEnd(input, { data: "汉字" });
      input.querySelector(".cm-line")!.textContent = "汉字";
      fireEvent.input(input, {
        inputType: "insertFromComposition",
        data: "汉字",
        isComposing: false,
      });
    });
    act(() => vi.runOnlyPendingTimers());
    expect(onSend).toHaveBeenCalledExactlyOnceWith("汉字");
  } finally {
    vi.useRealTimers();
  }
});

it("surfaces configuration required at queued-send flush time", async () => {
  const { input, onSend, onRequestConfigConfirm, rerender } = await composer();
  fireEvent.compositionStart(input);
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
  rerender({ capabilityNeedsConfig: true });
  fireEvent.input(input, {
    inputType: "insertFromComposition",
    data: "汉字",
    isComposing: false,
  });

  await waitFor(() =>
    expect(onRequestConfigConfirm).toHaveBeenCalledOnce(),
  );
  expect(onSend).not.toHaveBeenCalled();
});

it("deduplicates queued sends and drops a trimmed-empty final value", async () => {
  const first = await composer();
  const line = first.input.querySelector(".cm-line")!;
  fireEvent.compositionStart(first.input);
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
  line.textContent = "汉字";
  fireEvent.input(first.input, {
    inputType: "insertFromComposition",
    data: "汉字",
    isComposing: false,
  });
  await waitFor(() => expect(first.onSend).toHaveBeenCalledExactlyOnceWith("汉字"));

  const second = await composer();
  const emptyLine = second.input.querySelector(".cm-line")!;
  fireEvent.compositionStart(second.input);
  const sendButtons = screen.getAllByRole("button", { name: "Send" });
  fireEvent.click(sendButtons[sendButtons.length - 1]);
  emptyLine.textContent = "   ";
  fireEvent.input(second.input, {
    inputType: "insertFromComposition",
    data: "   ",
    isComposing: false,
  });
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 30));
  });
  expect(composerText(second.input)).toBe("   ");
  expect(second.onSend).not.toHaveBeenCalled();
});

it("sends a waiting message by itself once an added photo is ready", async () => {
  const { input, onSend, rerender } = await composer({ preparingAttachments: true });
  fireEvent.keyDown(input, { key: "Enter" });
  await screen.findByText("Files are uploading. The message is sent when they are done.");
  expect(onSend).not.toHaveBeenCalled();
  expect(composerText(input)).toBe("Explain limits");

  rerender({ preparingAttachments: false });
  await waitFor(() => expect(onSend).toHaveBeenCalledExactlyOnceWith("Explain limits"));
});

it("does not send a waiting message in a conversation opened meanwhile", async () => {
  const { input, onSend, rerender } = await composer({ preparingAttachments: true });
  fireEvent.keyDown(input, { key: "Enter" });
  await screen.findByRole("status");
  rerender({ preparingAttachments: false, conversationEpoch: 1 });
  expect(screen.queryByRole("status")).toBeNull();
  expect(onSend).not.toHaveBeenCalled();
});

it("sends in a running turn where messages queue", async () => {
  const { input, onSend } = await composer({ isStreaming: true, queueWhileStreaming: true });
  fireEvent.keyDown(input, { key: "Enter" });
  expect(onSend).toHaveBeenCalledExactlyOnceWith("Explain limits");
});

const pause = (ms = 30) =>
  act(async () => void (await new Promise((resolve) => setTimeout(resolve, ms))));

it.each([true, false])(
  "keeps a waiting message when the tutor asks something meanwhile (still open: %s)",
  async (awaitingUserReply) => {
    const running = { isStreaming: true, queueWhileStreaming: true };
    const { input, onSend, rerender } = await composer({ ...running, preparingAttachments: true });
    fireEvent.keyDown(input, { key: "Enter" });
    await screen.findByRole("status");
    rerender({ ...running, preparingAttachments: true, awaitingUserReply: true });
    expect(screen.queryByRole("status")).toBeNull();
    rerender({ ...running, preparingAttachments: true, awaitingUserReply });
    rerender({ ...running, preparingAttachments: false, awaitingUserReply });
    await pause();
    expect(onSend).not.toHaveBeenCalled();
    expect(composerText(input)).toBe("Explain limits");
  },
);

it.each([0, -1])("does not take a double click on Send for a change of mind (%s)", async (which) => {
  const { onSend, rerender } = await composer({ preparingAttachments: true });
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
  await screen.findByRole("status");
  fireEvent.click(screen.getAllByRole("button", { name: "Don't send yet" }).at(which)!);
  rerender({ preparingAttachments: false });
  await waitFor(() => expect(onSend).toHaveBeenCalledExactlyOnceWith("Explain limits"));
});

it("does not stop the answer with the second click of a double click", async () => {
  const { input, onSend, onCancelStreaming, rerender } = await composer();
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
  await waitFor(() => expect(onSend).toHaveBeenCalledOnce());
  rerender({ isStreaming: true });
  const stop = input.ownerDocument.querySelector<HTMLElement>("button[data-state='streaming']")
    ?? screen.getByRole("button", { name: /stop/i });
  fireEvent.click(stop);
  await pause();
  expect(onCancelStreaming).not.toHaveBeenCalled();
  await pause(500);
  fireEvent.click(stop);
  await waitFor(() => expect(onCancelStreaming).toHaveBeenCalledOnce());
});

it("can still take a waiting message back a moment later", async () => {
  const { onSend, rerender } = await composer({ preparingAttachments: true });
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
  await screen.findByRole("status");
  await pause(520);
  fireEvent.click(screen.getAllByRole("button", { name: "Don't send yet" })[0]);
  rerender({ preparingAttachments: false });
  await pause();
  expect(onSend).not.toHaveBeenCalled();
});

it("shows the next account nothing of what the previous one had in the box", async () => {
  const signIn = (user_id: string) => {
    account = user_id;
    updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id });
  };
  const store = new ComposerDraftStore();
  signIn("y");
  store.write("", { text: "draft of Y", selection: null });
  signIn("x");
  const { input } = await composer({ draftSessionId: "" });
  replaceComposerText(input, "secret of X");
  await act(async () => updateRecoveryPrincipal(null));
  await act(async () => signIn("y"));
  await waitFor(async () => expect(composerText(await waitForComposerEditor())).toBe("draft of Y"));
  await pause(450);
  expect(store.read("")?.text).toBe("draft of Y");
  expect(store.read("", "user:x")?.text).toBe("secret of X");
  await act(async () => updateRecoveryPrincipal(null));
});
