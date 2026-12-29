// MIT-licensed project file (not derived from DeepTutor sources).
import { createRef } from "react";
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
  ComposeTabContext,
  type ComposeTabContextValue,
} from "@/components/chat/home/ComposeTabContext";
import SessionViewerPanel, {
  type SessionViewerPanelHandle,
} from "@/components/chat/home/SessionViewerPanel";
import FollowupChatComposer from "@/components/quiz/FollowupChatComposer";
import {
  QuizFollowupProvider,
  type QuizFollowupTabContext,
} from "@/context/QuizFollowupContext";
import { initI18n } from "@/i18n/init";
import { invalidateAuthStatusCache } from "@/lib/auth";
import { buildSessionActivity } from "@/lib/session-activity";
import type { SessionSummary } from "@/lib/session-api";
import {
  composerText,
  editorViewFor,
  replaceComposerText,
} from "./helpers/composer-editor";
import { jsonResponse, stubFetch } from "@/tests/helpers/boundary";

initI18n("en");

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
    followupSessionId: null,
    language: "en",
    tabLabel: "Dito",
    sideChat: {
      parentSessionId: "session-a",
      leafMessageId: null,
      sourceMessageId: null,
      responder: { kind: "dito" },
    },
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

/** The panel enters (and stops being inert) one frame after it opens. */
async function waitForPanelOpen() {
  await waitFor(() =>
    expect(
      screen.getByRole("dialog", { name: "Viewer panel" }),
    ).toHaveAttribute("data-open", "true"),
  );
}

beforeEach(() => {
  window.localStorage.clear();
  invalidateAuthStatusCache();
  stubFetch((req) => {
    if (req.pathname === "/api/auth/status" && req.method === "GET") {
      return jsonResponse({ enabled: false, authenticated: true, user_id: "u1" });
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

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  window.localStorage.clear();
});

describe("follow-up composer Compose tab", () => {
  it("forwards the panel's Compose tab to the composer and opens it for its own thread", async () => {
    const host = document.createElement("div");
    document.body.appendChild(host);
    try {
      const closed = composeContext();
      const { rerender } = render(
        <QuizFollowupProvider>
          <ComposeTabContext.Provider value={closed}>
            <FollowupChatComposer context={followupContext()} />
          </ComposeTabContext.Provider>
        </QuizFollowupProvider>,
      );

      fireEvent.click(await screen.findByRole("button", { name: "Expand editor" }));
      expect(closed.openComposeTab).toHaveBeenCalledWith("followup:q1");

      const opened = composeContext({
        open: true,
        owner: "followup:q1",
        active: true,
        host,
      });
      rerender(
        <QuizFollowupProvider>
          <ComposeTabContext.Provider value={opened}>
            <FollowupChatComposer context={followupContext()} />
          </ComposeTabContext.Provider>
        </QuizFollowupProvider>,
      );

      await editorIn(host);
    } finally {
      host.remove();
    }
  });

  it("does not claim a Compose tab another composer owns", async () => {
    const host = document.createElement("div");
    document.body.appendChild(host);
    try {
      const compose = composeContext({
        open: true,
        owner: "main",
        active: true,
        host,
      });
      const { container } = render(
        <QuizFollowupProvider>
          <ComposeTabContext.Provider value={compose}>
            <FollowupChatComposer context={followupContext()} />
          </ComposeTabContext.Provider>
        </QuizFollowupProvider>,
      );

      // The follow-up composer stays inline instead of portaling into main's host.
      await editorIn(container);
      expect(within(host).queryAllByRole("textbox")).toHaveLength(0);
    } finally {
      host.remove();
    }
  });

  it("opens and closes the real panel's Compose tab without unmounting the follow-up draft", async () => {
    const ref = createRef<SessionViewerPanelHandle>();
    render(
      <QuizFollowupProvider>
        <SessionViewerPanel
          ref={ref}
          open
          sessionId="session-a"
          sessionKey="session-a"
          activity={buildSessionActivity([])}
          onClose={() => {}}
          onAutoOpen={() => {}}
        />
      </QuizFollowupProvider>,
    );

    act(() => ref.current?.openSideChatTab());
    await waitForPanelOpen();
    const panel = screen.getByRole("dialog", { name: "Viewer panel" });
    const inline = await editorIn(panel);
    replaceComposerText(inline, "draft in the follow-up");

    fireEvent.click(within(panel).getByRole("button", { name: "Expand editor" }));
    expect(
      screen.getByRole("button", { name: "Compose" }),
    ).toHaveAttribute("aria-pressed", "true");
    const host = await composeHost();
    const expanded = await editorIn(host);
    expect(composerText(expanded)).toBe("draft in the follow-up");
    // The tab body stays mounted behind the Compose tab, so its state (and
    // the caret that belongs to it) survives the round trip.
    expect(panel.querySelector('[aria-hidden="true"]')).not.toBeNull();

    act(() => ref.current?.closeComposeTab());
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: "Compose" })).not.toBeInTheDocument(),
    );
    const restored = await editorIn(panel);
    expect(composerText(restored)).toBe("draft in the follow-up");
  });

  it("closes the Compose tab when its follow-up tab closes from the tab bar", async () => {
    const ref = createRef<SessionViewerPanelHandle>();
    render(
      <QuizFollowupProvider>
        <SessionViewerPanel
          ref={ref}
          open
          sessionId="session-a"
          sessionKey="session-a"
          activity={buildSessionActivity([])}
          onClose={() => {}}
          onAutoOpen={() => {}}
        />
      </QuizFollowupProvider>,
    );

    act(() => ref.current?.openSideChatTab());
    await waitForPanelOpen();
    const panel = screen.getByRole("dialog", { name: "Viewer panel" });
    await editorIn(panel);
    fireEvent.click(within(panel).getByRole("button", { name: "Expand editor" }));
    await editorIn(await composeHost());
    expect(
      screen.getByRole("button", { name: "Compose" }),
    ).toHaveAttribute("aria-pressed", "true");

    // The thread goes away, taking its composer with it. The empty Compose
    // tab must not be left behind.
    const followupTab = screen.getByRole("button", {
      name: "Dito",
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
    expect(document.querySelector("[data-compose-tab-host]")).toBeNull();
    expect(screen.getByRole("button", { name: "Activity" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });

  it("closes the Compose tab when closeSideChatThread closes its underlay", async () => {
    const ref = createRef<SessionViewerPanelHandle>();
    render(
      <QuizFollowupProvider>
        <SessionViewerPanel
          ref={ref}
          open
          sessionId="session-a"
          sessionKey="session-a"
          activity={buildSessionActivity([])}
          onClose={() => {}}
          onAutoOpen={() => {}}
        />
      </QuizFollowupProvider>,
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
    await waitForPanelOpen();
    const panel = screen.getByRole("dialog", { name: "Viewer panel" });
    await editorIn(panel);
    fireEvent.click(within(panel).getByRole("button", { name: "Expand editor" }));
    await editorIn(await composeHost());
    expect(
      screen.getByRole("button", { name: "Compose" }),
    ).toHaveAttribute("aria-pressed", "true");

    act(() => ref.current?.closeSideChatThread("thread-1"));

    await waitFor(() =>
      expect(
        screen.queryByRole("button", { name: "Compose" }),
      ).not.toBeInTheDocument(),
    );
    expect(document.querySelector("[data-compose-tab-host]")).toBeNull();
    expect(screen.getByRole("button", { name: "Activity" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });
});
