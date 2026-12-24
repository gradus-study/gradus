// Modified by the Gradus project, 2026.
import { StrictMode, useCallback, useEffect } from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  ChatStateAdapterProvider,
  useChatStateAdapter,
} from "@/features/chat/ChatStateAdapter";
import {
  learningDraftConfiguration,
  useLearningMode,
} from "@/features/chat/learning/useLearningMode";
import { setPendingPrompt } from "@/lib/pending-prompt";
import { MASTERY_OPENING_SCOPE } from "@/lib/mastery-mode";
import { initI18n } from "@/i18n/init";

initI18n("en");
const mocks = vi.hoisted(() => ({
  refresh: vi.fn(),
  revision: 0,
  topic: vi.fn(),
  getSession: vi.fn(),
  replace: vi.fn(),
  requests: [] as Record<string, unknown>[],
  emit: undefined as
    undefined | ((event: Record<string, unknown>) => void),
}));
vi.mock("next/navigation", () => ({ useRouter: () => ({ replace: mocks.replace, push: mocks.replace }) }));
vi.mock("@/lib/learning-api", () => ({
  fetchMasteryTopic: mocks.topic,
  setMasterySessionMode: async () => ({}),
}));
vi.mock("@/lib/course-api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/course-api")>()),
  getCourseSession: async () => ({ binding: null, course: null, proposals: [] }),
}));
vi.mock("@/lib/session-api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/session-api")>()),
  getSession: mocks.getSession,
}));
vi.mock("@/hooks/useMasteryPathActivity", () => ({
  useMasteryPathActivity: () => ({
    revision: mocks.revision,
    refresh: mocks.refresh,
  }),
}));
vi.mock("@/features/chat/transport/UnifiedTurnClient", () => ({
  UnifiedTurnClient: class {
    connected = true;
    constructor(emit: typeof mocks.emit) {
      mocks.emit = emit;
    }
    connect() {}
    disconnect() {}
    setResumeState() {}
    send(message: Record<string, unknown>) {
      mocks.requests.push(message);
    }
    sendAwaitingAck(message: Record<string, unknown>) {
      mocks.requests.push(message);
      return Promise.resolve(true);
    }
  },
}));
function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: Error) => void;
  const promise = new Promise<T>((yes, no) => {
    resolve = yes;
    reject = no;
  });
  return { promise, resolve, reject };
}
const topic = (pathId: string) => ({
  path_id: pathId,
  path_revision: 1,
  sources: [],
  next: { knowledge_point_id: "", knowledge_point_name: "" },
  map: {
    complete: false,
    modules: [],
    counts: { mastered: 0, learning: 0, new: 0, total: 0 },
  },
});

/** The chat page's part: open the route's conversation, then learning mode. */
function Harness({
  pathId,
  sessionId,
}: {
  pathId: string;
  sessionId?: string;
}) {
  const { state, sendMessage, newSession, loadSession } = useChatStateAdapter();
  useEffect(() => {
    // The page shows a failed load itself; here it only must not open.
    if (sessionId) loadSession(sessionId).catch(() => undefined);
    else newSession(learningDraftConfiguration({ pathId, kind: "outline" }));
  }, [loadSession, newSession, pathId, sessionId]);
  const sessionLoading = Boolean(sessionId && state.sessionId !== sessionId);
  const submit = useCallback(
    (content: string) => {
      if (state.isStreaming) return false;
      sendMessage(content);
      return true;
    },
    [sendMessage, state.isStreaming],
  );
  const learning = useLearningMode({
    routeSessionId: sessionId ?? null,
    sessionLoading,
    submit,
  });
  return (
    <>
      <span data-testid="loading">{String(sessionLoading)}</span>
      <span data-testid="topic">{learning.topic?.path_id ?? "none"}</span>
      <span data-testid="server-id">{state.sessionId ?? "none"}</span>
    </>
  );
}
const view = (pathId: string, sessionId?: string) => (
  <StrictMode>
    <ChatStateAdapterProvider>
      <Harness pathId={pathId} sessionId={sessionId} />
    </ChatStateAdapterProvider>
  </StrictMode>
);
const starts = () =>
  mocks.requests.filter((r) => r.type === "start_turn");
beforeEach(() => {
  mocks.revision = 0;
  mocks.requests.length = 0;
  mocks.emit = undefined;
  mocks.topic.mockReset();
  mocks.getSession.mockReset();
  mocks.replace.mockClear();
  sessionStorage.clear();
});

describe("learning mode's opening", () => {
  it("waits for an empty topic's map and sends exactly once with its path, without navigating", async () => {
    const pending = deferred<ReturnType<typeof topic>>();
    mocks.topic.mockReturnValue(pending.promise);
    setPendingPrompt("Design my outline", MASTERY_OPENING_SCOPE);
    render(view("topic_created"));
    expect(starts()).toHaveLength(0);
    await act(async () => pending.resolve(topic("topic_created")));
    await waitFor(() => expect(starts()).toHaveLength(1));
    expect(starts()[0]).toMatchObject({
      // The outline conversation runs on DeepTutor's own mastery agent.
      capability: "mastery_path",
      workspace_mode: "mastery_path",
      mastery_path_id: "topic_created",
      mastery_session_mode: "outline",
      content: "Design my outline",
    });
    await act(async () =>
      mocks.emit?.({
        type: "session",
        metadata: { session_id: "unified_bound" },
      }),
    );
    await waitFor(() =>
      expect(screen.getByTestId("server-id")).toHaveTextContent("unified_bound"),
    );
    // The conversation stays on the chat page: learning mode itself
    // navigates nowhere.
    expect(mocks.replace).not.toHaveBeenCalled();
    expect(starts()).toHaveLength(1);
  });

  it("ignores a delayed topic after switching paths", async () => {
    const old = deferred<ReturnType<typeof topic>>();
    const next = deferred<ReturnType<typeof topic>>();
    mocks.topic.mockImplementation((id: string) =>
      id === "topic_old" ? old.promise : next.promise,
    );
    const rendered = render(view("topic_old"));
    rendered.rerender(view("topic_next"));
    await act(async () => old.resolve(topic("topic_old")));
    expect(starts()).toHaveLength(0);
    expect(screen.getByTestId("topic")).toHaveTextContent("none");
    await act(async () => next.resolve(topic("topic_next")));
    await waitFor(() => expect(starts()).toHaveLength(1));
    expect(starts()[0]).toMatchObject({
      mastery_path_id: "topic_next",
    });
  });

  it("blocks the opening while an existing conversation loads", async () => {
    const pending = deferred<never>();
    mocks.topic.mockResolvedValue(topic("topic_created"));
    mocks.getSession.mockReturnValue(pending.promise);
    setPendingPrompt("Design my outline", MASTERY_OPENING_SCOPE);
    render(view("topic_created", "session_saved"));
    await waitFor(() => expect(mocks.getSession).toHaveBeenCalled());
    expect(screen.getByTestId("loading")).toHaveTextContent("true");
    await act(async () => pending.reject(new Error("Session unavailable")));
    expect(starts()).toHaveLength(0);
  });

  it("preserves an existing session's stored study mode", async () => {
    mocks.topic.mockResolvedValue(topic("topic_created"));
    mocks.getSession.mockResolvedValue({
      session_id: "session_saved",
      messages: [],
      preferences: {
        workspace_mode: "mastery_path",
        mastery_path_id: "topic_created",
        mastery_session_mode: "study",
      },
    });
    render(view("topic_created", "session_saved"));
    await waitFor(() =>
      expect(screen.getByTestId("loading")).toHaveTextContent("false"),
    );
    expect(screen.getByTestId("server-id")).toHaveTextContent(
      "session_saved",
    );
    await waitFor(() => expect(screen.getByTestId("topic")).toHaveTextContent("topic_created"));
    expect(starts()).toHaveLength(0);
  });

  it("loads a legacy mastery session and sends tm_mastery on the next turn", async () => {
    mocks.topic.mockResolvedValue(topic("topic_created"));
    mocks.getSession.mockResolvedValue({
      session_id: "session_saved",
      messages: [],
      preferences: {
        capability: "mastery_path",
        workspace_mode: "mastery_path",
        mastery_path_id: "topic_created",
        mastery_session_mode: "study",
      },
    });
    setPendingPrompt("Continue the legacy lesson", MASTERY_OPENING_SCOPE);
    render(view("topic_created", "session_saved"));
    await waitFor(() => expect(starts()).toHaveLength(1));
    expect(starts()[0]).toMatchObject({
      capability: "tm_mastery",
      workspace_mode: "mastery_path",
      mastery_path_id: "topic_created",
      mastery_session_mode: "study",
      content: "Continue the legacy lesson",
    });
  });

  it("refreshes the learning map without reloading an existing conversation", async () => {
    mocks.topic.mockResolvedValue(topic("topic_created"));
    mocks.getSession.mockResolvedValue({
      session_id: "session_saved",
      messages: [],
      preferences: {
        workspace_mode: "mastery_path",
        mastery_path_id: "topic_created",
        mastery_session_mode: "study",
      },
    });
    const rendered = render(view("topic_created", "session_saved"));
    await waitFor(() =>
      expect(screen.getByTestId("loading")).toHaveTextContent("false"),
    );
    const loads = mocks.getSession.mock.calls.length;
    const topics = mocks.topic.mock.calls.length;
    mocks.revision++;
    rendered.rerender(view("topic_created", "session_saved"));
    await waitFor(() =>
      expect(mocks.topic.mock.calls.length).toBeGreaterThan(topics),
    );
    expect(mocks.getSession).toHaveBeenCalledTimes(loads);
    expect(screen.getByTestId("loading")).toHaveTextContent("false");
  });
});
