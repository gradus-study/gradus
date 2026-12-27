// Modified by the Gradus project, 2026.
// Draft remounts, refused sends and later successful sends preserve the correct unsent submission.
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { fixture, recoverySessionApiMock, recoveryTurnClientMock, recoveryUploadsMock } from "./helpers/failed-submission-recovery-mocks";

import { ChatStateAdapterProvider } from "@/features/chat/ChatStateAdapter";
import { readFailedSubmission, readFailedSubmissions, storeFailedSubmission } from "@/lib/failed-submissions";
import * as notifications from "@/lib/notifications";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { StrictMode } from "react";
import { BootstrapDraft, GIVE_UP_MS, Harness, PersistentProviderRoutes, cleanupRecovery, completedServerSession, readMessages, seedUnsentSubmission, setupRecovery } from "./helpers/failed-submission-recovery";
vi.mock("@/core/turn/UnifiedTurnClient", () => recoveryTurnClientMock());
vi.mock("@/core/turn/file-uploads", () => recoveryUploadsMock());
vi.mock("@/lib/session-api", () => recoverySessionApiMock());
beforeEach(setupRecovery);
afterEach(cleanupRecovery);

it("edits a saved question with the live model and reply language (#2106)", async () => {
  fixture.session = {
    ...completedServerSession(),
    messages: [{
      id: 7, session_id: "s1", role: "user", content: "Explain binary search",
      events: [], attachments: [], created_at: 7, parent_message_id: null,
      metadata: { request_snapshot: {
        content: "Explain binary search", capability: "chat", language: "en",
        enabledTools: ["reason"], knowledgeBases: ["kb-1"],
        llmSelection: { model_id: "model-a", profile_id: "profile-a" },
      } },
    }],
  };
  fixture.connected = true;
  render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
  await act(async () => { fireEvent.click(screen.getByText("Load")); });
  await act(async () => { fireEvent.click(screen.getByText("Change live settings")); });
  await act(async () => { fireEvent.click(screen.getByText("Edit saved question")); });
  const sent = fixture.sent.at(-1) as Record<string, unknown>;
  // The question's material context carries over to the new branch…
  expect(sent).toMatchObject({
    type: "start_turn", content: "Edited with new settings",
    capability: "chat", tools: ["reason"], knowledge_bases: ["kb-1"],
  });
  // …but the model and reply language are the ones picked after it was saved.
  expect(sent).toMatchObject({
    llm_selection: { model_id: "other-model", profile_id: "other-profile" },
    language: "zh",
  });
});

it("Stop before admission cannot erase another tab's newer same-ID retry", async () => {
  vi.useFakeTimers();
  try {
    render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
    fireEvent.click(screen.getByText("Send"));
    const original = readFailedSubmission("draft:general");
    expect(original?.submissionId).toBeTruthy();
    await vi.advanceTimersByTimeAsync(1);
    // Tab A still has the failed logical submission and rewrites it while
    // this tab's socket has no turn ID. The Stop action must not delete A's
    // newer durable record.
    storeFailedSubmission("draft:general", {
      submissionId: original?.submissionId,
      content: original?.content ?? "",
      capability: original?.capability,
      requestSnapshot: original?.requestSnapshot,
    });
    fireEvent.click(screen.getByText("Stop"));
    expect(readFailedSubmission("draft:general")?.submissionId)
      .toBe(original?.submissionId);
    expect(screen.getByTestId("submissionFailed").textContent).toBe("true");
  } finally {
    vi.useRealTimers();
  }
});

it("hydrates an already selected empty draft after the chat page's child effect", () => {
  storeFailedSubmission("draft:general", {
    content: "First message offline",
    requestSnapshot: {
      content: "First message offline", capability: "chat",
      enabledTools: [], knowledgeBases: [], language: "en",
    },
  });
  render(
    <StrictMode>
      <ChatStateAdapterProvider>
        <BootstrapDraft />
        <Harness />
      </ChatStateAdapterProvider>
    </StrictMode>,
  );
  expect(readMessages()).toEqual([
    { role: "user", content: "First message offline", failed: true },
  ]);
  expect(screen.getByTestId("capability").textContent).toBe("deep_research");
  expect(screen.getByTestId("lastTurnFailed").textContent).toBe("true");
});

it("restores the failed draft when /chat remounts under the same provider", () => {
  storeFailedSubmission("draft:general", {
    content: "First message offline",
    requestSnapshot: {
      content: "First message offline", capability: "chat",
      enabledTools: [], knowledgeBases: [], language: "en",
    },
  });
  render(<PersistentProviderRoutes />);
  expect(readMessages().at(-1)?.content).toBe("First message offline");
  fireEvent.click(screen.getByText("Toggle chat route"));
  fireEvent.click(screen.getByText("Toggle chat route"));
  expect(readMessages().at(-1)).toEqual({
    role: "user", content: "First message offline", failed: true,
  });
  expect(screen.getByTestId("capability").textContent).toBe("deep_research");
});

it("shows a first question that is refused while a second new conversation is open", async () => {
  fixture.connected = true;
  render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
  fireEvent.click(screen.getByText("Send"));
  await act(async () => {});
  const emit = fixture.emit;
  fireEvent.click(screen.getByText("New"));
  expect(readMessages()).toEqual([]);
  await act(async () => {
    emit?.({
      type: "error", source: "transport", stage: "", content: "Turn rejected",
      timestamp: Date.now() / 1000,
      metadata: { reason: "start_turn_rejected", turn_terminal: true, status: "failed" },
    });
  });
  expect(readMessages()).toEqual([{ role: "user", content: "Hello offline", failed: true }]);
});

it("keeps a start_turn_rejected submission as an unsent user row across reload", async () => {
  const notify = vi.spyOn(notifications, "notify");
  fixture.connected = true;
  fixture.session = completedServerSession();
  const firstView = render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
  await act(async () => { fireEvent.click(screen.getByText("Load")); });
  fireEvent.click(screen.getByText("Send"));
  await act(async () => {
    fixture.emit?.({
      type: "error", source: "transport", stage: "", content: "Turn rejected",
      timestamp: Date.now() / 1000,
      metadata: { reason: "start_turn_rejected", turn_terminal: true, status: "failed" },
    });
  });
  expect(readMessages().at(-1)).toEqual({
    role: "user", content: "Hello offline", failed: true,
  });
  expect(readFailedSubmissions("s1")).toHaveLength(1);
  expect(notify).toHaveBeenCalledWith("Turn rejected", expect.objectContaining({ tone: "error" }));
  firstView.unmount();
  render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
  await act(async () => { fireEvent.click(screen.getByText("Load")); });
  expect(readMessages().at(-1)).toEqual({
    role: "user", content: "Hello offline", failed: true,
  });
  expect(screen.getByTestId("lastTurnFailed").textContent).toBe("true");
});

it("retries the original wire request after reload even when the transcript advances", async () => {
  fixture.connected = true;
  fixture.session = completedServerSession();
  const first = render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
  await act(async () => fireEvent.click(screen.getByText("Load")));
  await act(async () => fireEvent.click(screen.getByText("Send")));
  const original = structuredClone(fixture.sent.find(message => message.type === "start_turn")!);
  expect(original.parent_message_id).toBe(2);
  expect(readFailedSubmissions("s1")[0].requestSnapshot).toMatchObject({ submissionRequest: original });
  first.unmount();
  const messages = fixture.session.messages as Array<Record<string, unknown>>;
  messages.push(
    { ...messages[0], id: 3, content: "Another tab's question", parent_message_id: 2 },
    { ...messages[1], id: 4, content: "Another answer", parent_message_id: 3 },
  );
  fixture.sent = [];
  render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
  await act(async () => fireEvent.click(screen.getByText("Load")));
  await act(async () => fireEvent.click(screen.getByText("Retry first unsent")));
  expect(fixture.sent.find(message => message.type === "start_turn")).toEqual(original);
  expect(fixture.replacementCalls).toHaveLength(0);
});

it.each(["Hello offline", ""])("recovers legacy draft %j by fencing its old ID before retrying", async (content) => {
  fixture.connected = true;
  fixture.session = completedServerSession();
  storeFailedSubmission("s1", { content, requestSnapshot: {
    content, capability: "chat", enabledTools: [], knowledgeBases: [], language: "en",
    attachments: [{ type: "image", base64: "YWJj", filename: "source.png" }],
  } });
  const originalId = readFailedSubmissions("s1")[0].submissionId;
  render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
  await act(async () => fireEvent.click(screen.getByText("Load")));
  await act(async () => fireEvent.click(screen.getByText("Retry first unsent")));
  expect(fixture.replacementCalls).toHaveLength(1);
  expect(fixture.replacementCalls[0].original).toBe(originalId);
  expect(fixture.replacementCalls[0].request.content).toBe(content);
  expect(fixture.replacementCalls[0].request.attachments).toEqual([
    { type: "upload", upload_id: "up-1" },
  ]);
  expect(fixture.replacementCalls[0].request.client_submission_id).not.toBe(originalId);
  expect(fixture.sent).toEqual([{ type: "subscribe_turn", turn_id: "edited-turn", after_seq: 0 }]);
  expect(readFailedSubmissions("s1").map(record => record.submissionId)).toEqual([
    fixture.replacementCalls[0].request.client_submission_id,
  ]);
});

it("keeps both unsent messages when a second direct send fails", async () => {
  vi.useFakeTimers();
  try {
    fixture.session = completedServerSession();
    const firstView = render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
    await act(async () => { fireEvent.click(screen.getByText("Load")); });
    fireEvent.click(screen.getByText("Send"));
    await act(async () => { await vi.advanceTimersByTimeAsync(GIVE_UP_MS); });
    fireEvent.click(screen.getByText("Send another"));
    await act(async () => { await vi.advanceTimersByTimeAsync(GIVE_UP_MS); });
    expect(readFailedSubmissions("s1").map((record) => record.content)).toEqual([
      "Hello offline", "Second offline",
    ]);
    firstView.unmount();
    render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
    await act(async () => { fireEvent.click(screen.getByText("Load")); });
    expect(readMessages().slice(-2)).toEqual([
      { role: "user", content: "Hello offline", failed: true },
      { role: "user", content: "Second offline", failed: true },
    ]);
    expect(screen.getByTestId("lastTurnFailed").textContent).toBe("true");
  } finally {
    vi.useRealTimers();
  }
});

it("a later successful send clears only its own record", async () => {
  vi.useFakeTimers();
  try {
    fixture.session = completedServerSession();
    render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
    await act(async () => { fireEvent.click(screen.getByText("Load")); });
    fireEvent.click(screen.getByText("Send"));
    await act(async () => { await vi.advanceTimersByTimeAsync(GIVE_UP_MS); });
    fixture.connected = true;
    fireEvent.click(screen.getByText("Send another"));
    expect(readFailedSubmissions("s1")).toHaveLength(2);
    await act(async () => {
      fixture.emit?.({
        type: "done", source: "chat", stage: "responding", content: "",
        turn_id: "second-turn", seq: 2, timestamp: Date.now() / 1000,
        metadata: { status: "completed", user_message_id: 3, assistant_message_id: 4 },
      });
    });
    expect(readFailedSubmissions("s1").map((record) => record.content)).toEqual([
      "Hello offline",
    ]);
  } finally {
    vi.useRealTimers();
  }
});

it("moves an older failed draft message into the server session after a later send succeeds", async () => {
  vi.useFakeTimers();
  try {
    const firstView = render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
    fireEvent.click(screen.getByText("Send"));
    await act(async () => { await vi.advanceTimersByTimeAsync(GIVE_UP_MS); });
    fixture.connected = true;
    fireEvent.click(screen.getByText("Send another"));
    const secondId = readFailedSubmissions("draft:general").at(-1)?.submissionId;
    await act(async () => {
      fixture.emit?.({
        type: "session", source: "chat", stage: "", content: "",
        turn_id: "second-draft-turn", seq: 0, timestamp: Date.now() / 1000,
        metadata: { session_id: "new-session", turn_id: "second-draft-turn" },
      });
    });
    expect(readFailedSubmissions("draft:general")).toEqual([]);
    expect(readFailedSubmissions("new-session")).toHaveLength(2);
    await act(async () => {
      fixture.emit?.({
        type: "done", source: "chat", stage: "responding", content: "",
        turn_id: "second-draft-turn", seq: 1, timestamp: Date.now() / 1000,
        metadata: { status: "completed", user_message_id: 3, assistant_message_id: 4 },
      });
    });
    expect(readFailedSubmissions("new-session").map((record) => record.content)).toEqual([
      "Hello offline",
    ]);
    firstView.unmount();
    fixture.session = {
      ...completedServerSession(),
      messages: [
        ...completedServerSession().messages,
        {
          id: 3, session_id: "new-session", role: "user", content: "Second offline",
          metadata: { client_submission_id: secondId },
          events: [], attachments: [], created_at: 3, parent_message_id: 2,
        },
      ],
    };
    render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
    await act(async () => { fireEvent.click(screen.getByText("Load new")); });
    expect(readMessages().at(-1)).toEqual({
      role: "user", content: "Hello offline", failed: true,
    });
  } finally {
    vi.useRealTimers();
  }
});

it("does not mistake another tab's identical text for this submission", async () => {
  const ownId = seedUnsentSubmission();
  fixture.session = {
    ...completedServerSession(),
    messages: [
      ...completedServerSession().messages,
      {
        id: 3, session_id: "s1", role: "user", content: "Hello offline",
        metadata: { client_submission_id: "other-tab-submission" },
        events: [], attachments: [], created_at: 3, parent_message_id: 2,
      },
    ],
  };
  const firstView = render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
  await act(async () => { fireEvent.click(screen.getByText("Load")); });
  expect(readMessages().at(-1)).toEqual({
    role: "user", content: "Hello offline", failed: true,
  });
  expect(readFailedSubmissions("s1")).toHaveLength(1);
  fixture.connected = true;
  await act(async () => { fireEvent.click(screen.getByText("Resend")); });
  expect(fixture.sent.at(-1)).toMatchObject({
    type: "start_turn", content: "Hello offline", client_submission_id: ownId,
  });
  expect(fixture.sent.some((command) => command.type === "regenerate")).toBe(false);
  firstView.unmount();
  (fixture.session.messages as Array<Record<string, unknown>>)[2].metadata = {
    client_submission_id: ownId,
  };
  render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
  await act(async () => { fireEvent.click(screen.getByText("Load")); });
  expect(readMessages().at(-1)).toEqual({
    role: "user", content: "Hello offline", failed: false,
  });
  expect(readFailedSubmissions("s1")).toEqual([]);
});
