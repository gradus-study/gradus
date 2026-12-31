// Modified by the Gradus project, 2026.
// Discarding an unsent message removes only the selected record and preserves conversation branches.
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { fixture, recoverySessionApiMock, recoveryTurnClientMock, recoveryUploadsMock } from "./helpers/failed-submission-recovery-mocks";

import { ChatStateAdapterProvider } from "@/features/chat/ChatStateAdapter";
import { clearFailedSubmission, moveFailedSubmissions, readFailedSubmissions, storeFailedSubmission } from "@/core/turn/failed-submissions";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { cleanupRecovery, completedServerSession, Harness, readMessages, seedUnsentSubmission, setupRecovery } from "./helpers/failed-submission-recovery";
vi.mock("@/core/turn/UnifiedTurnClient", () => recoveryTurnClientMock());
vi.mock("@/core/turn/file-uploads", () => recoveryUploadsMock());
vi.mock("@/lib/session-api", () => recoverySessionApiMock());
beforeEach(setupRecovery);
afterEach(cleanupRecovery);

it("discards only the local unsent shadow and does not resurrect it after reload", async () => {
  fixture.session = completedServerSession();
  seedUnsentSubmission();
  fixture.connected = true;
  render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
  await act(async () => fireEvent.click(screen.getByText("Load")));
  expect(readMessages().at(-1)).toMatchObject({ content: "Hello offline", failed: true });
  await act(async () => fireEvent.click(screen.getByText("Discard unsent")));
  expect(readMessages().map((message) => message.content)).toEqual(["hi", "hello"]);
  expect(fixture.sent).toHaveLength(0);
  expect(fixture.deleted).toHaveLength(0);
  expect(readFailedSubmissions("s1")).toEqual([]);
  await act(async () => fireEvent.click(screen.getByText("Load")));
  expect(readMessages().map((message) => message.content)).toEqual(["hi", "hello"]);
});

it.each(["legacy edit", "current edit", "recovery successor"])(
  "discarding a %s preserves another tab's different draft of the same root",
  async (kind) => {
    fixture.session = completedServerSession();
    const A = "11111111-1111-4111-8111-111111111111";
    const B = "22222222-2222-4222-8222-222222222222";
    const D = "44444444-4444-4444-8444-444444444444";
    const wire = (id: string, content: string) => ({
      type: "start_turn", protocol_version: kind === "legacy edit" ? "8.0" : "9.0",
      session_id: "s1", client_submission_id: id, content,
      ...(kind === "legacy edit" ? { mastery_answer: null, mastery_skip: null } : {}),
    });
    storeFailedSubmission("s1", { submissionId: A, content: "Earlier", requestSnapshot: {
      content: "Earlier", submissionRequest: wire(A, "Earlier"),
    } });
    storeFailedSubmission("s1", { submissionId: B, content: "My edit", requestSnapshot: {
      content: "My edit", replacesSubmissionId: A, replacementRootSubmissionId: A,
      submissionRequest: wire(A, "Earlier"),
      replacementRequest: { ...wire(B, "My edit"), edited_message_id: 1 },
    } });
    if (kind === "recovery successor") {
      storeFailedSubmission("s1", {
        submissionId: `p9-${B}`, content: "My edit", requestSnapshot: {
          content: "My edit", replacesSubmissionId: B, replacementRootSubmissionId: A,
          replacementIntent: "retry", replacementPredecessorId: A,
          submissionRequest: wire(`p9-${B}`, "My edit"),
          replacementRequest: wire(`p9-${B}`, "My edit"),
        },
      });
    }
    const mounted = render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
    await act(async () => fireEvent.click(screen.getByText("Load")));
    expect(readMessages().map((message) => message.content)).toEqual(["hi", "hello", "My edit"]);
    // This draft appears in shared storage only after the first tab loaded its own edit.
    storeFailedSubmission("s1", {
      submissionId: D, content: "Other tab's words", requestSnapshot: {
        content: "Other tab's words", replacesSubmissionId: A, replacementRootSubmissionId: A,
        submissionRequest: wire(A, "Earlier"),
        replacementRequest: { ...wire(D, "Other tab's words"), edited_message_id: 1 },
      },
    });
    const sibling = readFailedSubmissions("s1", true).find((copy) => copy.submissionId === D);
    await act(async () => fireEvent.click(screen.getByText("Discard unsent")));
    expect(screen.getByTestId("discardResult")).toHaveTextContent("true");
    expect(readMessages().map((message) => message.content)).toEqual(["hi", "hello"]);
    expect(readFailedSubmissions("s1", true)).toEqual([sibling]);
    expect(fixture.sent).toEqual([]);
    expect(fixture.deleted).toEqual([]);
    mounted.unmount();
    render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
    await act(async () => fireEvent.click(screen.getByText("Load")));
    expect(readMessages().map((message) => message.content)).toEqual(["hi", "hello", "Other tab's words"]);
    expect(readFailedSubmissions("s1", true)).toEqual([sibling]);
  },
);

it("discards one of two drafts without dropping history or breaking the remaining branch", async () => {
  fixture.session = completedServerSession();
  storeFailedSubmission("s1", { submissionId: "draft-a", content: "First local draft", requestSnapshot: { content: "First local draft" } });
  storeFailedSubmission("s1", { submissionId: "draft-b", content: "Second local draft", requestSnapshot: { content: "Second local draft" } });
  render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
  await act(async () => fireEvent.click(screen.getByText("Load")));
  await act(async () => fireEvent.click(screen.getByText("Select unsent branch")));
  const before = JSON.parse(screen.getByTestId("references").textContent!);
  const removed = before.messages.find((message: { content: string }) => message.content === "First local draft");
  const survivor = before.messages.find((message: { content: string }) => message.content === "Second local draft");
  expect(before.selectedBranches[String(removed.id)]).toBe(survivor.id);
  await act(async () => fireEvent.click(screen.getByText("Discard first unsent")));
  const after = JSON.parse(screen.getByTestId("references").textContent!);
  expect(after.messages.map((message: { content: string }) => message.content)).toEqual(["hi", "hello", "Second local draft"]);
  expect(after.messages.at(-1).parentMessageId).toBe(2);
  expect(after.selectedBranches["2"]).toBe(survivor.id);
  expect(after.selectedBranches[String(removed.id)]).toBeUndefined();
  expect(readFailedSubmissions("s1").map((record) => record.submissionId)).toEqual(["draft-b"]);
  expect(fixture.sent).toHaveLength(0);
  expect(fixture.deleted).toHaveLength(0);
  await act(async () => fireEvent.click(screen.getByText("Load")));
  expect(readMessages().map((message) => message.content)).toEqual(["hi", "hello", "Second local draft"]);
});

it("keeps the recovery copy visible when neither storage can save its retirement", async () => {
  fixture.session = completedServerSession();
  seedUnsentSubmission();
  render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
  await act(async () => fireEvent.click(screen.getByText("Load")));
  vi.spyOn(localStorage, "setItem").mockImplementation(() => { throw new Error("unavailable storage"); });
  vi.spyOn(sessionStorage, "setItem").mockImplementation(() => { throw new Error("unavailable storage"); });
  await act(async () => fireEvent.click(screen.getByText("Discard unsent")));
  expect(screen.getByTestId("discardResult")).toHaveTextContent("false");
  expect(readMessages().at(-1)).toMatchObject({ content: "Hello offline", failed: true });
  expect(readFailedSubmissions("s1")).toHaveLength(1);
  expect(fixture.deleted).toHaveLength(0);
  expect(fixture.sent).toHaveLength(0);
});

it("retires a moved draft's bound source as well as its visible target copy", () => {
  const id = storeFailedSubmission("draft:general", { content: "Bound draft", requestSnapshot: { content: "Bound draft" } })!;
  const setItem = localStorage.setItem.bind(localStorage);
  vi.spyOn(localStorage, "setItem").mockImplementation((key, value) => {
    if (key.startsWith("deeptutor.failedSubmissions.owner.single-user.record.s1:")) throw new Error("target quota");
    setItem(key, value);
  });
  expect(moveFailedSubmissions("draft:general", "s1", [id])).toEqual([id]);
  expect(readFailedSubmissions("s1")).toHaveLength(1);
  expect(clearFailedSubmission("s1", id)).toBe(true);
  expect(readFailedSubmissions("s1")).toEqual([]);
  expect(readFailedSubmissions("draft:general")).toEqual([]);
});

it("does not erase a detectable same-ID retry advanced during retirement", () => {
  const id = storeFailedSubmission("s1", { submissionId: "retry-id", content: "Pending copy",
    requestSnapshot: { content: "Pending copy" } })!;
  const before = readFailedSubmissions("s1")[0].savedAt;
  const setItem = localStorage.setItem.bind(localStorage);
  let advanced = false;
  vi.spyOn(localStorage, "setItem").mockImplementation((key, value) => {
    setItem(key, value);
    if (!advanced && key === "deeptutor.failedSubmissions.owner.single-user.cleared.s1:retry-id") {
      advanced = true;
      storeFailedSubmission("s1", { submissionId: id, content: "Pending copy",
        requestSnapshot: { content: "Pending copy" } });
    }
  });
  expect(clearFailedSubmission("s1", id)).toBe(false);
  expect(advanced).toBe(true);
  expect(readFailedSubmissions("s1")).toHaveLength(1);
  expect(readFailedSubmissions("s1")[0].savedAt).toBeGreaterThan(before);
});

it("preserves a stopped-before-admission draft across reload", async () => {
  fixture.session = completedServerSession();
  render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
  await act(async () => fireEvent.click(screen.getByText("Load")));
  fireEvent.click(screen.getByText("Send"));
  fireEvent.click(screen.getByText("Stop"));
  expect(readMessages().at(-1)).toMatchObject({ content: "Hello offline", failed: true });
  await act(async () => fireEvent.click(screen.getByText("Load")));
  expect(readMessages().at(-1)).toMatchObject({ content: "Hello offline", failed: true });
  expect(readFailedSubmissions("s1")).toHaveLength(1);
  expect(fixture.sent).toHaveLength(0);
});
