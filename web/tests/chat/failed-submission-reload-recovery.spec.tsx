// Modified by the Gradus project, 2026.
// Reloads and background refresh reconcile unsent messages without dropping undiscarded recovery records.
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { fixture, recoverySessionApiMock, recoveryTurnClientMock, recoveryUploadsMock } from "./helpers/failed-submission-recovery-mocks";

import { ChatStateAdapterProvider } from "@/features/chat/ChatStateAdapter";
import { readFailedSubmissions, storeFailedSubmission } from "@/core/turn/failed-submissions";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { GIVE_UP_MS, Harness, cleanupRecovery, completedServerSession, readMessages, seedUnsentSubmission, setupRecovery } from "./helpers/failed-submission-recovery";
const NOW = Date.UTC(2026, 11, 27, 3, 4, 5);
vi.mock("@/core/turn/UnifiedTurnClient", () => recoveryTurnClientMock());
vi.mock("@/core/turn/file-uploads", () => recoveryUploadsMock());
vi.mock("@/lib/session-api", () => recoverySessionApiMock());
beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(NOW);
  setupRecovery();
});
afterEach(cleanupRecovery);
afterEach(() => vi.useRealTimers());

it("resubscribes a parked ask_user turn on load so its card survives a reload", async () => {
  fixture.session = {
    ...completedServerSession(),
    status: "waiting_input",
    active_turns: [{ turn_id: "turn-parked", status: "waiting_input" }],
    messages: [
      {
        id: 1,
        session_id: "s1",
        role: "user",
        content: "Beach or mountains?",
        events: [],
        attachments: [],
        created_at: 1,
        parent_message_id: null,
      },
    ],
  };

  render(
    <ChatStateAdapterProvider>
      <Harness />
    </ChatStateAdapterProvider>,
  );
  await act(async () => {
    fireEvent.click(screen.getByText("Load"));
  });

  const subscribe = (message: Record<string, unknown>) =>
    message.type === "subscribe_turn" &&
    message.turn_id === "turn-parked" &&
    message.after_seq === 0;
  expect(fixture.sent.some(subscribe)).toBe(true);

  // Re-opening the same parked turn must not subscribe twice; the replayed
  // stream would otherwise be fetched again on every revalidate.
  const subscribed = fixture.sent.filter(
    (message) => message.type === "subscribe_turn",
  ).length;
  await act(async () => {
    fireEvent.click(screen.getByText("Load"));
  });
  expect(screen.getByTestId("messages").textContent).toContain(
    "Beach or mountains?",
  );
  expect(
    fixture.sent.filter((message) => message.type === "subscribe_turn").length,
  ).toBe(subscribed);
});


it("discards only the chosen identical pending message and keeps its successor visible after reload", async () => {
  const firstId = seedUnsentSubmission("hi");
  const secondId = seedUnsentSubmission("hi");
  storeFailedSubmission("other-session", {
    content: "hi", submissionId: firstId!, requestSnapshot: {},
  });
  fixture.session = completedServerSession();
  render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
  await act(async () => { fireEvent.click(screen.getByText("Load")); });
  expect(readMessages().filter(message => message.failed)).toHaveLength(2);
  await act(async () => { fireEvent.click(screen.getByText("Discard first")); });
  expect(readFailedSubmissions("s1").map(record => record.submissionId)).toEqual([secondId]);
  expect(readFailedSubmissions("other-session")).toHaveLength(1);
  expect(JSON.parse(screen.getByTestId("visible").textContent!)).toEqual(["hi", "hello", "hi"]);
  await act(async () => { fireEvent.click(screen.getByText("Load")); });
  expect(readMessages().filter(message => message.failed)).toHaveLength(1);
  await act(async () => { fireEvent.click(screen.getByText("Discard last")); });
  expect(readMessages().map(message => message.content)).toEqual(["hi", "hello"]);
  expect(screen.getByTestId("lastTurnFailed")).toHaveTextContent("false");
  expect(screen.getByTestId("submissionFailed")).toHaveTextContent("false");
  await act(async () => { fireEvent.click(screen.getByText("Load")); });
  expect(readFailedSubmissions("s1")).toEqual([]);
  expect(readMessages().filter(message => message.failed)).toEqual([]);
  expect(fixture.sent).toEqual([]);
});

it("never discards a saved server message through the local recovery action", async () => {
  seedUnsentSubmission();
  fixture.session = completedServerSession();
  render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
  await act(async () => { fireEvent.click(screen.getByText("Load")); });
  const before = readMessages();
  fireEvent.click(screen.getByText("Discard saved"));
  expect(readMessages()).toEqual(before);
  expect(readFailedSubmissions("s1")).toHaveLength(1);
});

it("leaves unowned legacy drafts quarantined across session reloads", async () => {
  const legacy = JSON.stringify({
    s1: { content: "legacy unsent", capability: "chat", requestSnapshot: {}, savedAt: NOW },
  });
  localStorage.setItem("deeptutor.failedSubmissions", legacy);
  fixture.session = completedServerSession();
  render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
  await act(async () => { fireEvent.click(screen.getByText("Load")); });
  expect(readMessages().map(message => message.content)).toEqual(["hi", "hello"]);
  await act(async () => { fireEvent.click(screen.getByText("Load")); });
  expect(readFailedSubmissions("s1")).toEqual([]);
  expect(readMessages().map(message => message.content)).toEqual(["hi", "hello"]);
  expect(localStorage.getItem("deeptutor.failedSubmissions")).toBe(legacy);
});

it("preserves unsent messages on background refresh and clears only causally accepted records", async () => {
  const ownId = seedUnsentSubmission("hi");
  const otherId = seedUnsentSubmission("hi");
  fixture.session = completedServerSession();
  render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
  await act(async () => { fireEvent.click(screen.getByText("Load")); });
  await act(async () => { fireEvent.click(screen.getByText("Revalidate")); });
  expect(readMessages().filter(message => message.failed)).toHaveLength(2);
  (fixture.session.messages as Array<Record<string, unknown>>)[0].metadata = {
    client_submission_id: ownId,
  };
  await act(async () => { fireEvent.click(screen.getByText("Revalidate")); });
  expect(readFailedSubmissions("s1").map(record => record.submissionId)).toEqual([otherId]);
  expect(readMessages().filter(message => message.failed)).toHaveLength(1);
  (fixture.session.messages as Array<Record<string, unknown>>)[0].metadata = {
    client_submission_id: otherId,
  };
  await act(async () => { fireEvent.click(screen.getByText("Revalidate")); });
  expect(readFailedSubmissions("s1")).toEqual([]);
  expect(readMessages().filter(message => message.failed)).toEqual([]);
  expect(screen.getByTestId("lastTurnFailed")).toHaveTextContent("false");
});

it("discards a failed first draft message durably without a server session", async () => {
  storeFailedSubmission("draft:general", {
    content: "offline draft", requestSnapshot: {}, submissionId: "draft-to-discard",
  });
  const view = render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
  expect(readMessages().at(-1)?.content).toBe("offline draft");
  fireEvent.click(screen.getByText("Discard last"));
  expect(readMessages()).toEqual([]);
  view.unmount();
  render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
  expect(readMessages()).toEqual([]);
  expect(readFailedSubmissions("draft:general")).toEqual([]);
});


it("keeps pending messages that could not be saved in any browser storage during revalidation", async () => {
  vi.useFakeTimers();
  try {
    fixture.session = completedServerSession();
    render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
    await act(async () => { fireEvent.click(screen.getByText("Load")); });
    for (const storage of [localStorage, sessionStorage]) {
      vi.spyOn(storage, "setItem").mockImplementation(() => {
        throw new DOMException("Unavailable", "SecurityError");
      });
    }
    fireEvent.click(screen.getByText("Send"));
    await act(async () => { await vi.advanceTimersByTimeAsync(GIVE_UP_MS); });
    expect(screen.getByTestId("submissionNotSaved")).toHaveTextContent("true");
    await act(async () => { fireEvent.click(screen.getByText("Revalidate")); });
    expect(readMessages().at(-1)).toEqual({ role: "user", content: "Hello offline", failed: true });
    expect(readFailedSubmissions("s1")).toEqual([]);
  } finally {
    vi.useRealTimers();
  }
});

it("clears a causally accepted recovery record even when the remote turn is still running", async () => {
  const ownId = seedUnsentSubmission("hi");
  fixture.connected = true;
  fixture.session = {
    ...completedServerSession(), status: "running", active_turns: [{ turn_id: "active-turn" }],
  };
  (fixture.session.messages as Array<Record<string, unknown>>)[0].metadata = {
    client_submission_id: ownId,
  };
  render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
  await act(async () => { fireEvent.click(screen.getByText("Load")); });
  expect(readFailedSubmissions("s1")).toEqual([]);
});

it("does not discard an earlier pending record while another turn is streaming", async () => {
  seedUnsentSubmission();
  fixture.session = completedServerSession();
  render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
  await act(async () => { fireEvent.click(screen.getByText("Load")); });
  fixture.connected = true;
  fireEvent.click(screen.getByText("Send another"));
  const before = readMessages();
  fireEvent.click(screen.getByText("Discard first"));
  expect(readMessages()).toEqual(before);
  expect(readFailedSubmissions("s1")).toHaveLength(2);
});

it("retains a genuine server turn failure after the last local pending record is discarded", async () => {
  seedUnsentSubmission();
  fixture.session = { ...completedServerSession(), status: "failed" };
  render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
  await act(async () => { fireEvent.click(screen.getByText("Load")); });
  fireEvent.click(screen.getByText("Discard last"));
  expect(screen.getByTestId("submissionFailed")).toHaveTextContent("false");
  expect(screen.getByTestId("lastTurnFailed")).toHaveTextContent("true");
});


it("keeps the recovery row visible when browser storage cannot record its dismissal", async () => {
  seedUnsentSubmission();
  fixture.session = completedServerSession();
  render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
  await act(async () => { fireEvent.click(screen.getByText("Load")); });
  for (const storage of [localStorage, sessionStorage]) {
    for (const method of ["setItem", "removeItem"] as const) {
      vi.spyOn(storage, method).mockImplementation(() => {
        throw new DOMException("Unavailable", "SecurityError");
      });
    }
  }
  await act(async () => { fireEvent.click(screen.getByText("Discard first")); });
  expect(readFailedSubmissions("s1")).toHaveLength(1);
  expect(readMessages().some(message => message.failed)).toBe(true);
});
