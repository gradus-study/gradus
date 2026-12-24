// MIT-licensed project file (not derived from DeepTutor sources).

import { createRef, useState } from "react";
import { createPortal } from "react-dom";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import {
  ComposeTabContext,
  type ComposeTabContextValue,
} from "@/components/chat/home/ComposeTabContext";
import SessionViewerPanel, {
  type SessionViewerPanelHandle,
} from "@/components/chat/home/SessionViewerPanel";
import type { QuizFollowupTabContext } from "@/context/QuizFollowupContext";
import { buildSessionActivity } from "@/lib/session-activity";
import type { SessionSummary } from "@/lib/session-api";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

vi.mock("@/components/tasks/TaskPanelSection", () => ({
  default: () => null,
}));

vi.mock("@/hooks/useDevice", () => ({
  useDevice: () => ({
    device: "desktop",
    isMobile: false,
    isTablet: false,
    isDesktop: true,
    isCompact: false,
  }),
}));

vi.mock("@/lib/session-api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/session-api")>()),
  listSessionThreads: vi.fn(async () => []),
}));

const composer = vi.hoisted(() => ({
  props: null as Record<string, unknown> | null,
}));

vi.mock("@/components/chat/home/StandaloneComposer", () => ({
  default: (props: Record<string, unknown>) => {
    composer.props = props;
    return null;
  },
}));

const controller = vi.hoisted(() => ({
  sendMessage: vi.fn(),
  updateThread: vi.fn(),
  cancelTurn: vi.fn(),
  submitAskUserReply: vi.fn(),
}));

vi.mock("@/context/QuizFollowupContext", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/context/QuizFollowupContext")>()),
  useQuizFollowupController: () => controller,
  useFollowupThread: () => ({
    sessionId: null,
    messages: [],
    isStreaming: false,
    error: null,
    resourceSelection: { skills: [], mcp: [] },
  }),
}));

// A stand-in follow-up body that uses the panel's Compose context the way
// FollowupChatComposer does, while keeping a local draft we can observe.
vi.mock("@/components/quiz/QuizFollowupTabBody", async () => {
  const React = await import("react");
  const { useComposeTab } = await import(
    "@/components/chat/home/ComposeTabContext"
  );
  function Probe({ context }: { context: QuizFollowupTabContext }) {
    const compose = useComposeTab();
    const [draft, setDraft] = useState("");
    const expanded =
      compose?.open === true && compose.owner === `followup:${context.questionKey}`;
    return (
      <div>
        <textarea
          aria-label="Probe editor"
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
        />
        <button
          type="button"
          onClick={() => compose?.openComposeTab(`followup:${context.questionKey}`)}
        >
          Expand editor
        </button>
        {expanded && compose.host
          ? createPortal(
              <textarea
                aria-label="Probe compose"
                value={draft}
                onChange={(event) => setDraft(event.target.value)}
              />,
              compose.host,
            )
          : null}
      </div>
    );
  }
  return { default: Probe };
});

const { default: FollowupChatComposer } = await import(
  "@/components/quiz/FollowupChatComposer"
);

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

function composeContext(
  overrides: Partial<ComposeTabContextValue> = {},
): ComposeTabContextValue {
  return {
    open: false,
    owner: null,
    active: false,
    host: null,
    openComposeTab: vi.fn(),
    closeComposeTab: vi.fn(),
    closePanel: vi.fn(),
    ...overrides,
  };
}

/** The panel enters (and stops being inert) one frame after it opens. */
async function waitForPanelOpen() {
  await waitFor(() =>
    expect(
      screen.getByRole("dialog", { name: "Viewer panel" }),
    ).toHaveAttribute("data-open", "true"),
  );
}

afterEach(() => {
  cleanup();
  composer.props = null;
});

describe("follow-up composer Compose tab", () => {
  it("forwards the panel's Compose tab to the composer and opens it for its own thread", () => {
    const host = document.createElement("div");
    const compose = composeContext({
      open: true,
      owner: "followup:q1",
      active: true,
      host,
    });
    render(
      <ComposeTabContext.Provider value={compose}>
        <FollowupChatComposer context={followupContext()} />
      </ComposeTabContext.Provider>,
    );

    expect(composer.props?.composeTab).toEqual({
      open: true,
      owner: "followup:q1",
      active: true,
    });
    expect(composer.props?.composeOwner).toBe("followup:q1");
    expect(composer.props?.composeTabHost).toBe(host);
    act(() => (composer.props?.onOpenComposeTab as () => void)());
    expect(compose.openComposeTab).toHaveBeenCalledWith("followup:q1");
  });

  it("does not claim a Compose tab another composer owns", () => {
    const compose = composeContext({ open: true, owner: "main", active: true });
    render(
      <ComposeTabContext.Provider value={compose}>
        <FollowupChatComposer context={followupContext()} />
      </ComposeTabContext.Provider>,
    );

    // A tab owned elsewhere is still reported: this composer must know the
    // draft moved instead of treating it as a close.
    expect(composer.props?.composeTab).toEqual({
      open: true,
      owner: "main",
      active: true,
    });
  });

  it("opens and closes the real panel's Compose tab without unmounting the follow-up draft", async () => {
    const ref = createRef<SessionViewerPanelHandle>();
    render(
      <SessionViewerPanel
        ref={ref}
        open
        sessionId="session-a"
        sessionKey="session-a"
        activity={buildSessionActivity([])}
        onClose={() => {}}
        onAutoOpen={() => {}}
      />,
    );

    act(() => ref.current?.openQuizFollowupTab(followupContext()));
    const inline = await screen.findByLabelText("Probe editor");
    fireEvent.change(inline, { target: { value: "draft in the follow-up" } });
    await waitFor(() =>
      expect(screen.getByRole("dialog", { name: "Viewer panel" })).toHaveAttribute(
        "data-open",
        "true",
      ),
    );

    fireEvent.click(screen.getByRole("button", { name: "Expand editor" }));
    expect(
      screen.getByRole("button", { name: "Compose" }),
    ).toHaveAttribute("aria-pressed", "true");
    expect(await screen.findByLabelText("Probe compose")).toHaveValue(
      "draft in the follow-up",
    );
    // The tab body stays mounted behind the Compose tab, so its state (and
    // the caret that belongs to it) survives the round trip.
    expect(inline.closest('[aria-hidden="true"]')).not.toBeNull();

    act(() => ref.current?.closeComposeTab());
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: "Compose" })).not.toBeInTheDocument(),
    );
    expect(screen.getByLabelText("Probe editor")).toHaveValue(
      "draft in the follow-up",
    );
  });

  it("closes the Compose tab when its follow-up tab closes from the tab bar", async () => {
    const ref = createRef<SessionViewerPanelHandle>();
    render(
      <SessionViewerPanel
        ref={ref}
        open
        sessionId="session-a"
        sessionKey="session-a"
        activity={buildSessionActivity([])}
        onClose={() => {}}
        onAutoOpen={() => {}}
      />,
    );

    act(() => ref.current?.openQuizFollowupTab(followupContext()));
    await screen.findByLabelText("Probe editor");
    await waitForPanelOpen();
    fireEvent.click(screen.getByRole("button", { name: "Expand editor" }));
    await screen.findByLabelText("Probe compose");
    expect(
      screen.getByRole("button", { name: "Compose" }),
    ).toHaveAttribute("aria-pressed", "true");

    // The thread goes away, taking its composer with it. The empty Compose
    // tab must not be left behind.
    const followupTab = screen.getByRole("button", {
      name: "Q1 follow-up",
    }).parentElement;
    expect(followupTab).not.toBeNull();
    fireEvent.click(
      within(followupTab as HTMLElement).getByRole("button", {
        name: "Close tab",
      }),
    );

    await waitFor(() =>
      expect(
        screen.queryByRole("button", { name: "Compose" }),
      ).not.toBeInTheDocument(),
    );
    expect(screen.queryByLabelText("Probe compose")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Activity" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });

  it("closes the Compose tab when closeSideChatThread closes its underlay", async () => {
    const ref = createRef<SessionViewerPanelHandle>();
    render(
      <SessionViewerPanel
        ref={ref}
        open
        sessionId="session-a"
        sessionKey="session-a"
        activity={buildSessionActivity([])}
        onClose={() => {}}
        onAutoOpen={() => {}}
      />,
    );

    const thread: SessionSummary = {
      id: "thread-1",
      session_id: "thread-1",
      title: "Why fork returns twice",
      created_at: 1,
      updated_at: 1,
      message_count: 0,
      last_message: "",
      preferences: { parent_session_id: "session-a" },
    };
    act(() => ref.current?.openSideChatThread(thread));
    await screen.findByLabelText("Probe editor");
    await waitForPanelOpen();
    fireEvent.click(screen.getByRole("button", { name: "Expand editor" }));
    await screen.findByLabelText("Probe compose");
    expect(
      screen.getByRole("button", { name: "Compose" }),
    ).toHaveAttribute("aria-pressed", "true");

    act(() => ref.current?.closeSideChatThread("thread-1"));

    await waitFor(() =>
      expect(
        screen.queryByRole("button", { name: "Compose" }),
      ).not.toBeInTheDocument(),
    );
    expect(screen.queryByLabelText("Probe compose")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Activity" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });
});
