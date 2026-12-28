// Modified by the Gradus project, 2026.
// Retrying an unsent message retains its identity, files and original request context.
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { fixture, recoverySessionApiMock, recoveryTurnClientMock, recoveryUploadsMock } from "./helpers/failed-submission-recovery-mocks";

import { ChatStateAdapterProvider } from "@/features/chat/ChatStateAdapter";
import { readFailedSubmission, readFailedSubmissions, storeFailedSubmission } from "@/core/turn/failed-submissions";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { GIVE_UP_MS, Harness, cleanupRecovery, completedServerSession, readMessages, readStoredKeys, seedUnsentSubmission, setupRecovery } from "./helpers/failed-submission-recovery";
const NOW = Date.UTC(2026, 11, 27, 3, 4, 5) / 1000;
vi.mock("@/core/turn/UnifiedTurnClient", () => recoveryTurnClientMock());
vi.mock("@/core/turn/file-uploads", () => recoveryUploadsMock());
vi.mock("@/lib/session-api", () => recoverySessionApiMock());
beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(NOW * 1000);
  setupRecovery();
});
afterEach(cleanupRecovery);
afterEach(() => vi.useRealTimers());

it("tracks attachment-only submissions with a stable identity for resend", async () => {
  fixture.connected = true;
  render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
  fireEvent.click(screen.getByRole("button", { name: "Send image only" }));
  await act(async () => {});
  const sent = fixture.sent.find((message) => message.type === "start_turn");
  expect(sent?.client_submission_id).toBeTruthy();
  const draft = readFailedSubmissions("draft:general");
  expect(draft).toHaveLength(1);
  expect(draft[0].submissionId).toBe(sent?.client_submission_id);
  const snapshot = draft[0].requestSnapshot as { attachments: Array<{ filename: string }> };
  expect(snapshot.attachments[0].filename).toBe("figure.png");
});

it("restores a persisted worker loss and retries the same mastery answer snapshot", async () => {
  fixture.session = {
    ...completedServerSession(),
    status: "failed",
    messages: [{
      id: 3,
      session_id: "s1",
      role: "user",
      content: "B",
      events: [],
      attachments: [],
      created_at: 3,
      parent_message_id: null,
      metadata: {
        request_snapshot: {
          content: "B", capability: "mastery_path", masteryPathId: "path-1",
          masteryAnswer: { question_id: "q-1", text: "B" },
        },
        orphaned_failed_turn: {
          turn_id: "lost-turn", error: "Worker lost", failure_code: "worker_lost",
          retryable: true, finished_at: 4,
        },
      },
    }],
  };
  fixture.connected = true;
  render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
  await act(async () => {
    fireEvent.click(screen.getByText("Load"));
  });
  expect(screen.getByTestId("lastTurnFailed").textContent).toBe("true");
  expect(readMessages()).toEqual([{ role: "user", content: "B", failed: false }]);

  await act(async () => {
    fireEvent.click(screen.getByText("Resend"));
  });
  expect(fixture.sent.at(-1)).toMatchObject({
    type: "regenerate", session_id: "s1", overrides: { replay_snapshot: true },
  });
});

it("marks a submission the server never received as unsent, not a failed reply", async () => {
  vi.useFakeTimers();
  try {
    fixture.session = completedServerSession();
    render(
      <ChatStateAdapterProvider>
        <Harness />
      </ChatStateAdapterProvider>,
    );
    await act(async () => {
      fireEvent.click(screen.getByText("Load"));
    });
    // Submit while the transport cannot connect. The retry schedule gives
    // up once its connect budget is exhausted.
    fireEvent.click(screen.getByText("Send"));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(GIVE_UP_MS);
    });
    // The optimistic user row is flagged unsent and NO assistant row was
    // left behind to masquerade as an errored reply.
    expect(readMessages()).toEqual([
      { role: "user", content: "hi", failed: false },
      { role: "assistant", content: "hello", failed: false },
      { role: "user", content: "Hello offline", failed: true },
    ]);
    expect(screen.getByTestId("submissionFailed").textContent).toBe("true");
    expect(screen.getByTestId("lastTurnFailed").textContent).toBe("true");
    // The text survives in local storage for reload recovery.
    expect(JSON.parse(screen.getByTestId("stored").textContent ?? "[]"))
      .toMatchObject([{ content: "Hello offline" }]);
  } finally {
    vi.useRealTimers();
  }
});

it("restores the unsent submission after a reload and resends it on retry", async () => {
  fixture.session = completedServerSession();
  seedUnsentSubmission();
  fixture.connected = true;
  render(
    <ChatStateAdapterProvider>
      <Harness />
    </ChatStateAdapterProvider>,
  );
  await act(async () => {
    fireEvent.click(screen.getByText("Load"));
  });
  // The reloaded transcript reattaches the submission as clearly unsent.
  expect(readMessages()).toEqual([
    { role: "user", content: "hi", failed: false },
    { role: "assistant", content: "hello", failed: false },
    { role: "user", content: "Hello offline", failed: true },
  ]);
  expect(screen.getByTestId("submissionFailed").textContent).toBe("true");

  // Retry: the server transcript lacks the row, so it is resent as a new
  // turn from the stored snapshot (no duplicate user bubble).
  await act(async () => {
    fireEvent.click(screen.getByText("Resend"));
  });
  await vi.waitFor(() => {
    const start = fixture.sent.find(
      (message) => message.type === "start_turn",
    );
    expect(start).toMatchObject({ content: "Hello offline" });
  });
  // The turn completes: the server owns the transcript again and the
  // stored record is dropped.
  await act(async () => {
    fixture.emit?.({
      type: "done",
      source: "chat",
      stage: "responding",
      content: "",
      turn_id: "turn-retry",
      seq: 2,
      timestamp: NOW,
      metadata: {
        status: "completed",
        user_message_id: 3,
        assistant_message_id: 4,
      },
    });
  });
  expect(readStoredKeys()).toEqual([]);
  expect(screen.getByTestId("submissionFailed").textContent).toBe("false");
  const messages = readMessages();
  expect(messages[messages.length - 1]).toEqual({
    role: "assistant",
    content: "",
    failed: false,
  });
});

it("drops the record when the server transcript already holds the submission", async () => {
  const submissionId = seedUnsentSubmission();
  const serverHoldsIt = {
    ...completedServerSession(),
    status: "failed",
    messages: [
      ...completedServerSession().messages,
      {
        id: 3,
        session_id: "s1",
        role: "user",
        content: "Hello offline",
        metadata: { client_submission_id: submissionId },
        events: [],
        attachments: [],
        created_at: 3,
        parent_message_id: 2,
      },
    ],
  };
  fixture.session = serverHoldsIt;
  render(
    <ChatStateAdapterProvider>
      <Harness />
    </ChatStateAdapterProvider>,
  );
  await act(async () => {
    fireEvent.click(screen.getByText("Load"));
  });
  // The server persisted the user row before the stream broke, so its
  // transcript wins: no unsent duplicate is restored…
  expect(readMessages()).toEqual([
    { role: "user", content: "hi", failed: false },
    { role: "assistant", content: "hello", failed: false },
    { role: "user", content: "Hello offline", failed: false },
  ]);
  expect(screen.getByTestId("submissionFailed").textContent).toBe("false");
  // …and the local record is cleared.
  expect(readStoredKeys()).toEqual([]);
});

it("keeps a new unsent submission when an older server turn has identical text", async () => {
  vi.useFakeTimers();
  try {
    fixture.session = {
      ...completedServerSession(),
      messages: [
        ...completedServerSession().messages,
        {
          id: 3,
          session_id: "s1",
          role: "user",
          content: "Hello offline",
          events: [],
          attachments: [],
          created_at: 3,
          parent_message_id: 2,
        },
      ],
    };
    const firstView = render(
      <ChatStateAdapterProvider>
        <Harness />
      </ChatStateAdapterProvider>,
    );
    await act(async () => {
      fireEvent.click(screen.getByText("Load"));
    });
    fireEvent.click(screen.getByText("Send"));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(GIVE_UP_MS);
    });
    const saved = readFailedSubmission("s1");
    expect(saved?.submissionId).toBeTruthy();
    firstView.unmount();
    render(
      <ChatStateAdapterProvider>
        <Harness />
      </ChatStateAdapterProvider>,
    );
    await act(async () => {
      fireEvent.click(screen.getByText("Load"));
    });
    expect(readMessages().slice(-2)).toEqual([
      { role: "user", content: "Hello offline", failed: false },
      { role: "user", content: "Hello offline", failed: true },
    ]);
    expect(readStoredKeys()).toEqual(["s1"]);
  } finally {
    vi.useRealTimers();
  }
});

it("preserves text after storage quota errors without offering an incomplete resend", async () => {
  const localSetItem = vi.spyOn(localStorage, "setItem").mockImplementation(() => {
    throw new DOMException("Storage quota exceeded", "QuotaExceededError");
  });
  const sessionSetItem = sessionStorage.setItem.bind(sessionStorage);
  vi.spyOn(sessionStorage, "setItem").mockImplementation((key, value) => {
    if (value.length > 500) {
      throw new DOMException("Storage quota exceeded", "QuotaExceededError");
    }
    sessionSetItem(key, value);
  });
  fixture.session = completedServerSession();
  storeFailedSubmission("s1", {
    content: "Text with attachment",
    capability: "chat",
    priorMatchingUserIds: [],
    requestSnapshot: {
      content: "Text with attachment",
      capability: "chat",
      language: "en",
      attachments: [{ filename: "large.png", base64: "A".repeat(10_000) }],
    },
  });
  const saved = readFailedSubmission("s1");
  expect(saved?.content).toBe("Text with attachment");
  expect(saved?.retryRequiresReview).toBe(true);
  expect(JSON.stringify(saved?.requestSnapshot)).not.toContain("large.png");
  expect(localSetItem).toHaveBeenCalled();
  render(
    <ChatStateAdapterProvider>
      <Harness />
    </ChatStateAdapterProvider>,
  );
  await act(async () => {
    fireEvent.click(screen.getByText("Load"));
  });
  expect(readMessages().at(-1)).toEqual({
    role: "user",
    content: "Text with attachment",
    failed: true,
  });
  expect(screen.getByTestId("submissionNeedsReview").textContent).toBe("true");
  expect(screen.getByTestId("lastTurnFailed").textContent).toBe("false");
});

it("restores a failed first message in a draft and can retry after reload", async () => {
  vi.useFakeTimers();
  try {
    fixture.session = undefined;
    const firstView = render(
      <ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>,
    );
    fireEvent.click(screen.getByText("Send"));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(GIVE_UP_MS);
    });
    expect(readMessages()).toEqual([
      { role: "user", content: "Hello offline", failed: true },
    ]);
    expect(readFailedSubmissions("draft:general")).toHaveLength(1);
    firstView.unmount();

    fixture.connected = true;
    render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
    expect(readMessages()).toEqual([
      { role: "user", content: "Hello offline", failed: true },
    ]);
    expect(screen.getByTestId("lastTurnFailed").textContent).toBe("true");
    await act(async () => {
      fireEvent.click(screen.getByText("Resend"));
    });
    expect(fixture.sent.at(-1)).toMatchObject({
      type: "start_turn",
      content: "Hello offline",
      session_id: null,
    });
    await act(async () => {
      fixture.emit?.({
        type: "session", source: "chat", stage: "", content: "",
        turn_id: "draft-retry", seq: 0, timestamp: NOW,
        metadata: { session_id: "new-session", turn_id: "draft-retry" },
      });
      fixture.emit?.({
        type: "done", source: "chat", stage: "responding", content: "",
        turn_id: "draft-retry", seq: 1, timestamp: NOW,
        metadata: { status: "completed", user_message_id: 1, assistant_message_id: 2 },
      });
    });
    expect(readFailedSubmissions("draft:general")).toEqual([]);
  } finally {
    vi.useRealTimers();
  }
});

it("retries a failed draft with its original settings after live settings change", async () => {
  vi.useFakeTimers();
  try {
    render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
    fireEvent.click(screen.getByText("Send"));
    await act(async () => { await vi.advanceTimersByTimeAsync(GIVE_UP_MS); });
    fireEvent.click(screen.getByText("Change live settings"));
    fixture.connected = true;
    await act(async () => { fireEvent.click(screen.getByText("Resend")); });
    expect(fixture.sent.at(-1)).toMatchObject({
      type: "start_turn", content: "Hello offline", capability: null,
      workspace_mode: "", workspace_id: null,
      mastery_path_id: null, mastery_session_mode: null, persona: "",
      llm_selection: null, language: "en",
    });
  } finally {
    vi.useRealTimers();
  }
});
