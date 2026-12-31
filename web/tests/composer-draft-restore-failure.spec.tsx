// Modified by the Gradus project, 2026.
// The composer keeps its unsent text in the real draft store; only the
// browser database and the account answer are stand-ins.
import { StrictMode, useRef } from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { MessageSquare } from "lucide-react";

import ChatComposer from "@/components/chat/home/ChatComposer";
import type { CapabilityDef } from "@/features/capabilities/presentation";
import type { WorkspaceDraft } from "@/lib/workspace-drafts";
import type { TransactionOutcome } from "./helpers/browser-database";
import { composerText, replaceComposerText } from "./helpers/composer-editor";
import { installDraftStore, leaveDraftStore } from "./helpers/draft-store";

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

/** What the browser does with the next reads and writes, in order. */
const next: Record<"readonly" | "readwrite", TransactionOutcome[]> = { readonly: [], readwrite: [] };
/** When set, every read the queue does not cover fails. */
let readsFail = false;
let records: Map<string, unknown>;
let writes: Array<{ key: string; value: unknown }>;

const unavailable = () => new Error("indexeddb unavailable");
const keyOf = (path = "/chat") => `u1::${path}`;
const draft = (text: string, attachments: WorkspaceDraft["attachments"] = []) => ({ text, attachments });
function held() {
  let release!: (outcome?: Error) => void;
  const outcome = new Promise<Error | void>((resolve) => { release = resolve; });
  return { outcome, release };
}
/** Let the store finish whatever the composer asked of it. */
const settle = () => act(() => new Promise((resolve) => setTimeout(resolve, 30)));
const settleTimers = (ms = 30) => act(() => vi.advanceTimersByTimeAsync(ms));

beforeEach(() => {
  next.readonly = [];
  next.readwrite = [];
  readsFail = false;
  writes = [];
  window.history.replaceState(null, "", "/chat");
  records = installDraftStore({
    writes,
    transaction: (mode) => {
      const queued = mode === "readonly" || mode === "readwrite" ? next[mode].shift() : undefined;
      if (queued !== undefined) return queued;
      return mode === "readonly" && readsFail ? unavailable() : undefined;
    },
  });
});

afterEach(async () => {
  vi.useRealTimers();
  await leaveDraftStore();
  vi.unstubAllGlobals();
  window.history.replaceState(null, "", "/");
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
      onSelectPersonaPicker={() => {}}
      onClearPersona={() => {}}
      onSend={onSend}
      onRemoveAttachment={() => {}}
      onRemoveHistory={() => {}}
      onRemoveAgent={() => {}}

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

/**
 * Type into the input the composer is showing right now.
 *
 * Resolve the current editor element at dispatch time so the helper remains
 * correct if the composer surface is rerendered.
 */
function typeIntoComposer(value: string): void {
  replaceComposerText(screen.getByRole("textbox"), value);
}


it("keeps the stored draft on unmount when restore failed and nothing new was typed", async () => {
  readsFail = true;
  records.set(keyOf(), draft("stored draft"));
  const { unmount } = render(<Harness />);
  await settle();

  unmount();
  await settle();
  expect(writes).toEqual([]);
  expect(records.get(keyOf())).toEqual(draft("stored draft"));
});

it("merges newly typed text with the stored draft on unmount after a failed restore", async () => {
  next.readonly = [unavailable()];
  records.set(keyOf(), draft("stored draft"));
  const { unmount } = render(<Harness />);
  await settle();

  replaceComposerText(screen.getByRole("textbox"), "typed after failure");
  unmount();
  await settle();
  expect(writes).toEqual([{ key: keyOf(), value: draft("stored draft\ntyped after failure") }]);
});

it("retries saving typed text on unmount after an autosave merge failed", async () => {
  vi.useFakeTimers();
  next.readonly = [unavailable()];
  next.readwrite = [new Error("QuotaExceededError")];
  const { unmount } = render(<Harness />);
  await settleTimers();

  replaceComposerText(screen.getByRole("textbox"), "typed after failure");
  await settleTimers(600);
  expect(records.has(keyOf())).toBe(false);

  unmount();
  await settleTimers();
  expect(writes).toEqual([{ key: keyOf(), value: draft("typed after failure") }]);
});

it("keeps typed text when the stored draft has attachments but no text", async () => {
  const storedAttachments = [
    { filename: "notes.pdf", base64: "Zm9v", mimeType: "application/pdf" },
  ];
  next.readonly = [unavailable()];
  records.set(keyOf(), draft("", storedAttachments));
  const { unmount } = render(<Harness />);
  await settle();

  replaceComposerText(screen.getByRole("textbox"), "typed after failure");
  unmount();
  await settle();
  expect(writes).toEqual([{ key: keyOf(), value: draft("typed after failure", storedAttachments) }]);
});

it("does not overwrite the stored draft when its re-read on unmount still fails after new input", async () => {
  readsFail = true;
  records.set(keyOf(), draft("stored draft"));
  const { unmount } = render(<Harness />);
  await settle();

  replaceComposerText(screen.getByRole("textbox"), "typed after failure");
  unmount();
  await settle();
  expect(writes).toEqual([]);
  expect(records.get(keyOf())).toEqual(draft("stored draft"));
});

it("does not clear the stored draft when the user sends text after a failed restore", async () => {
  readsFail = true;
  records.set(keyOf(), draft("stored draft"));
  const onSend = vi.fn();
  render(<Harness onSend={onSend} />);
  await settle();

  const input = screen.getByRole("textbox");
  replaceComposerText(input, "typed after failed restore");
  fireEvent.keyDown(input, { key: "Enter" });

  expect(onSend).toHaveBeenCalledWith("typed after failed restore");
  await settle();
  expect(writes).toEqual([]);
  expect(records.get(keyOf())).toEqual(draft("stored draft"));
});

it("autosaves typed text after a short pause", async () => {
  vi.useFakeTimers();
  render(<Harness />);
  await settleTimers();

  replaceComposerText(screen.getByRole("textbox"), "half-written question");
  await settleTimers(400);
  expect(writes).toEqual([]);
  await settleTimers(200);

  expect(writes).toEqual([{ key: keyOf(), value: draft("half-written question") }]);
});

it("flushes a pending draft when the composer unmounts", async () => {
  const { unmount } = render(<Harness />);
  await settle();

  replaceComposerText(screen.getByRole("textbox"), "not sent yet");
  unmount();
  await settle();

  expect(records.get(keyOf())).toEqual(draft("not sent yet"));
});

it("does not overwrite a stored draft when an empty composer unmounts", async () => {
  records.set(keyOf(), draft("stored draft"));
  const { unmount } = render(<Harness />);
  await settle();

  unmount();
  await settle();

  expect(writes).toEqual([]);
  expect(records.get(keyOf())).toEqual(draft("stored draft"));
});

it("saves under the route where the text was typed", async () => {
  window.history.replaceState(null, "", "/chat/one?dt_workspace=ws_test");
  const { unmount } = render(<Harness />);
  await settle();

  replaceComposerText(screen.getByRole("textbox"), "route-bound draft");
  window.history.replaceState(null, "", "/settings?dt_workspace=ws_test");
  unmount();
  await settle();

  expect(writes).toEqual([{ key: keyOf("/chat/one"), value: draft("route-bound draft") }]);
});

it("merges text typed before the stored draft finishes loading", async () => {
  const read = held();
  next.readonly = [read.outcome];
  records.set(keyOf(), draft("stored draft"));
  render(<Harness />);

  replaceComposerText(screen.getByRole("textbox"), "typed early");
  expect(writes).toEqual([]);

  read.release();
  await settle();

  expect(composerText(screen.getByRole("textbox"))).toBe("stored draft\ntyped early");
});

it("does not duplicate the stored draft when autosave is followed by unmount", async () => {
  vi.useFakeTimers();
  next.readonly = [unavailable()];
  records.set(keyOf(), draft("stored draft"));
  const { unmount } = render(<Harness />);
  await settleTimers();

  replaceComposerText(screen.getByRole("textbox"), "typed after failure");
  await settleTimers(600);
  expect(records.get(keyOf())).toEqual(draft("stored draft\ntyped after failure"));

  unmount();
  await settleTimers();
  expect(writes).toEqual([
    { key: keyOf(), value: draft("stored draft\ntyped after failure") },
  ]);
});

it("clears the sent draft under the route it was typed on", async () => {
  vi.useFakeTimers();
  window.history.replaceState(null, "", "/chat/one?dt_workspace=ws_test");
  const onSend = vi.fn();
  render(<Harness onSend={onSend} />);
  await settleTimers();

  const input = screen.getByRole("textbox");
  replaceComposerText(input, "send me");
  await settleTimers(600);
  expect(records.get(keyOf("/chat/one"))).toEqual(draft("send me"));
  fireEvent.keyDown(screen.getByRole("textbox"), { key: "Enter" });
  await settleTimers();

  expect(onSend).toHaveBeenCalledWith("send me");
  expect(writes.at(-1)).toEqual({ key: keyOf("/chat/one"), value: null });
  expect(records.has(keyOf("/chat/one"))).toBe(false);
});

// Independent review regressions: these should pass before merge.
it("review: preserves typing when navigation precedes draft read", async () => {
  const read = held();
  next.readonly = [read.outcome];
  records.set(keyOf(), draft("stored"));
  const { unmount } = render(<Harness />);
  replaceComposerText(screen.getByRole("textbox"), "new input");
  unmount();
  read.release();
  await settle();
  expect(records.get(keyOf())).toEqual(draft("stored\nnew input"));
});

it("review: restores the draft under StrictMode", async () => {
  records.set(keyOf(), draft("stored"));
  render(<StrictMode><Harness /></StrictMode>);
  await settle();
  expect(composerText(screen.getByRole("textbox"))).toBe("stored");
});

it("serializes send cleanup after an in-flight autosave", async () => {
  vi.useFakeTimers();
  const save = held();
  next.readwrite = [save.outcome];
  render(<Harness />);
  await settleTimers();
  typeIntoComposer("send me");
  await settleTimers(600);
  expect(writes).toEqual([]);

  fireEvent.keyDown(screen.getByRole("textbox"), { key: "Enter" });
  await settleTimers();
  expect(writes).toEqual([]);

  save.release();
  await settleTimers();
  expect(writes).toEqual([
    { key: keyOf(), value: draft("send me") },
    { key: keyOf(), value: null },
  ]);
});

it("serializes unmount persistence after autosave", async () => {
  vi.useFakeTimers();
  const save = held();
  next.readwrite = [save.outcome];
  const { unmount } = render(<Harness />);
  await settleTimers();
  typeIntoComposer("old text");
  await settleTimers(600);
  typeIntoComposer("new text");
  unmount();
  await settleTimers();
  // An older autosave must not replace the latest draft saved on unmount.
  await act(async () => {
    save.release();
    await vi.advanceTimersByTimeAsync(30);
  });
  expect(records.get(keyOf())).toEqual(draft("new text"));
  expect(writes.map(({ value }) => value)).toEqual([draft("old text"), draft("new text")]);
});

it("keeps input typed while an autosave is pending", async () => {
  vi.useFakeTimers();
  const save = held();
  next.readwrite = [save.outcome];
  const { unmount } = render(<Harness />);
  await settleTimers();
  typeIntoComposer("before autosave");
  await settleTimers(600);
  typeIntoComposer("typed during save");
  await act(async () => {
    save.release();
    await vi.advanceTimersByTimeAsync(30);
  });
  unmount();
  await settleTimers();
  expect(records.get(keyOf())).toEqual(draft("typed during save"));
});
