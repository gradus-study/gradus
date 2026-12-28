// MIT-licensed project file (not derived from DeepTutor sources).

import { createRef, useEffect, useState } from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ComposerInput } from "@/components/chat/home/ComposerInput";
import {
  ComposerDraftStore,
  composerDraftStorageKey as accountStorageKey,
} from "@/lib/editor/composerDraft";
import { useComposerDraft } from "@/lib/editor/useComposerDraft";
import { updateRecoveryPrincipal } from "@/core/account/recovery-principal";
import {
  composerText,
  replaceComposerText,
  waitForComposerEditor,
  waitForEditor,
} from "./helpers/composer-editor";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

const signIn = (user: string | null) =>
  updateRecoveryPrincipal(user ? { enabled: true, authenticated: true, user_id: user } : null);
const composerDraftStorageKey = (id: string | null) => accountStorageKey(id)!;
beforeEach(() => signIn("x"));
afterEach(() => vi.useRealTimers());

function renderComposer(sessionId?: string, onSend = vi.fn()) {
  const view = render(
    <ComposerInput
      textareaRef={createRef<HTMLElement>()}
      canSendEmpty={false}
      onSend={onSend}
      onInputChange={vi.fn()}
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
      draftSessionId={sessionId}
    />,
  );
  return { ...view, onSend };
}

async function readyComposer() {
  return waitForComposerEditor();
}

it("saves a conversation draft and restores it after a remount", async () => {
  const first = renderComposer("session-a");
  const input = await readyComposer();
  replaceComposerText(input, "draft for A");

  first.unmount();
  await act(async () => {});
  expect(window.localStorage.getItem(composerDraftStorageKey("session-a"))).toContain(
    "draft for A",
  );

  renderComposer("session-a");
  const restored = await readyComposer();
  await waitFor(() => expect(composerText(restored)).toBe("draft for A"));
});

it("replaces the document when switching conversations", async () => {
  const { rerender } = renderComposer("session-a");
  const input = await readyComposer();
  replaceComposerText(input, "draft for A");
  await act(async () => {});

  const onSend = vi.fn();
  rerender(
    <ComposerInput
      textareaRef={createRef<HTMLElement>()}
      canSendEmpty={false}
      onSend={onSend}
      onInputChange={vi.fn()}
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
      draftSessionId="session-b"
    />,
  );
  await waitFor(() => expect(composerText(screen.getByRole("textbox"))).toBe(""));
});

it("clears the conversation draft after sending", async () => {
  const { onSend } = renderComposer("session-send");
  const input = await readyComposer();
  replaceComposerText(input, "send me");

  fireEvent.keyDown(input, { key: "Enter" });

  expect(onSend).toHaveBeenCalledWith("send me");
  expect(window.localStorage.getItem(composerDraftStorageKey("session-send"))).toBeNull();
});

it("keeps composing and sending when localStorage throws", async () => {
  const getItem = vi.spyOn(window.localStorage, "getItem").mockImplementation(() => {
    throw new Error("storage disabled");
  });
  const setItem = vi.spyOn(window.localStorage, "setItem").mockImplementation(() => {
    throw new Error("storage disabled");
  });
  const removeItem = vi.spyOn(window.localStorage, "removeItem").mockImplementation(() => {
    throw new Error("storage disabled");
  });
  try {
    const { onSend } = renderComposer("session-throwing");
    const input = await readyComposer();
    replaceComposerText(input, "still works");
    fireEvent.keyDown(input, { key: "Enter" });
    expect(onSend).toHaveBeenCalledWith("still works");
  } finally {
    getItem.mockRestore();
    setItem.mockRestore();
    removeItem.mockRestore();
  }
});

it("leaves stored drafts alone on a surface without a conversation", async () => {
  const key = composerDraftStorageKey(null);
  window.localStorage.setItem(key, JSON.stringify({ text: "other tab", updatedAt: 1 }));
  const { onSend } = renderComposer(undefined);
  const input = await readyComposer();
  replaceComposerText(input, "temporary question");

  fireEvent.keyDown(input, { key: "Enter" });

  expect(onSend).toHaveBeenCalledWith("temporary question");
  expect(window.localStorage.getItem(key)).toContain("other tab");
});

it("keeps the last keystrokes when the page goes away before the delayed save", async () => {
  renderComposer("session-leaving");
  replaceComposerText(await readyComposer(), "typed just now");
  window.dispatchEvent(new Event("pagehide"));
  expect(window.localStorage.getItem(composerDraftStorageKey("session-leaving"))).toContain(
    "typed just now",
  );
});

it("leaves the stored draft to other tabs when nothing here is unsaved", async () => {
  const key = composerDraftStorageKey("session-shared");
  renderComposer("session-shared");
  await readyComposer();
  vi.useFakeTimers();
  await act(async () => {
    await vi.advanceTimersByTimeAsync(400);
  });
  window.localStorage.setItem(key, "typed in another tab");
  window.dispatchEvent(new Event("pagehide"));
  expect(window.localStorage.getItem(key)).toBe("typed in another tab");
});

describe("a draft that several tabs share", () => {
  const store = new ComposerDraftStore();
  beforeEach(() => vi.useFakeTimers());
  const wait = (ms: number) => act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
  let clear: () => void;
  function Draft({ id, text, caret = 0 }: { id: string; text: string; caret?: number }) {
    const [selection, setSelection] = useState({ anchor: caret, head: caret });
    if (selection.anchor !== caret) setSelection({ anchor: caret, head: caret });
    const { clearDraft } = useComposerDraft({ sessionId: id, value: text, selection, onRestore });
    useEffect(() => {
      clear = clearDraft;
    });
    return null;
  }
  const onRestore = () => {};

  it.each(["switches conversation", "closes the composer"])(
    "is not replaced by a tab that never wrote and %s",
    async (how) => {
      const { rerender, unmount } = render(<Draft id="shared" text="" />);
      await wait(10);
      // Clicking into the empty box moves the caret; that writes nothing either.
      rerender(<Draft id="shared" text="" caret={1} />);
      store.write("shared", { text: "typed in another tab", selection: null });
      await wait(400);
      if (how === "closes the composer") unmount();
      else rerender(<Draft id="other" text="" />);
      expect(store.read("shared")?.text).toBe("typed in another tab");
    },
  );

  it("still gets the last letters typed before switching, once", async () => {
    const { rerender } = render(<Draft id="mine" text="" />);
    await wait(10);
    rerender(<Draft id="mine" text="last letters" />);
    rerender(<Draft id="next" text="last letters" />);
    expect(store.read("mine")?.text).toBe("last letters");
    await wait(10);
    store.write("next", { text: "typed in another tab", selection: null });
    rerender(<Draft id="mine" text="last letters" />);
    expect(store.read("next")?.text).toBe("typed in another tab");
  });

  it("does not get a sent message back", async () => {
    const { rerender, unmount } = render(<Draft id="sent" text="" />);
    await wait(10);
    rerender(<Draft id="sent" text="question" />);
    act(() => clear());
    await wait(10);
    unmount();
    expect(store.read("sent")).toBeNull();
  });
});

describe("the account of a draft", () => {
  const store = new ComposerDraftStore();

  it("reads and writes nothing while the account is unknown", () => {
    signIn(null);
    const before = window.localStorage.length;
    store.write("a", { text: "whose?", selection: null });
    expect(store.read("a")).toBeNull();
    expect(window.localStorage.length).toBe(before);
  });

  it("deletes the drafts that older pages stored without one", async () => {
    window.localStorage.setItem("gradus:composer-draft:v1:new", JSON.stringify({ text: "whose?" }));
    renderComposer("");
    expect(composerText(await readyComposer())).toBe("");
    expect(window.localStorage.getItem("gradus:composer-draft:v1:new")).toBeNull();
  });

  it("joins what was typed before the page knew its account to the stored draft", async () => {
    store.write("early", { text: "stored", selection: null });
    signIn(null);
    renderComposer("early");
    const input = await readyComposer();
    replaceComposerText(input, "typed at once");
    await act(async () => signIn("x"));
    await waitFor(() => expect(composerText(input)).toContain("stored"));
    expect(composerText(input)).toContain("typed at once");
    window.dispatchEvent(new Event("pagehide"));
    expect(store.read("early")?.text).toBe("stored\ntyped at once");
  });

  it("keeps the text in the box while the account is asked for again", async () => {
    renderComposer("again");
    const input = await readyComposer();
    replaceComposerText(input, "still mine");
    await act(async () => signIn(null));
    await act(async () => signIn("x"));
    expect(composerText(input)).toBe("still mine");
  });
});
