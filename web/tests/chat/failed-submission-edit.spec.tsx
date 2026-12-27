// Modified by the Gradus project, 2026.
// Editing an unsent message preserves its replacement identity and handles replacement failures.
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { fixture, recoverySessionApiMock, recoveryTurnClientMock, recoveryUploadsMock } from "./helpers/failed-submission-recovery-mocks";

import { ChatStateAdapterProvider } from "@/features/chat/ChatStateAdapter";
import { readFailedSubmissions, storeFailedSubmission } from "@/core/turn/failed-submissions";
import { updateRecoveryPrincipal } from "@/core/account/recovery-principal";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { BootstrapDraft, cleanupRecovery, completedServerSession, Harness, readMessages, seedUnsentSubmission, setupRecovery } from "./helpers/failed-submission-recovery";
vi.mock("@/core/turn/UnifiedTurnClient", () => recoveryTurnClientMock());
vi.mock("@/core/turn/file-uploads", () => recoveryUploadsMock());
vi.mock("@/lib/session-api", () => recoverySessionApiMock());
beforeEach(setupRecovery);
afterEach(cleanupRecovery);

it("drops account A's visible drafts and stale runner events while preserving A's recovery data", async () => {
  updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: "a" });
  storeFailedSubmission("draft:general", { submissionId: "a-draft", content: "A private draft",
    requestSnapshot: { content: "A private draft" } });
  fixture.connected = true;
  render(<ChatStateAdapterProvider><BootstrapDraft /><Harness /></ChatStateAdapterProvider>);
  expect(readMessages().map((message) => message.content)).toEqual(["A private draft"]);
  await act(async () => fireEvent.click(screen.getByText("Send another")));
  const oldEmit = fixture.emit;
  await act(async () => updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: "b" }));
  expect(readMessages()).toEqual([]);
  await act(async () => oldEmit?.({ type: "session", session_id: "s1" }));
  expect(readMessages()).toEqual([]);
  expect(readFailedSubmissions("draft:general")).toEqual([]);
  await act(async () => updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: "a" }));
  expect(readMessages().some((message) => message.content === "A private draft")).toBe(true);
});

it("ignores an old account's replacement receipt after a principal switch", async () => {
  updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: "a" });
  fixture.session = completedServerSession();
  fixture.connected = true;
  seedUnsentSubmission("A private draft");
  let release!: () => void;
  fixture.replacementPending = new Promise<void>((resolve) => { release = resolve; });
  render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
  await act(async () => fireEvent.click(screen.getByText("Load")));
  await act(async () => fireEvent.click(screen.getByText("Edit first unsent")));
  expect(fixture.replacementCalls).toHaveLength(1);
  await act(async () => updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: "b" }));
  await act(async () => release());
  expect(readMessages()).toEqual([]);
  expect(fixture.sent).toEqual([]);
  expect(readFailedSubmissions("s1")).toEqual([]);
  await act(async () => updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: "a" }));
  expect(readFailedSubmissions("s1")[0].content).toBe("Edited offline");
});

it("durably edits an unsent message with its original attachment and request scope", async () => {
  fixture.session = completedServerSession();
  fixture.connected = true;
  storeFailedSubmission("s1", { submissionId: "original-edit", content: "Original", requestSnapshot: {
    content: "Original", capability: "chat", language: "en", enabledTools: ["reason"], knowledgeBases: ["original-kb"],
    attachments: [{ type: "image", base64: "YWJj", filename: "source.png" }],
  } });
  render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
  await act(async () => fireEvent.click(screen.getByText("Load")));
  await act(async () => fireEvent.click(screen.getByText("Edit first unsent")));
  expect(fixture.replacementCalls).toHaveLength(1);
  expect(fixture.replacementCalls[0].original).toBe("original-edit");
  const command = fixture.replacementCalls[0].request;
  expect(command).toMatchObject({ content: "Edited offline", knowledge_bases: ["original-kb"], tools: ["reason"],
    attachments: [{ type: "upload", upload_id: "up-1" }] });
  expect(command.client_submission_id).not.toBe("original-edit");
  expect(fixture.sent).toEqual([{ type: "subscribe_turn", turn_id: "edited-turn", after_seq: 0 }]);
  expect(readFailedSubmissions("s1")).toHaveLength(1);
  expect(readMessages().filter((message) => message.role === "user" && message.content.includes("offline"))).toHaveLength(1);
});

it("replays the same edit reservation after a lost recovery receipt and reload", async () => {
  fixture.session = completedServerSession();
  fixture.connected = true;
  fixture.replacementFails = true;
  seedUnsentSubmission();
  const first = render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
  await act(async () => fireEvent.click(screen.getByText("Load")));
  await act(async () => fireEvent.click(screen.getByText("Edit first unsent")));
  const originalRequest = fixture.replacementCalls[0].request;
  expect(fixture.sent).toHaveLength(0);
  expect(readFailedSubmissions("s1")).toHaveLength(1);
  first.unmount();
  fixture.replacementFails = false;
  fixture.replacementSupported = true;
  render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
  await act(async () => fireEvent.click(screen.getByText("Load")));
  await act(async () => fireEvent.click(screen.getByText("Retry first unsent")));
  expect(fixture.replacementCalls[1].request).toEqual(originalRequest);
  expect(fixture.sent).toEqual([{ type: "subscribe_turn", turn_id: "edited-turn", after_seq: 0 }]);
});

it("resolves an uncertain predecessor before chaining an edit and retries the latest leaf", async () => {
  fixture.session = completedServerSession();
  fixture.connected = true;
  fixture.replacementFailureAt = 1;
  seedUnsentSubmission();
  render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
  await act(async () => fireEvent.click(screen.getByText("Load")));
  await act(async () => fireEvent.click(screen.getByText("Edit first unsent")));
  fixture.replacementFailureAt = 3;
  await act(async () => fireEvent.click(screen.getByText("Edit second version")));
  expect(fixture.replacementCalls).toHaveLength(3);
  expect(fixture.replacementCalls[1]).toEqual(fixture.replacementCalls[0]);
  expect(fixture.replacementCalls[2].original).toBe(fixture.replacementCalls[0].request.client_submission_id);
  expect(readFailedSubmissions("s1")).toHaveLength(1);
  expect(readFailedSubmissions("s1")[0].content).toBe("Second edit");
  await act(async () => fireEvent.click(screen.getByText("Retry first unsent")));
  expect(fixture.replacementCalls[3]).toEqual(fixture.replacementCalls[2]);
});

it("does not fence the original when only a text fallback of the edited request fits", async () => {
  fixture.session = completedServerSession();
  fixture.connected = true;
  seedUnsentSubmission();
  render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
  await act(async () => fireEvent.click(screen.getByText("Load")));
  for (const storage of [localStorage, sessionStorage]) {
    const write = storage.setItem.bind(storage);
    vi.spyOn(storage, "setItem").mockImplementation((key, value) => {
      if (value.includes("replacementRequest")) throw new Error("Full edit exceeds quota");
      write(key, value);
    });
  }
  await act(async () => fireEvent.click(screen.getByText("Edit first unsent")));
  expect(fixture.replacementCalls).toHaveLength(0);
  expect(fixture.sent).toHaveLength(0);
  expect(readMessages().at(-1)?.content).toBe("Hello offline");
  expect(readFailedSubmissions("s1").some((record) => record.content === "Hello offline")).toBe(true);
});
