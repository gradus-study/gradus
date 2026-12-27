// Modified by the Gradus project, 2026.
// Edits and retries of saved questions use current settings while unsent edits preserve their original request.
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { fixture, recoverySessionApiMock, recoveryTurnClientMock, recoveryUploadsMock } from "./helpers/failed-submission-recovery-mocks";

import { ChatStateAdapterProvider } from "@/features/chat/ChatStateAdapter";
import { readFailedSubmissions, storeFailedSubmission } from "@/core/turn/failed-submissions";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { cleanupRecovery, completedServerSession, Harness, readMessages, seedUnsentSubmission, setupRecovery } from "./helpers/failed-submission-recovery";
vi.mock("@/core/turn/UnifiedTurnClient", () => recoveryTurnClientMock());
vi.mock("@/core/turn/file-uploads", () => recoveryUploadsMock());
vi.mock("@/lib/session-api", () => recoverySessionApiMock());
beforeEach(setupRecovery);
afterEach(cleanupRecovery);

it("preserves an original unsent draft when the backend lacks atomic replacement", async () => {
  fixture.session = completedServerSession();
  fixture.replacementSupported = false;
  seedUnsentSubmission("Original unsupported draft");
  render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
  await act(async () => fireEvent.click(screen.getByText("Load")));
  const before = readFailedSubmissions("s1");
  await act(async () => fireEvent.click(screen.getByText("Edit first unsent")));
  expect(fixture.replacementCalls).toEqual([]);
  expect(fixture.sent).toEqual([]);
  expect(readFailedSubmissions("s1")).toEqual(before);
  expect(readMessages().some(message => message.content === "Original unsupported draft")).toBe(true);
});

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

it("resends a saved failed turn with the model and reply language selected now", async () => {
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
          content: "B",
          capability: "chat",
          language: "en",
          llmSelection: { model_id: "model-a", profile_id: "profile-a" },
        },
      },
    }, {
      id: 4,
      session_id: "s1",
      role: "assistant",
      content: "the turn failed",
      events: [],
      attachments: [],
      created_at: 4,
      parent_message_id: 3,
    }],
  };
  fixture.connected = true;
  render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
  await act(async () => { fireEvent.click(screen.getByText("Load")); });
  await act(async () => { fireEvent.click(screen.getByText("Change live settings")); });
  await act(async () => { fireEvent.click(screen.getByText("Resend")); });
  expect(fixture.sent.at(-1)).toMatchObject({
    type: "regenerate",
    session_id: "s1",
    overrides: {
      replay_snapshot: true,
      llm_selection: { model_id: "other-model", profile_id: "other-profile" },
      language: "zh",
    },
  });
});

it("keeps the original settings when an unsent message is edited", async () => {
  fixture.session = completedServerSession();
  fixture.connected = true;
  storeFailedSubmission("s1", { submissionId: "original-edit", content: "Original", requestSnapshot: {
    content: "Original", capability: "chat", language: "en",
    llmSelection: { model_id: "model-a", profile_id: "profile-a" },
    enabledTools: [], knowledgeBases: [],
  } });
  render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
  await act(async () => { fireEvent.click(screen.getByText("Load")); });
  await act(async () => { fireEvent.click(screen.getByText("Change live settings")); });
  await act(async () => { fireEvent.click(screen.getByText("Edit first unsent")); });
  expect(fixture.replacementCalls).toHaveLength(1);
  // An unsent submission keeps its own parameters: its submission id may
  // already be reserved, and a changed request would no longer match it.
  expect(fixture.replacementCalls[0].request).toMatchObject({
    llm_selection: { model_id: "model-a", profile_id: "profile-a" },
    language: "en",
  });
});
