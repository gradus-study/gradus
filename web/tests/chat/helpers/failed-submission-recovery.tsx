// Modified by the Gradus project, 2026.

// Shared recovery controls expose unsent-message state and prepare isolated recovery scenarios.
import { fixture } from "./failed-submission-recovery-mocks";

import { writeStoredResponseLanguage } from "@/context/app-shell-storage";
import {
  ChatStateAdapterProvider,
  useChatStateAdapter,
} from "@/features/chat/ChatStateAdapter";
import { initI18n } from "@/i18n/init";
import {
  readFailedSubmissions,
  storeFailedSubmission
} from "@/core/turn/failed-submissions";
import { buildVisiblePath } from "@/core/turn/message-branches";
import { updateRecoveryPrincipal } from "@/core/account/recovery-principal";
import {
  SUBMIT_CONNECT_RETRY_INTERVAL_MS,
  SUBMIT_CONNECT_RETRY_LIMIT,
} from "@/core/turn/send-retry";
import { screen } from "@testing-library/react";
import { useEffect, useState } from "react";
import { vi } from "vitest";

initI18n("en");

export const GIVE_UP_MS =
  SUBMIT_CONNECT_RETRY_LIMIT * SUBMIT_CONNECT_RETRY_INTERVAL_MS + 400;



/** A server transcript: one completed user/assistant exchange. */
export function completedServerSession() {
  return {
    id: "s1",
    session_id: "s1",
    title: "Chat",
    created_at: 1,
    updated_at: Date.now() / 1000,
    status: "completed",
    messages: [
      {
        id: 1,
        session_id: "s1",
        role: "user",
        content: "hi",
        events: [],
        attachments: [],
        created_at: 1,
        parent_message_id: null,
      },
      {
        id: 2,
        session_id: "s1",
        role: "assistant",
        content: "hello",
        events: [],
        attachments: [],
        created_at: 2,
        parent_message_id: 1,
      },
    ],
    preferences: {},
  };
}

export function seedUnsentSubmission(content = "Hello offline") {
  return storeFailedSubmission("s1", {
    content,
    capability: "chat",
    requestSnapshot: {
      content,
      capability: "chat",
      enabledTools: [],
      knowledgeBases: [],
      language: "en",
    },
  });
}

export function Harness() {
  const [discardResult, setDiscardResult] = useState<boolean | null>(null);
  const { state, sendMessage, resendLastMessage, loadSession, cancelStreamingTurn,
    configureSession, newSession, setPersonaSelection, setLLMSelection,
    discardFailedSubmission, switchBranch, editMessage, retryFailedSubmission } =
    useChatStateAdapter();
  return (
    <>
      <button onClick={() => void loadSession("s1")}>Load</button>
      <button onClick={() => newSession()}>New</button>
      <button onClick={() => void loadSession("new-session")}>Load new</button>
      <button onClick={() => void loadSession("s1", { revalidate: true })}>Revalidate</button>
      <button onClick={() => {
        const first = state.messages.find(message => message.failedSubmission);
        if (first?.id !== undefined) discardFailedSubmission(first.id);
      }}>Discard first</button>
      <button onClick={() => {
        const last = state.messages.at(-1);
        if (last?.id !== undefined) discardFailedSubmission(last.id);
      }}>Discard last</button>
      <button onClick={() => discardFailedSubmission(1)}>Discard saved</button>
      <div data-testid="visible">{JSON.stringify(buildVisiblePath(
        state.messages, state.selectedBranches,
      ).messages.map(message => message.content))}</div>
      <button onClick={() => sendMessage("Hello offline")}>Send</button>
      <button onClick={() => sendMessage("Second offline")}>Send another</button>
      <button onClick={() => sendMessage("", [{ type: "image", filename: "figure.png", base64: "YWJj" }])}>Send image only</button>
      <button onClick={() => void resendLastMessage()}>Resend</button>
      <button onClick={() => {
        const draft = state.messages.find((message) => message.failedSubmission);
        if (typeof draft?.id === "number") void editMessage(draft.id, "Edited offline");
      }}>Edit first unsent</button>
      <button onClick={() => {
        const draft = state.messages.find((message) => message.failedSubmission);
        if (typeof draft?.id === "number") void editMessage(draft.id, "Second edit");
      }}>Edit second version</button>
      <button onClick={() => {
        const saved = [...state.messages].reverse().find((message) =>
          message.role === "user" && !message.failedSubmission && message.requestSnapshot);
        if (typeof saved?.id === "number") void editMessage(saved.id, "Edited with new settings");
      }}>Edit saved question</button>
      <button onClick={() => {
        const draft = state.messages.find((message) => message.failedSubmission);
        if (typeof draft?.id === "number") void retryFailedSubmission(draft.id);
      }}>Retry first unsent</button>
      <button onClick={cancelStreamingTurn}>Stop</button>
      <button onClick={() => {
        const draft = [...state.messages].reverse().find((message) => message.failedSubmission);
        if (typeof draft?.id === "number") setDiscardResult(discardFailedSubmission(draft.id));
      }}>Discard unsent</button>
      <button onClick={() => {
        const draft = state.messages.find((message) => message.failedSubmission);
        if (typeof draft?.id === "number") setDiscardResult(discardFailedSubmission(draft.id));
      }}>Discard first unsent</button>
      <button onClick={() => {
        const drafts = state.messages.filter((message) => message.failedSubmission);
        if (typeof drafts[0]?.id === "number" && typeof drafts[1]?.id === "number") {
          switchBranch(drafts[0].parentMessageId ?? null, drafts[0].id);
          switchBranch(drafts[0].id, drafts[1].id);
        }
      }}>Select unsent branch</button>
      <div data-testid="discardResult">{String(discardResult)}</div>
      <div data-testid="references">{JSON.stringify({
        messages: state.messages.map((message) => ({ id: message.id, content: message.content, parentMessageId: message.parentMessageId })),
        selectedBranches: state.selectedBranches,
      })}</div>
      <button onClick={() => {
        configureSession({
          capability: "deep_research", workspaceMode: "mastery_path",
          workspaceId: "other-workspace",
          masteryPathId: "other-path", masterySessionMode: "study",
        });
        setPersonaSelection("other-persona");
        setLLMSelection({ model_id: "other-model", profile_id: "other-profile" });
        writeStoredResponseLanguage("zh");
      }}>Change live settings</button>
      <div data-testid="submissionFailed">
        {String(state.submissionFailed)}
      </div>
      <div data-testid="lastTurnFailed">{String(state.lastTurnFailed)}</div>
      <div data-testid="capability">{state.activeCapability}</div>
      <div data-testid="submissionNeedsReview">{String(state.submissionNeedsReview)}</div>
      <div data-testid="submissionNotSaved">{String(state.submissionNotSaved)}</div>
      <div data-testid="messages">
        {JSON.stringify(
          state.messages.map((message) => ({
            role: message.role,
            content: message.content,
            failed: message.failedSubmission === true,
          })),
        )}
      </div>
      <div data-testid="stored">
        {JSON.stringify(readFailedSubmissions("s1"))}
      </div>
    </>
  );
}

export function BootstrapDraft() {
  const { newSession } = useChatStateAdapter();
  useEffect(() => {
    newSession({ capability: "deep_research" });
  }, [newSession]);
  return null;
}

export function PersistentProviderRoutes() {
  const [onChat, setOnChat] = useState(true);
  return (
    <ChatStateAdapterProvider>
      <button onClick={() => setOnChat((value) => !value)}>Toggle chat route</button>
      {onChat ? <BootstrapDraft /> : null}
      <Harness />
    </ChatStateAdapterProvider>
  );
}

export function readMessages() {
  return JSON.parse(
    screen.getByTestId("messages").textContent ?? "[]",
  ) as Array<{ role: string; content: string; failed: boolean }>;
}

export function readStoredKeys() {
  return readFailedSubmissions("s1").length ? ["s1"] : [];
}

export function setupRecovery() {
  updateRecoveryPrincipal({ enabled: false, authenticated: true });
  localStorage.clear();
  sessionStorage.clear();
  fixture.connected = false;
  fixture.sent = [];
  fixture.deleted = [];
  fixture.emit = undefined;
  fixture.close = undefined;
  fixture.replacementCalls = [];
  fixture.replacementFails = false;
  fixture.replacementSupported = true;
  fixture.replacementFailureAt = 0;
  fixture.replacementPending = null;
}

export function cleanupRecovery() { vi.restoreAllMocks(); }
