// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/features/chat/ChatStateAdapter.tsx.
/** What the student does with a conversation besides asking: begin one, change its settings or its
 *  title, look at another version, delete a question. */
import type { ConversationReader, ConversationReaderServer } from "./conversation-reader";
import type { Conversations } from "./conversation-reducer";
import type { ConversationSettings, SessionConfiguration } from "./conversation-state";
import { readFailedSubmissions } from "./failed-submissions";
import { persistedBranchSelections } from "./message-branches";
import { resolvePersistedMessage } from "./optimistic-id";
import type { TurnReport } from "./turn-report";
import { draftFailedSubmissionKey } from "./unsent-message";

/** What deleting a question has removed. */
export interface DeletedQuestion {
  /** The side chats that were about one of the deleted messages and stand alone now. */
  detachedThreadIds: string[];
  deletedMessageIds: number[];
}

export interface ConversationChangesServer
  extends Pick<ConversationReaderServer, "updateBranchSelection"> {
  updateSessionTitle(sessionId: string, title: string): Promise<{ title: string }>;
  deleteMessage(sessionId: string, messageId: number): Promise<DeletedQuestion>;
}

export interface ConversationChangesOptions {
  conversations: Conversations;
  reader: ConversationReader;
  server: ConversationChangesServer;
  report: TurnReport;
  newDraftKey(): string;
  /** Changes when the account does, or when the page is gone: what was asked before is void. */
  generation(): number;
}

export interface ConversationChanges {
  /** Begin a new conversation and open it. It offers the first messages that were never sent.
   *  Returns its key. */
  startConversation(configuration?: SessionConfiguration): string;
  /** The same, unless a conversation is open. An open one without messages takes the unsent ones. */
  ensureConversation(): void;
  /** Set up a conversation, by default the open one, as if it had been started like this. */
  configure(configuration: SessionConfiguration, key?: string): void;
  /** Change what the next questions in the open conversation are asked with. */
  change(settings: Partial<ConversationSettings>): void;
  /** Rename the open conversation. Fails when the server does. */
  rename(title: string): Promise<void>;
  /** Show another version of what follows a message; `null` is the start. */
  showVersion(parentMessageId: number | null, childId: number): void;
  /** Delete a question together with its answer. Nothing is deleted while an answer is running. */
  deleteQuestion(messageId: number): Promise<DeletedQuestion>;
}

export function createConversationChanges(
  options: ConversationChangesOptions,
): ConversationChanges {
  const { conversations, reader, server, report, newDraftKey, generation } = options;
  const { dispatch, step } = conversations;

  function openConversation() {
    const { selectedKey: key, sessions } = conversations.get();
    const session = key ? sessions[key] : undefined;
    return key && session ? { key, session } : undefined;
  }

  const ensureDraft = (key: string) => {
    // One that is still on its way in another new conversation can arrive yet.
    const onTheirWay = new Set(Object.values(conversations.get().sessions).flatMap(
      ({ isStreaming, sessionId, messages }) => isStreaming && !sessionId
        ? messages.flatMap(({ failedSubmissionId }) => failedSubmissionId ?? []) : []));
    dispatch({
      type: "ENSURE_DRAFT_SESSION",
      key,
      failedRecords: readFailedSubmissions(draftFailedSubmissionKey())
        .filter(({ submissionId }) => !submissionId || !onTheirWay.has(submissionId)),
    });
  };

  async function deleteQuestion(messageId: number): Promise<DeletedQuestion> {
    const nothing: DeletedQuestion = { detachedThreadIds: [], deletedMessageIds: [] };
    const asked = generation();
    const open = openConversation();
    if (!open?.session.sessionId || open.session.isStreaming) return nothing;
    const { key, session } = open;
    const { sessionId } = open.session;
    const failed = () => {
      if (asked === generation()) report.onProblem({ code: "deleteFailed" });
      return nothing;
    };
    let savedId: number | undefined;
    try {
      // The row may still have its temporary id: look the message up in what the server returns.
      savedId = (await resolvePersistedMessage(
        session.messages, messageId, "user",
        // In the background: the student may have gone to another conversation.
        () => reader.read(sessionId, { revalidate: true, transcriptOnly: true }),
      ))?.id;
    } catch {
      return failed();
    }
    if (typeof savedId !== "number" || savedId < 0 || asked !== generation()) return failed();
    try {
      const deleted = await server.deleteMessage(sessionId, savedId);
      step(() => {
        dispatch({ type: "DELETE_TURN", key, messageId: savedId });
        report.onNotice({ code: "conversationsChanged" });
      });
      return deleted;
    } catch (error) {
      console.error("Failed to delete turn:", error);
      return failed();
    }
  }

  return {
    startConversation(configuration) {
      const key = newDraftKey();
      step(() => {
        dispatch({ type: "NEW_SESSION", key, configuration });
        ensureDraft(key);
      });
      return key;
    },
    ensureConversation: () => ensureDraft(newDraftKey()),
    configure: (configuration, key) => dispatch({ type: "CONFIGURE_SESSION", key, configuration }),
    change(settings) {
      const { masteryPathId, masterySessionMode } = settings;
      dispatch({
        type: "CHANGE_SETTINGS",
        settings: {
          ...settings,
          ...(masteryPathId !== undefined ? { masteryPathId: masteryPathId?.trim() || null } : {}),
          ...(masterySessionMode !== undefined
            ? { masterySessionMode: masterySessionMode?.trim() || null } : {}),
        },
      });
    },
    async rename(title) {
      const wanted = title.trim();
      const open = openConversation();
      if (!wanted || !open?.session.sessionId) return;
      const { title: saved } = await server.updateSessionTitle(open.session.sessionId, wanted);
      dispatch({ type: "SET_SESSION_TITLE", key: open.key, title: saved || wanted });
    },
    showVersion(parentMessageId, childId) {
      const open = openConversation();
      if (!open) return;
      const { key, session } = open;
      const parentKey = String(parentMessageId ?? "null");
      dispatch({ type: "SET_SELECTED_BRANCH", key, parentKey, childId });
      if (!session.sessionId || childId < 0) return;
      const selections = persistedBranchSelections({
        ...session.selectedBranches, [parentKey]: childId,
      });
      if (Object.keys(selections).length === 0) return;
      // The server's copy only matters when the conversation is read again.
      server.updateBranchSelection(session.sessionId, selections).catch((error) => {
        console.warn("Failed to persist branch selection:", error);
      });
    },
    deleteQuestion,
  };
}
