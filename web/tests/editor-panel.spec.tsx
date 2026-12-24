// MIT-licensed project file (not derived from DeepTutor sources).

import { createRef, useState, type RefObject } from "react";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { ComposerInput } from "@/components/chat/home/ComposerInput";
import SessionViewerPanel, {
  type SessionViewerPanelHandle,
} from "@/components/chat/home/SessionViewerPanel";
import {
  noComposeTab,
  type ComposeTabState,
} from "@/components/chat/home/ComposeTabContext";
import { updateRecoveryPrincipal } from "@/lib/recovery-principal";
import { buildSessionActivity } from "@/lib/session-activity";
import {
  composerSelection,
  composerText,
  editorViewFor,
  replaceComposerText,
  waitForComposerEditor,
  waitForEditor,
} from "./helpers/composer-editor";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

vi.mock("@/components/tasks/TaskPanelSection", () => ({
  default: () => null,
}));

const device = vi.hoisted(() => ({ mobile: false }));

vi.mock("@/hooks/useDevice", () => ({
  useDevice: () => ({
    device: device.mobile ? "mobile" : "desktop",
    isMobile: device.mobile,
    isTablet: false,
    isDesktop: !device.mobile,
    isCompact: device.mobile,
  }),
}));

interface HarnessProps {
  sessionKey?: string;
  onSend?: (content: string) => void;
  defaultWidth?: number;
  attachments?: number;
  viewerRef: RefObject<SessionViewerPanelHandle | null>;
}

/**
 * The real composer beside the real sidebar, wired the way ChatWorkspace
 * wires them: the sidebar reports the Compose tab (exists, owner, visible)
 * and hands the composer the tab body to portal into.
 */
function Harness({
  sessionKey = "conv-a",
  onSend = vi.fn(),
  defaultWidth,
  attachments = 0,
  viewerRef,
}: HarnessProps) {
  const [open, setOpen] = useState(false);
  const [composeTab, setComposeTab] = useState<ComposeTabState>(noComposeTab);
  const [host, setHost] = useState<HTMLDivElement | null>(null);
  const openComposeTab = () => {
    setOpen(true);
    viewerRef.current?.openComposeTab();
  };
  const closeComposeTab = () => {
    viewerRef.current?.closeComposeTab();
  };
  /** The same path ChatWorkspace's top-bar toggle, Escape, the close button
   *  and the phone back gesture all take. */
  const closeViewerPanel = () => {
    viewerRef.current?.closeComposeTab();
    setOpen(false);
  };

  return (
    <>
      <button
        type="button"
        data-testid="topbar-activity"
        onClick={() => (open ? closeViewerPanel() : setOpen(true))}
      >
        Activity
      </button>
      <ComposerInput
        textareaRef={createRef<HTMLElement>()}
        canSendEmpty={attachments > 0}
        onSend={onSend}
        onInputChange={vi.fn()}
        onPaste={vi.fn()}
        selectedCounts={{
          attachments,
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
        draftSessionId={sessionKey}
        composeTab={composeTab}
        composeTabHost={host}
        onOpenComposeTab={openComposeTab}
        onCloseComposeTab={closeComposeTab}
        onCloseComposePanel={closeViewerPanel}
      />
      <SessionViewerPanel
        ref={viewerRef}
        open={open}
        sessionId={sessionKey}
        sessionKey={sessionKey}
        defaultWidth={defaultWidth}
        activity={buildSessionActivity([])}
        onClose={closeViewerPanel}
        onAutoOpen={() => setOpen(true)}
        onComposeTabStateChange={setComposeTab}
        composeTabHostRef={setHost}
      />
    </>
  );
}

function renderHarness(props: Partial<HarnessProps> = {}) {
  const viewerRef = createRef<SessionViewerPanelHandle>();
  const view = render(<Harness viewerRef={viewerRef} {...props} />);
  return { viewerRef, ...view };
}

async function expand() {
  fireEvent.click(await screen.findByRole("button", { name: "Expand editor" }));
}

async function composeTabButton() {
  const panel = await screen.findByRole("dialog", { name: "Viewer panel" });
  return within(panel).findByRole("button", { name: "Compose" });
}

async function composeEditor() {
  const host = await waitFor(() => {
    const node = document.querySelector("[data-compose-tab-host]");
    expect(node).not.toBeNull();
    return node as HTMLElement;
  });
  const input = await within(host).findByRole("textbox", {}, { timeout: 5000 });
  await waitForEditor(input);
  return input;
}

beforeEach(() => {
  updateRecoveryPrincipal({ enabled: false, authenticated: true });
  device.mobile = false;
  window.localStorage.clear();
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  Object.defineProperty(window, "innerWidth", {
    configurable: true,
    value: 1024,
  });
  device.mobile = false;
  delete (window as { visualViewport?: VisualViewport }).visualViewport;
  window.localStorage.clear();
});

it("expand opens the sidebar on a Compose tab with the draft and caret", async () => {
  renderHarness();
  const composer = await waitForComposerEditor();
  replaceComposerText(composer, "first line\nsecond line");
  act(() => {
    const view = editorViewFor(composer)!;
    view.dispatch({ selection: { anchor: 6, head: 10 } });
  });

  await expand();

  const tab = await composeTabButton();
  expect(tab).toHaveAttribute("aria-pressed", "true");
  const editor = await composeEditor();
  expect(composerText(editor)).toBe("first line\nsecond line");
  expect(composerSelection(editor)).toEqual({ anchor: 6, head: 10 });

  // The composer keeps a read-only summary while the tab owns the document.
  expect(
    screen.getByRole("button", {
      name: /first line.*Editing in the side panel/,
    }),
  ).toBeInTheDocument();
});

it("queues the Expand editor click through the blur composition commit", async () => {
  renderHarness();
  const composer = await waitForComposerEditor();
  fireEvent.compositionStart(composer);
  fireEvent.blur(composer);
  fireEvent.click(screen.getByRole("button", { name: "Expand editor" }));

  expect(screen.queryByRole("dialog", { name: "Viewer panel" })).toBeNull();
  await screen.findByRole("dialog", { name: "Viewer panel" });
  expect(await composeTabButton()).toHaveAttribute("aria-pressed", "true");
});

it("sends from the Compose tab, closes it and focuses the inline composer", async () => {
  const onSend = vi.fn();
  renderHarness({ onSend });
  const composer = await waitForComposerEditor();
  replaceComposerText(composer, "send from the tab");

  await expand();
  await composeEditor();
  fireEvent.click(screen.getByRole("button", { name: "Send" }));

  expect(onSend).toHaveBeenCalledExactlyOnceWith("send from the tab");
  await waitFor(() =>
    expect(screen.queryByRole("button", { name: "Compose" })).not.toBeInTheDocument(),
  );

  const restored = screen.getByRole("textbox");
  await waitForEditor(restored);
  expect(composerText(restored)).toBe("");
  await waitFor(() => expect(restored).toHaveFocus());
});

it("queues Compose-tab Send through the blur composition commit", async () => {
  const onSend = vi.fn();
  renderHarness({ onSend });
  const composer = await waitForComposerEditor();
  replaceComposerText(composer, "queued panel send");
  await expand();
  const editor = await composeEditor();

  fireEvent.compositionStart(editor);
  fireEvent.blur(editor);
  fireEvent.click(screen.getByRole("button", { name: "Send" }));

  expect(onSend).not.toHaveBeenCalled();
  await waitFor(() =>
    expect(onSend).toHaveBeenCalledExactlyOnceWith("queued panel send"),
  );
});

it("deduplicates panel Send double clicks during composition with attachments", async () => {
  const onSend = vi.fn();
  renderHarness({ onSend, attachments: 1 });
  const composer = await waitForComposerEditor();
  replaceComposerText(composer, "汉字");
  await expand();
  const editor = await composeEditor();
  fireEvent.compositionStart(editor);
  const send = screen.getByRole("button", { name: "Send" });
  fireEvent.click(send);
  fireEvent.click(send);
  expect(onSend).not.toHaveBeenCalled();

  fireEvent.compositionEnd(editor);
  fireEvent.input(editor, {
    inputType: "insertFromComposition",
    data: "汉字",
    isComposing: false,
  });
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 30));
  });
  expect(onSend).toHaveBeenCalledExactlyOnceWith("汉字");
});

it("closing the Compose tab with × returns the draft and caret", async () => {
  renderHarness();
  const composer = await waitForComposerEditor();
  replaceComposerText(composer, "draft");

  await expand();
  const editor = await composeEditor();
  replaceComposerText(editor, "edited in the tab");
  act(() => {
    const view = editorViewFor(editor)!;
    view.dispatch({ selection: { anchor: 2, head: 7 } });
  });

  fireEvent.click(screen.getByRole("button", { name: "Close tab" }));
  await waitFor(() =>
    expect(screen.queryByRole("button", { name: "Compose" })).not.toBeInTheDocument(),
  );

  const restored = screen.getByRole("textbox");
  await waitForEditor(restored);
  expect(composerText(restored)).toBe("edited in the tab");
  expect(composerSelection(restored)).toEqual({ anchor: 2, head: 7 });
});

it("keeps at most one Compose tab per conversation", async () => {
  const { viewerRef } = renderHarness();
  await waitForComposerEditor();

  await expand();
  await composeTabButton();

  act(() => {
    viewerRef.current?.openComposeTab();
    viewerRef.current?.openComposeTab();
  });
  expect(screen.getAllByRole("button", { name: "Compose" })).toHaveLength(1);

  // The summary is the composer's other route back to the same tab.
  fireEvent.click(screen.getByRole("button", { name: /Editing in the side panel/ }));
  expect(screen.getAllByRole("button", { name: "Compose" })).toHaveLength(1);
});

it("opens and closes the Compose tab with Ctrl+Shift+E", async () => {
  renderHarness();
  const composer = await waitForComposerEditor();

  fireEvent.keyDown(composer, {
    key: "E",
    code: "KeyE",
    ctrlKey: true,
    shiftKey: true,
  });
  await composeTabButton();
  const editor = await composeEditor();

  fireEvent.keyDown(editor, {
    key: "E",
    code: "KeyE",
    ctrlKey: true,
    shiftKey: true,
  });
  await waitFor(() =>
    expect(screen.queryByRole("button", { name: "Compose" })).not.toBeInTheDocument(),
  );
});

it("closing the sidebar itself returns the draft to the composer", async () => {
  renderHarness();
  const composer = await waitForComposerEditor();
  replaceComposerText(composer, "keep me");

  await expand();
  await composeEditor();
  fireEvent.click(screen.getByRole("button", { name: "Close viewer" }));

  await waitFor(() =>
    expect(screen.queryByRole("button", { name: "Compose" })).not.toBeInTheDocument(),
  );
  const restored = screen.getByRole("textbox");
  await waitForEditor(restored);
  expect(composerText(restored)).toBe("keep me");
});

it("closing from the top-bar panel button returns the draft and caret", async () => {
  renderHarness();
  const composer = await waitForComposerEditor();
  replaceComposerText(composer, "draft before expanding");

  await expand();
  const editor = await composeEditor();
  replaceComposerText(editor, "edited in the Compose tab");
  act(() => {
    const view = editorViewFor(editor)!;
    view.dispatch({ selection: { anchor: 4, head: 11 } });
  });

  fireEvent.click(screen.getByTestId("topbar-activity"));
  await waitFor(() =>
    expect(
      screen.queryByRole("dialog", { name: "Viewer panel" }),
    ).not.toBeInTheDocument(),
  );
  expect(
    screen.queryByRole("button", { name: "Compose" }),
  ).not.toBeInTheDocument();

  const restored = screen.getByRole("textbox");
  await waitForEditor(restored);
  expect(composerText(restored)).toBe("edited in the Compose tab");
  expect(composerSelection(restored)).toEqual({ anchor: 4, head: 11 });
  await waitFor(() => expect(restored).toHaveFocus());
});

it("stashes the Compose tab on a conversation switch and restores it on return", async () => {
  const viewerRef = createRef<SessionViewerPanelHandle>();
  const view = render(<Harness sessionKey="conv-a" viewerRef={viewerRef} />);
  const composer = await waitForComposerEditor();
  replaceComposerText(composer, "draft for A");

  await expand();
  const first = await composeEditor();
  act(() => {
    const view = editorViewFor(first)!;
    view.dispatch({ selection: { anchor: 2, head: 5 } });
  });
  await act(async () => {});

  view.rerender(<Harness sessionKey="conv-b" viewerRef={viewerRef} />);
  await waitFor(() =>
    expect(screen.queryByRole("button", { name: "Compose" })).not.toBeInTheDocument(),
  );
  const inline = screen.getByRole("textbox");
  await waitForEditor(inline);
  await waitFor(() => expect(composerText(inline)).toBe(""));
  await act(async () => {});

  view.rerender(<Harness sessionKey="conv-a" viewerRef={viewerRef} />);
  await composeTabButton();
  const restored = await composeEditor();
  await waitFor(() => expect(composerText(restored)).toBe("draft for A"));
  expect(composerSelection(restored)).toEqual({ anchor: 2, head: 5 });
});

it("opens the full-screen sidebar on mobile with Send above the keyboard", async () => {
  device.mobile = true;
  Object.defineProperty(window, "visualViewport", {
    configurable: true,
    value: {
      height: 600,
      offsetTop: 40,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    },
  });

  renderHarness();
  await waitForComposerEditor();
  await expand();

  const tab = await composeTabButton();
  expect(tab).toHaveAttribute("aria-pressed", "true");
  const panel = screen.getByRole("dialog", { name: "Viewer panel" });
  expect(panel).toHaveClass("max-md:!w-full");
  expect(panel).toHaveClass("h-[var(--app-vvh,100dvh)]");
  expect(panel).toHaveAttribute("data-open", "true");

  const body = document.querySelector("[data-compose-tab]") as HTMLElement | null;
  expect(body).not.toBeNull();
  // The viewer sheet sizes itself to `--app-vvh` inside the keyboard-aware
  // shell, so the Compose body fills its host below the tab bar
  // without a separate fixed `top` or animating `top`.
  expect(body!.closest("[data-compose-tab-host]")).not.toBeNull();
  expect(body).toHaveClass("h-full");
  expect(body!.style.top).toBe("");

  const bar = document.querySelector("[data-compose-action-bar]") as HTMLElement | null;
  expect(bar).not.toBeNull();
  expect(within(bar!).getByRole("button", { name: "Send" })).toBeInTheDocument();
  expect(within(bar!).getByRole("button", { name: "Collapse" })).toBeInTheDocument();
});

it("mobile Collapse closes the full-screen sidebar and focuses the inline composer", async () => {
  device.mobile = true;
  Object.defineProperty(window, "visualViewport", {
    configurable: true,
    value: {
      height: 600,
      offsetTop: 0,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    },
  });

  renderHarness();
  const composer = await waitForComposerEditor();
  replaceComposerText(composer, "mobile draft");

  await expand();
  const editor = await composeEditor();
  replaceComposerText(editor, "edited on mobile");
  act(() => {
    const view = editorViewFor(editor)!;
    view.dispatch({ selection: { anchor: 3, head: 9 } });
  });

  const bar = document.querySelector(
    "[data-compose-action-bar]",
  ) as HTMLElement | null;
  fireEvent.click(within(bar!).getByRole("button", { name: "Collapse" }));

  await waitFor(() =>
    expect(
      screen.queryByRole("dialog", { name: "Viewer panel" }),
    ).not.toBeInTheDocument(),
  );
  expect(
    screen.queryByRole("button", { name: "Compose" }),
  ).not.toBeInTheDocument();

  const restored = screen.getByRole("textbox");
  await waitForEditor(restored);
  expect(composerText(restored)).toBe("edited on mobile");
  expect(composerSelection(restored)).toEqual({ anchor: 3, head: 9 });
  await waitFor(() => expect(restored).toHaveFocus());
});

it("queues mobile Collapse through the blur composition commit", async () => {
  device.mobile = true;
  Object.defineProperty(window, "visualViewport", {
    configurable: true,
    value: {
      height: 600,
      offsetTop: 0,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    },
  });

  renderHarness();
  await waitForComposerEditor();
  await expand();
  const editor = await composeEditor();
  const bar = document.querySelector(
    "[data-compose-action-bar]",
  ) as HTMLElement;

  fireEvent.compositionStart(editor);
  fireEvent.blur(editor);
  fireEvent.click(within(bar).getByRole("button", { name: "Collapse" }));

  expect(screen.getByRole("dialog", { name: "Viewer panel" })).toBeInTheDocument();
  await waitFor(() =>
    expect(
      screen.queryByRole("dialog", { name: "Viewer panel" }),
    ).not.toBeInTheDocument(),
  );
});

it("mobile Send closes the full-screen sidebar and leaves focus on the inline composer", async () => {
  device.mobile = true;
  Object.defineProperty(window, "visualViewport", {
    configurable: true,
    value: {
      height: 600,
      offsetTop: 0,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    },
  });
  const onSend = vi.fn();

  renderHarness({ onSend });
  const composer = await waitForComposerEditor();
  replaceComposerText(composer, "send from the phone");

  await expand();
  await composeEditor();
  const bar = document.querySelector(
    "[data-compose-action-bar]",
  ) as HTMLElement | null;
  fireEvent.click(within(bar!).getByRole("button", { name: "Send" }));

  expect(onSend).toHaveBeenCalledExactlyOnceWith("send from the phone");
  await waitFor(() =>
    expect(
      screen.queryByRole("dialog", { name: "Viewer panel" }),
    ).not.toBeInTheDocument(),
  );
  expect(
    screen.queryByRole("button", { name: "Compose" }),
  ).not.toBeInTheDocument();

  const restored = screen.getByRole("textbox");
  await waitForEditor(restored);
  expect(composerText(restored)).toBe("");
  await waitFor(() => expect(restored).toHaveFocus());
});

it("keeps the learner's panel width when Send returns the Compose tab to Activity", async () => {
  const onSend = vi.fn();
  Object.defineProperty(window, "innerWidth", {
    configurable: true,
    value: 1440,
  });
  vi.spyOn(window, "requestAnimationFrame").mockImplementation(
    (callback: FrameRequestCallback) => {
      callback(0);
      return 1;
    },
  );

  renderHarness({ onSend, defaultWidth: 440 });
  const composer = await waitForComposerEditor();
  replaceComposerText(composer, "send from desktop");

  await expand();
  const panel = await screen.findByRole("dialog", { name: "Viewer panel" });
  const width = () =>
    document.documentElement.style.getPropertyValue("--viewer-width");

  // Start on Activity, the view Send returns to. Before any drag, it already
  // uses the input view's width.
  fireEvent.click(within(panel).getByRole("button", { name: "Activity" }));
  await composeTabButton();
  await waitFor(() => expect(width()).toBe("440px"));

  // Drag the one handle, then see that both views stay on that edge.
  fireEvent.pointerDown(
    screen.getByRole("separator", { name: "Resize viewer" }),
    { button: 0, clientX: 800 },
  );
  fireEvent.pointerMove(window, { clientX: 800 });
  fireEvent.pointerUp(window);
  expect(width()).toBe("640px");
  expect(window.localStorage.getItem("dt:viewer-width")).toBe("640");

  // Another surface (the reader, a second panel) may have written the shared
  // var in the meantime; focusing Compose must still return to the edge the
  // learner chose, not inherit that value.
  document.documentElement.style.setProperty("--viewer-width", "900px");
  fireEvent.click(within(panel).getByRole("button", { name: "Compose" }));
  await composeEditor();
  expect(width()).toBe("640px");

  const bar = document.querySelector(
    "[data-compose-action-bar]",
  ) as HTMLElement | null;
  fireEvent.click(within(bar!).getByRole("button", { name: "Send" }));

  expect(onSend).toHaveBeenCalledExactlyOnceWith("send from desktop");
  await waitFor(() =>
    expect(
      screen.queryByRole("button", { name: "Compose" }),
    ).not.toBeInTheDocument(),
  );
  expect(panel).toHaveAttribute("data-open", "true");
  expect(width()).toBe("640px");
});
