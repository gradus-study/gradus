// Modified by the Gradus project, 2026.
import { StrictMode, useRef } from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { MessageSquare } from "lucide-react";

import ChatComposer from "@/components/chat/home/ChatComposer";
import type { CapabilityDef } from "@/features/capabilities/presentation";
import type { WorkspaceDraft } from "@/lib/workspace-drafts";
import { composerText, replaceComposerText } from "./helpers/composer-editor";

const drafts = vi.hoisted(() => ({
  read: vi.fn<() => Promise<unknown>>(),
  save: vi.fn<(draft: WorkspaceDraft) => Promise<void>>(),
}));
const draftLocation = vi.hoisted(() => ({
  current: { workspaceId: "ws_test", pathname: "/chat", account: "user:u1" },
}));

vi.mock("@/lib/workspace-drafts", () => ({
  currentWorkspaceDraftLocation: () => draftLocation.current,
  readWorkspaceDraft: drafts.read,
  saveWorkspaceDraft: drafts.save,
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

const activeCap: CapabilityDef = {
  value: "",
  label: "Chat",
  description: "Flexible conversation with any tool",
  icon: MessageSquare,
  allowedTools: [],
};

// Drop queued once-mocks so a test whose re-read never happens (e.g. on the
// pre-fix code, where the switch chain rejects first) cannot leak its
// responses into the next test.
beforeEach(() => {
  drafts.read.mockReset();
  drafts.save.mockReset();
  draftLocation.current = { workspaceId: "ws_test", pathname: "/chat", account: "user:u1" };
});

function Harness({ onSend = () => {} }: { onSend?: (content: string) => void }) {
  const composerRef = useRef<HTMLDivElement>(null);
  const capMenuRef = useRef<HTMLDivElement>(null);
  const capBtnRef = useRef<HTMLButtonElement>(null);
  const spaceMenuRef = useRef<HTMLDivElement>(null);
  const spaceBtnRef = useRef<HTMLButtonElement>(null);
  const dragCounter = useRef(0);
  return (
    <ChatComposer
      composerRef={composerRef}
      capMenuRef={capMenuRef}
      capBtnRef={capBtnRef}
      spaceMenuRef={spaceMenuRef}
      spaceBtnRef={spaceBtnRef}
      dragCounter={dragCounter}
      dragging={false}
      capMenuOpen={false}
      spaceMenuOpen={false}
      hasMessages={false}
      attachments={[]}
      attachmentError={null}
      activeCap={activeCap}
      knowledgeBases={[]}
      llmOptions={[]}
      activeLLMDefault={null}
      llmSelection={null}
      llmOptionsLoading={false}
      llmOptionsError={false}

      selectedHistorySessions={[]}
      selectedAgentSessions={[]}
      selectedQuestionEntries={[]}
      selectedPersona={null}
      selectedKnowledgeBases={[]}
      isStreaming={false}
      capabilityNeedsConfig={false}
      capabilityConfigConfirmed={false}
      onRequestConfigConfirm={() => {}}
      capabilities={[activeCap]}
      onSetCapMenuOpen={() => {}}
      onSetSpaceMenuOpen={() => {}}
      onToggleKB={() => {}}
      onSelectLLM={() => {}}

      onSelectHistoryPicker={() => {}}
      onSelectAgentsPicker={() => {}}
      onSelectQuestionBankPicker={() => {}}
      onSelectPersonaPicker={() => {}}
      onClearPersona={() => {}}
      onSend={onSend}
      onRemoveAttachment={() => {}}
      onRemoveHistory={() => {}}
      onRemoveAgent={() => {}}

      onRemoveQuestion={() => {}}
      onDragEnter={() => {}}
      onDragLeave={() => {}}
      onDragOver={() => {}}
      onDrop={() => {}}
      onPaste={() => {}}
      onAddFiles={() => {}}
      onRestoreAttachments={() => {}}
      onSelectCapability={() => {}}
      onCancelStreaming={() => {}}
    />
  );
}

function switchWorkspace(): Promise<void>[] {
  const pending: Promise<void>[] = [];
  act(() => {
    window.dispatchEvent(
      new CustomEvent<Promise<void>[]>("deeptutor:before-workspace-switch", {
        detail: pending,
      }),
    );
  });
  return pending;
}

/**
 * Type into the input the composer is showing right now.
 *
 * `ComposerInput` renders a plain textarea until the lazily imported editor
 * chunk resolves, then replaces it. A node captured before an `await` can be
 * detached by the time the next keystroke is dispatched, and an event on a
 * detached node never reaches React — the text would vanish silently. Looking
 * the input up at dispatch time keeps the sequence identical to a real one,
 * whichever surface happens to be mounted.
 */
function typeIntoComposer(value: string): void {
  replaceComposerText(screen.getByRole("textbox"), value);
}

it("keeps the workspace switch usable when restore failed and nothing new was typed", async () => {
  drafts.read.mockRejectedValue(new Error("indexeddb unavailable"));
  drafts.save.mockResolvedValue(undefined);
  render(<Harness />);

  const pending = switchWorkspace();

  await expect(Promise.all(pending)).resolves.toBeDefined();
  expect(drafts.save).not.toHaveBeenCalled();
});

it("saves newly typed text merged with the stored draft when switching after a failed restore", async () => {
  drafts.read
    .mockRejectedValueOnce(new Error("indexeddb unavailable"))
    .mockResolvedValueOnce({ text: "stored draft", attachments: [] });
  drafts.save.mockResolvedValue(undefined);
  render(<Harness />);
  await act(async () => {});

  replaceComposerText(screen.getByRole("textbox"), "typed after failure");
  const pending = switchWorkspace();

  await expect(Promise.all(pending)).resolves.toBeDefined();
  expect(drafts.save).toHaveBeenCalledTimes(1);
  expect(drafts.save).toHaveBeenCalledWith({
    text: "stored draft\ntyped after failure",
    attachments: [],
  }, { workspaceId: "ws_test", pathname: "/chat", account: "user:u1" });
});

it("keeps typed text on a retried switch after the first merge save failed", async () => {
  drafts.read
    .mockRejectedValueOnce(new Error("indexeddb unavailable"))
    .mockResolvedValueOnce(undefined);
  drafts.save
    .mockRejectedValueOnce(new Error("QuotaExceededError"))
    .mockResolvedValue(undefined);
  render(<Harness />);
  await act(async () => {});

  replaceComposerText(screen.getByRole("textbox"), "typed after failure");
  let pending = switchWorkspace();
  await expect(Promise.all(pending)).rejects.toBeDefined();

  pending = switchWorkspace();
  await expect(Promise.all(pending)).resolves.toBeDefined();
  expect(drafts.save).toHaveBeenCalledTimes(2);
  expect(drafts.save).toHaveBeenLastCalledWith({
    text: "typed after failure",
    attachments: [],
  }, { workspaceId: "ws_test", pathname: "/chat", account: "user:u1" });
});

it("keeps typed text when the stored draft has attachments but no text", async () => {
  const storedAttachments = [
    { filename: "notes.pdf", base64: "Zm9v", mimeType: "application/pdf" },
  ];
  drafts.read
    .mockRejectedValueOnce(new Error("indexeddb unavailable"))
    .mockResolvedValueOnce({ text: "", attachments: storedAttachments });
  drafts.save.mockResolvedValue(undefined);
  render(<Harness />);
  await act(async () => {});

  replaceComposerText(screen.getByRole("textbox"), "typed after failure");
  const pending = switchWorkspace();

  await expect(Promise.all(pending)).resolves.toBeDefined();
  expect(drafts.save).toHaveBeenCalledTimes(1);
  expect(drafts.save).toHaveBeenCalledWith({
    text: "typed after failure",
    attachments: storedAttachments,
  }, { workspaceId: "ws_test", pathname: "/chat", account: "user:u1" });
});

it("rejects the switch when a re-read of the stored draft still fails after new input", async () => {
  drafts.read.mockRejectedValue(new Error("indexeddb unavailable"));
  drafts.save.mockResolvedValue(undefined);
  render(<Harness />);
  await act(async () => {});

  replaceComposerText(screen.getByRole("textbox"), "typed after failure");
  const pending = switchWorkspace();

  await expect(Promise.all(pending)).rejects.toBeDefined();
  expect(drafts.save).not.toHaveBeenCalled();
});

it("does not clear the stored draft when the user sends text after a failed restore", async () => {
  drafts.read.mockRejectedValue(new Error("indexeddb unavailable"));
  drafts.save.mockResolvedValue(undefined);
  const onSend = vi.fn();
  render(<Harness onSend={onSend} />);
  await act(async () => {});

  const input = screen.getByRole("textbox");
  replaceComposerText(input, "typed after failed restore");
  fireEvent.keyDown(input, { key: "Enter" });

  expect(onSend).toHaveBeenCalledWith("typed after failed restore");
  expect(drafts.save).not.toHaveBeenCalled();
});

it("still saves the composer content on workspace switch after a successful restore", async () => {
  drafts.read.mockResolvedValue(undefined);
  drafts.save.mockResolvedValue(undefined);
  render(<Harness />);

  replaceComposerText(screen.getByRole("textbox"), "saved on switch");
  const pending = switchWorkspace();

  await expect(Promise.all(pending)).resolves.toBeDefined();
  expect(drafts.save).toHaveBeenCalledWith({
    text: "saved on switch",
    attachments: [],
  }, { workspaceId: "ws_test", pathname: "/chat", account: "user:u1" });
});

it("autosaves typed text after a short pause", async () => {
  vi.useFakeTimers();
  try {
    drafts.read.mockResolvedValue(undefined);
    drafts.save.mockResolvedValue(undefined);
    render(<Harness />);
    await act(async () => {});

    replaceComposerText(screen.getByRole("textbox"), "half-written question");
    await act(async () => {
      vi.advanceTimersByTime(500);
    });

    expect(drafts.save).toHaveBeenCalledWith({
      text: "half-written question",
      attachments: [],
    }, { workspaceId: "ws_test", pathname: "/chat", account: "user:u1" });
  } finally {
    vi.useRealTimers();
  }
});

it("flushes a pending draft when the composer unmounts", async () => {
  drafts.read.mockResolvedValue(undefined);
  drafts.save.mockResolvedValue(undefined);
  const { unmount } = render(<Harness />);
  await act(async () => {});

  replaceComposerText(screen.getByRole("textbox"), "not sent yet");
  unmount();
  await act(async () => {});

  expect(drafts.save).toHaveBeenCalledWith({
    text: "not sent yet",
    attachments: [],
  }, { workspaceId: "ws_test", pathname: "/chat", account: "user:u1" });
});

it("does not overwrite a stored draft when an empty composer unmounts", async () => {
  drafts.read.mockResolvedValue({ text: "stored draft", attachments: [] });
  drafts.save.mockResolvedValue(undefined);
  const { unmount } = render(<Harness />);
  await act(async () => {});

  unmount();
  await act(async () => {});

  expect(drafts.save).not.toHaveBeenCalled();
});

it("saves under the route where the text was typed", async () => {
  draftLocation.current = { workspaceId: "ws_test", pathname: "/chat/one", account: "user:u1" };
  drafts.read.mockResolvedValue(undefined);
  drafts.save.mockResolvedValue(undefined);
  const { unmount } = render(<Harness />);
  await act(async () => {});

  replaceComposerText(screen.getByRole("textbox"), "route-bound draft");
  draftLocation.current = { workspaceId: "ws_test", pathname: "/settings", account: "user:u1" };
  unmount();
  await act(async () => {});

  expect(drafts.save).toHaveBeenCalledWith({
    text: "route-bound draft",
    attachments: [],
  }, { workspaceId: "ws_test", pathname: "/chat/one", account: "user:u1" });
});

it("merges text typed before the stored draft finishes loading", async () => {
  let resolveRead!: (value: unknown) => void;
  drafts.read.mockReturnValue(new Promise((resolve) => {
    resolveRead = resolve;
  }));
  drafts.save.mockResolvedValue(undefined);
  render(<Harness />);

  replaceComposerText(screen.getByRole("textbox"), "typed early");
  expect(drafts.save).not.toHaveBeenCalled();

  await act(async () => {
    resolveRead({ text: "stored draft", attachments: [] });
  });

  expect(composerText(screen.getByRole("textbox"))).toBe("stored draft\ntyped early");
});

it("does not duplicate the stored draft when autosave and a workspace switch both merge", async () => {
  vi.useFakeTimers();
  try {
    drafts.read
      .mockRejectedValueOnce(new Error("indexeddb unavailable"))
      .mockResolvedValueOnce({ text: "stored draft", attachments: [] });
    drafts.save.mockResolvedValue(undefined);
    render(<Harness />);
    await act(async () => {});

    replaceComposerText(screen.getByRole("textbox"), "typed after failure");
    await act(async () => {
      vi.advanceTimersByTime(500);
    });
    expect(drafts.save).toHaveBeenLastCalledWith({
      text: "stored draft\ntyped after failure",
      attachments: [],
    }, { workspaceId: "ws_test", pathname: "/chat", account: "user:u1" });

    const pending = switchWorkspace();
    await expect(Promise.all(pending)).resolves.toBeDefined();
    expect(drafts.save).toHaveBeenCalledTimes(2);
    expect(drafts.save).toHaveBeenLastCalledWith({
      text: "stored draft\ntyped after failure",
      attachments: [],
    }, { workspaceId: "ws_test", pathname: "/chat", account: "user:u1" });
  } finally {
    vi.useRealTimers();
  }
});

it("clears the sent draft under the route it was typed on", async () => {
  draftLocation.current = { workspaceId: "ws_test", pathname: "/chat/one", account: "user:u1" };
  drafts.read.mockResolvedValue(undefined);
  drafts.save.mockResolvedValue(undefined);
  const onSend = vi.fn();
  render(<Harness onSend={onSend} />);
  await act(async () => {});

  const input = screen.getByRole("textbox");
  replaceComposerText(input, "send me");
  fireEvent.keyDown(input, { key: "Enter" });

  await act(async () => {});
  expect(onSend).toHaveBeenCalledWith("send me");
  expect(drafts.save).toHaveBeenCalledWith({
    text: "",
    attachments: [],
  }, { workspaceId: "ws_test", pathname: "/chat/one", account: "user:u1" });
});

// Independent review regressions: these should pass before merge.
it("review: preserves typing when navigation precedes draft read", async () => {
  let resolveRead!: (value: unknown) => void;
  drafts.read.mockReturnValue(new Promise(resolve => { resolveRead = resolve; }));
  drafts.save.mockResolvedValue(undefined);
  const { unmount } = render(<Harness />);
  replaceComposerText(screen.getByRole("textbox"), "new input");
  unmount();
  await act(async () => { resolveRead({text:"stored", attachments:[]}); });
  expect(drafts.save).toHaveBeenCalledWith({text:"stored\nnew input", attachments:[]}, { workspaceId: "ws_test", pathname: "/chat", account: "user:u1" });
});
it("review: restores the draft under StrictMode", async () => {
  drafts.read.mockResolvedValue({text:"stored", attachments:[]});
  drafts.save.mockResolvedValue(undefined);
  render(<StrictMode><Harness /></StrictMode>);
  await act(async () => {});
  expect(composerText(screen.getByRole("textbox"))).toBe("stored");
});


it("serializes send cleanup after an in-flight autosave", async () => {
  vi.useFakeTimers();
  try {
    let finishSave!: () => void;
    drafts.read.mockResolvedValue(undefined);
    drafts.save.mockImplementationOnce(() => new Promise<void>(resolve => { finishSave = resolve; })).mockResolvedValue(undefined);
    render(<Harness />);
    await act(async () => {});
    typeIntoComposer("send me");
    await act(async () => { vi.advanceTimersByTime(500); });
    expect(drafts.save).toHaveBeenCalledTimes(1);
    fireEvent.keyDown(screen.getByRole("textbox"), { key: "Enter" });
    expect(drafts.save).toHaveBeenCalledTimes(1);
    await act(async () => { finishSave(); });
    expect(drafts.save).toHaveBeenLastCalledWith({text: "", attachments: []}, { workspaceId: "ws_test", pathname: "/chat", account: "user:u1" });
  } finally { vi.useRealTimers(); }
});

it("serializes workspace-switch persistence after autosave", async () => {
  vi.useFakeTimers();
  let finishSave!: () => void;
  let stored = "";
  try {
    drafts.read.mockResolvedValue(undefined);
    drafts.save.mockImplementationOnce((draft) => new Promise<void>(resolve => {
      finishSave = () => {stored = draft.text; resolve();};
    })).mockImplementation(async (draft) => {stored = draft.text;});
    const { unmount } = render(<Harness />);
    await act(async () => {});
    typeIntoComposer("old text");
    await act(async () => { vi.advanceTimersByTime(500); });
    expect(drafts.save).toHaveBeenCalledTimes(1);
    typeIntoComposer("new text");
    const pending = switchWorkspace();
    await act(async () => { await Promise.resolve(); });
    // Both writes must run in order; an older autosave may not replace the switch's latest draft.
    await act(async () => {finishSave(); await Promise.all(pending);});
    expect(stored).toBe("new text");
    unmount();
  } finally {vi.useRealTimers();}
});

it("does not resurrect the source after a workspace draft transfer", async () => {
  vi.useFakeTimers();
  let stored = "";
  try {
    drafts.read.mockResolvedValue(undefined);
    drafts.save.mockImplementation(async (draft) => {stored = draft.text;});
    const { unmount } = render(<Harness />);
    await act(async () => {});
    replaceComposerText(screen.getByRole("textbox"), "move this");
    await act(async () => {await Promise.all(switchWorkspace());});
    expect(stored).toBe("move this");
    // useWorkspaceBinding's beforeNavigate transfers the saved source and then deletes it.
    stored = "";
    unmount();
    await act(async () => {});
    expect(stored).toBe("");
  } finally {vi.useRealTimers();}
});

it("keeps input typed while a workspace-switch save is pending", async () => {
  vi.useFakeTimers();
  let finishSave!: () => void;
  let stored = "";
  try {
    drafts.read.mockResolvedValue(undefined);
    drafts.save.mockImplementationOnce((draft) => new Promise<void>(resolve => {
      finishSave = () => {stored = draft.text; resolve();};
    })).mockImplementation(async (draft) => {stored = draft.text;});
    const { unmount } = render(<Harness />);
    await act(async () => {});
    typeIntoComposer("before switch");
    const pending = switchWorkspace();
    await act(async () => {});
    typeIntoComposer("typed during save");
    await act(async () => {finishSave(); await Promise.all(pending);});
    unmount();
    await act(async () => {});
    expect(stored).toBe("typed during save");
  } finally {vi.useRealTimers();}
});
