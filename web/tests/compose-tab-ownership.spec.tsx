// MIT-licensed project file (not derived from DeepTutor sources).
import { createRef, useRef, useState, type RefObject } from "react";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  noComposeTab,
  type ComposeTabState,
} from "@/components/chat/home/ComposeTabContext";
import { ComposerInput } from "@/components/chat/home/ComposerInput";
import SessionViewerPanel, {
  type SessionViewerPanelHandle,
} from "@/components/chat/home/SessionViewerPanel";
import {
  QuizFollowupProvider,
  type QuizFollowupTabContext,
} from "@/context/QuizFollowupContext";
import { initI18n } from "@/i18n/init";
import { invalidateAuthStatusCache } from "@/lib/auth";
import { buildSessionActivity } from "@/lib/session-activity";
import {
  composerText,
  editorViewFor,
  replaceComposerText,
  waitForEditor,
} from "./helpers/composer-editor";
import { authSettled, signedIn } from "@/tests/helpers/auth-status";
import { jsonResponse, stubFetch } from "@/tests/helpers/boundary";
import { installBrowserDatabase } from "@/tests/helpers/browser-database";
import { leaveDraftStore } from "@/tests/helpers/draft-store";

initI18n("en");

// Controllable matchMedia so real `useDevice()` switches between mobile and desktop.
const viewport = { isMobile: false };
const mediaListeners = new Set<() => void>();
Object.defineProperty(window, "matchMedia", {
  configurable: true,
  writable: true,
  value: (query: string) => ({
    media: query,
    get matches() {
      if (query.includes("max-width")) return viewport.isMobile;
      if (query.includes("min-width")) return !viewport.isMobile;
      return false;
    },
    onchange: null,
    addEventListener: (_event: string, listener: () => void) => {
      mediaListeners.add(listener);
    },
    removeEventListener: (_event: string, listener: () => void) => {
      mediaListeners.delete(listener);
    },
    addListener: (listener: () => void) => mediaListeners.add(listener),
    removeListener: (listener: () => void) => mediaListeners.delete(listener),
    dispatchEvent: () => true,
  }),
});

function setMobileViewport(mobile: boolean) {
  viewport.isMobile = mobile;
  for (const listener of mediaListeners) listener();
}

const originalVisualViewport = Object.getOwnPropertyDescriptor(
  window,
  "visualViewport",
);

function setVisualViewport(inset: number) {
  Object.defineProperty(window, "visualViewport", {
    configurable: true,
    value: { height: window.innerHeight - inset, scale: 1 },
  });
}

interface HarnessProps {
  viewerRef: RefObject<SessionViewerPanelHandle | null>;
}

const mainCounts = {
  attachments: 0,
  knowledge: 0,
  chatHistory: 0,
  myAgents: 0,
  questionBank: 0,
  persona: 0,
};

function FocusHarness() {
  const [composeTab, setComposeTab] = useState<ComposeTabState>(noComposeTab);
  const [host, setHost] = useState<HTMLDivElement | null>(null);
  const textareaRef = useRef<HTMLElement | null>(null);
  const closeCompose = () => setComposeTab(noComposeTab);

  return (
    <>
      <div data-testid="main-composer">
        <ComposerInput
          textareaRef={textareaRef}
          canSendEmpty={false}
          onSend={() => {}}
          onInputChange={() => {}}
          onPaste={() => {}}
          selectedCounts={mainCounts}
          knowledgeAvailable={false}
          personaAvailable={false}
          onSelectAttach={() => {}}
          onSelectHistoryPicker={() => {}}
          onSelectQuestionBankPicker={() => {}}
          onSelectPersonaPicker={() => {}}
          composeTab={composeTab}
          composeTabHost={host}
          onOpenComposeTab={() =>
            setComposeTab({ open: true, owner: "main", active: true })
          }
          onCloseComposeTab={closeCompose}
          onCloseComposePanel={closeCompose}
        />
      </div>
      <div data-compose-tab-host ref={setHost} />
      <button type="button" onClick={closeCompose}>
        Close Compose
      </button>
    </>
  );
}

/** The chat page's inline composer beside the real panel, wired the way
 *  ChatWorkspace wires them. */
function Harness({ viewerRef }: HarnessProps) {
  const [open, setOpen] = useState(false);
  const [composeTab, setComposeTab] = useState<ComposeTabState>(noComposeTab);
  const [host, setHost] = useState<HTMLDivElement | null>(null);
  const textareaRef = useRef<HTMLElement | null>(null);
  const openComposeTab = () => {
    setOpen(true);
    viewerRef.current?.openComposeTab();
  };
  const closeComposeTab = () => {
    viewerRef.current?.closeComposeTab();
  };
  const closeViewerPanel = () => {
    viewerRef.current?.closeComposeTab();
    setOpen(false);
  };

  return (
    <QuizFollowupProvider>
      <div data-testid="main-composer">
        <ComposerInput
          textareaRef={textareaRef}
          canSendEmpty={false}
          onSend={() => {}}
          onInputChange={() => {}}
          onPaste={() => {}}
          selectedCounts={mainCounts}
          knowledgeAvailable={false}
          personaAvailable={false}
          onSelectAttach={() => {}}
          onSelectHistoryPicker={() => {}}
          onSelectQuestionBankPicker={() => {}}
          onSelectPersonaPicker={() => {}}
          draftSessionId="conv-a"
          composeTab={composeTab}
          composeTabHost={host}
          onOpenComposeTab={openComposeTab}
          onCloseComposeTab={closeComposeTab}
          onCloseComposePanel={closeViewerPanel}
        />
      </div>
      <SessionViewerPanel
        ref={viewerRef}
        open={open}
        sessionId="conv-a"
        sessionKey="conv-a"
        activity={buildSessionActivity([])}
        onClose={closeViewerPanel}
        onAutoOpen={() => setOpen(true)}
        onComposeTabStateChange={setComposeTab}
        composeTabHostRef={setHost}
      />
    </QuizFollowupProvider>
  );
}

function followupContext(): QuizFollowupTabContext {
  return {
    questionKey: "q1",
    question: {
      question_id: "q1",
      question: "What is 2 + 2?",
      question_type: "choice",
      options: { A: "3", B: "4" },
      correct_answer: "B",
      explanation: "",
      difficulty: "easy",
    },
    userAnswer: "4",
    isCorrect: true,
    answerImages: [],
    aiJudgment: "",
    parentQuizSessionId: null,
    notebookEntryId: null,
    followupSessionId: null,
    language: "en",
    tabLabel: "Q1 follow-up",
  };
}

/** Wait for a CodeMirror composer inside one container. */
async function editorIn(container: HTMLElement): Promise<HTMLElement> {
  let element: HTMLElement | null = null;
  await waitFor(
    () => {
      element =
        within(container)
          .queryAllByRole("textbox")
          .find((candidate) => editorViewFor(candidate) !== null) ?? null;
      expect(element).not.toBeNull();
    },
    { timeout: 5000 },
  );
  return element as unknown as HTMLElement;
}

async function composeHost(): Promise<HTMLElement> {
  return await waitFor(() => {
    const node = document.querySelector("[data-compose-tab-host]");
    expect(node).not.toBeNull();
    return node as HTMLElement;
  });
}

beforeEach(() => {
  setMobileViewport(false);
  window.localStorage.clear();
  invalidateAuthStatusCache();
  // Unsent drafts go to the real store, over a stand-in browser database.
  installBrowserDatabase();
  stubFetch((req) => {
    if (req.pathname === "/api/auth/status" && req.method === "GET") {
      return jsonResponse(signedIn());
    }
    if (/^\/api\/sessions\/[^/]+\/threads$/.test(req.pathname) && req.method === "GET") {
      return jsonResponse({ threads: [] });
    }
    if (req.pathname === "/api/knowledge/bases" && req.method === "GET") {
      return jsonResponse({ knowledge_bases: [] });
    }
    if (req.pathname === "/api/llm/options" && req.method === "GET") {
      return jsonResponse({ options: [] });
    }
    if (req.pathname === "/api/settings/subagents" && req.method === "GET") {
      return jsonResponse({ subagents: [] });
    }
    return undefined;
  });
});

afterEach(async () => {
  cleanup();
  await leaveDraftStore();
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  if (originalVisualViewport) {
    Object.defineProperty(window, "visualViewport", originalVisualViewport);
  } else {
    Reflect.deleteProperty(window, "visualViewport");
  }
  window.localStorage.clear();
});

describe("Compose tab ownership", () => {
  it("moves the Compose tab to a follow-up without pulling the caret back to main", async () => {
    const viewerRef = createRef<SessionViewerPanelHandle>();
    // Finish the harness panel's mount animation independently of whether
    // The inline editor is mounted even while the Compose tab owns focus.
    vi.useFakeTimers({
      toFake: ["requestAnimationFrame", "cancelAnimationFrame"],
    });
    render(<Harness viewerRef={viewerRef} />);
    await act(async () => {
      vi.advanceTimersToNextFrame();
      vi.advanceTimersToNextFrame();
    });
    vi.useRealTimers();
    // The page learns its account before the learner types.
    await authSettled();

    const mainContainer = screen.getByTestId("main-composer");
    const mainInline = await editorIn(mainContainer);
    await act(async () => replaceComposerText(mainInline, "main draft"));

    // Main expands: the draft and caret move into the Compose tab.
    fireEvent.click(
      screen.getByRole("button", { name: "Expand editor" }),
    );
    const mainHost = await composeHost();
    const mainCompose = await editorIn(mainHost);
    expect(composerText(mainCompose)).toBe("main draft");
    await waitFor(() => expect(mainCompose).toHaveFocus());

    // A follow-up tab opens inside the panel. Main still owns the tab, so it
    // keeps showing the summary while the panel displays the follow-up.
    act(() => viewerRef.current?.openQuizFollowupTab(followupContext()));
    const panel = screen.getByRole("dialog", { name: "Viewer panel" });
    fireEvent.click(
      within(panel).getByRole("button", { name: "Q1 follow-up" }),
    );
    // Still main's tab, just not the visible one: the draft stays there.
    expect(
      within(mainContainer).getByRole("button", {
        name: /main draft.*Editing in the side panel/,
      }),
    ).toBeInTheDocument();
    await editorIn(panel);

    // Expanding from the follow-up moves ownership of the same tab.
    fireEvent.click(
      within(panel).getByRole("button", { name: "Expand editor" }),
    );
    const followupHost = await composeHost();
    const followupCompose = await editorIn(followupHost);

    // The caret stays in the Compose editor the user expanded, not in the
    // inline composer that just remounted behind the sidebar.
    await waitFor(() => expect(followupCompose).toHaveFocus());
    const mainInlineAgain = await editorIn(mainContainer);
    await waitForEditor(mainInlineAgain);
    expect(mainInlineAgain).not.toHaveFocus();

    // Keystrokes land in the follow-up draft; main's draft came back to its
    // own inline composer untouched.
    await act(async () => replaceComposerText(followupCompose, "follow-up draft"));
    expect(composerText(followupCompose)).toBe("follow-up draft");
    expect(composerText(mainInlineAgain)).toBe("main draft");

    // Closing the tab hands the follow-up its draft, and main — which no
    // longer owned the tab — must not take the caret back.
    act(() => viewerRef.current?.closeComposeTab());
    await waitFor(() =>
      expect(
        screen.queryByRole("button", { name: "Compose" }),
      ).not.toBeInTheDocument(),
    );
    const followupRestored = await editorIn(panel);
    await waitForEditor(followupRestored);
    expect(composerText(followupRestored)).toBe("follow-up draft");
    await waitFor(() => expect(followupRestored).toHaveFocus());
    expect(mainInlineAgain).not.toHaveFocus();
  });

  it.each([
    { mobile: true, inset: 300, focuses: false },
    { mobile: true, inset: 0, focuses: true },
    { mobile: false, inset: 300, focuses: true },
  ])(
    "closing Compose: mobile=$mobile inset=$inset returns focus=$focuses",
    async ({ mobile, inset, focuses }) => {
      setMobileViewport(mobile);
      render(<FocusHarness />);
      await authSettled();
      const mainContainer = screen.getByTestId("main-composer");
      fireEvent.click(screen.getByRole("button", { name: "Expand editor" }));
      const panelHost = document.querySelector(
        "[data-compose-tab-host]",
      ) as HTMLElement;
      const panelEditor = await editorIn(panelHost);
      await waitFor(() => expect(panelEditor).toHaveFocus());

      setVisualViewport(inset);
      const focus = vi.spyOn(HTMLElement.prototype, "focus");
      fireEvent.click(screen.getByRole("button", { name: "Close Compose" }));
      const restored = await editorIn(mainContainer);
      // Flush the existing hand-back frame before asserting the absence of focus.
      await act(async () => {
        await new Promise<void>((resolve) =>
          requestAnimationFrame(() => resolve()),
        );
      });
      expect(focus.mock.contexts.includes(restored)).toBe(focuses);
      if (focuses) expect(restored).toHaveFocus();

      if (!focuses) {
        // Dismissing the keyboard must not resurrect the skipped hand-back.
        setVisualViewport(0);
        await act(async () => {
          window.dispatchEvent(new Event("resize"));
          await new Promise<void>((resolve) =>
            requestAnimationFrame(() => resolve()),
          );
        });
        expect(focus.mock.contexts.includes(restored)).toBe(false);
      }
    },
  );
});
