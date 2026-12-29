// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/features/chat/ChatStateAdapter.tsx.
/** Bringing what the server saved of a conversation onto the page: when it is opened, when another
 *  page has added to it, and before a request that depends on what the student has seen. */
import type { AnswerSteps } from "./answer-steps";
import { parseAnswerBy } from "./answerer";
import type { Conversations } from "./conversation-reducer";
import type { MessageItem, SessionEntry, SessionRuntimeStatus } from "./conversation-state";
import {
  clearFailedSubmission,
  readFailedSubmissions,
  serverContainsFailedSubmission,
} from "./failed-submissions";
import { resolveLoadedRunStatus } from "./idle-recovery";
import { restoreSessionCapability } from "./mastery-capability";
import {
  buildVisiblePath,
  persistedBranchSelections,
  selectPathTo,
  tipMessageId,
} from "./message-branches";
import { nextOptimisticId } from "./optimistic-id";
import {
  asLLMSelection,
  asStringArray,
  hydrateMessages,
  normalizeSelectedBranches,
} from "./saved-conversation";
import type { SessionDetail } from "./session-message";
import { askInTime } from "./time-limit";
import { restoredFailedMessage } from "./unsent-message";
import { normalizeWorkspaceMode } from "./workspace-mode";

export interface ConversationReaderServer {
  getSession(sessionId: string, signal?: AbortSignal): Promise<SessionDetail>;
  updateBranchSelection(sessionId: string, selectedBranches: Record<string, number>): Promise<void>;
}

export interface ConversationReaderOptions {
  conversations: Conversations;
  server: ConversationReaderServer;
  steps: AnswerSteps;
  /** Ask for the events of a turn from its start. A parked one waits for the student's answer and
   *  does not count as running. */
  follow(key: string, turnId: string, state: { parked: boolean }): void;
  /** Changes when the account does, or when the page is gone: what was asked before is void. */
  generation(): number;
  language(): string;
  /** After this long without news a turn is not believed to be running any more. */
  answerTimeoutMs(): number;
}

export interface ReadOptions {
  signal?: AbortSignal;
  revalidate?: boolean;
  /** Put this message on the visible path, whatever version was last chosen. */
  revealMessageId?: number;
  /** With ``revalidate``: leave the composer's settings as they are. */
  transcriptOnly?: boolean;
}

export interface SeenMessages {
  messages: MessageItem[];
  seen: Set<number>;
  /** Saved ids by the temporary id this page gave its own row. */
  savedIds: Map<number, number>;
}

export interface ConversationReader {
  /** Select a conversation already in memory. False when it is not, so it has to be read. */
  showCached(sessionId: string): boolean;
  /** Read a conversation and show it. Undefined when the answer came too late to be used. */
  read(sessionId: string, options?: ReadOptions): Promise<MessageItem[] | undefined>;
  /** Refresh one saved message without changing the rest of the conversation. */
  readMessage(sessionId: string, messageId: number): Promise<void>;
  /** The server has turns of another page here. `questionId` is this page's latest saved question,
   *  when there is one to keep on screen. */
  noteMissedTurns(key: string, questionId?: number): void;
  hasMissedTurns(key: string): boolean;
  /** Read each conversation that lacks turns again, if it is quiet. */
  readMissedTurns(): void;
  /** What of the conversation the student has seen. Asks the server only when it has to. */
  readSeen(session: SessionEntry): SeenMessages | Promise<SeenMessages>;
  /** The account has changed. */
  reset(): void;
}

export function createConversationReader({
  conversations, server, steps, follow, generation, language, answerTimeoutMs,
}: ConversationReaderOptions): ConversationReader {
  // Parked (``waiting_input``) turns already resubscribed to on load, keyed
  // ``<sessionKey>:<turnId>``. A parked turn keeps the conversation's lease
  // while it waits, and its ask_user card exists only in the live event
  // stream (no assistant row is persisted until the turn settles), so opening
  // the conversation must replay that stream or the card is unreachable.
  const followedParkedTurns = new Set<string>();
  // Conversations known to differ from the server because of another page, until they are read
  // again, with the question to keep on screen.
  const missed = new Map<string, number | undefined>();

  async function read(sessionId: string, options?: ReadOptions) {
    const started = generation();
    const given = options?.signal;
    const session = await (given
      ? server.getSession(sessionId, given)
      : askInTime((signal) => server.getSession(sessionId, signal)));
    if (options?.signal?.aborted || started !== generation()) return;
    const key = session.session_id || session.id;
    const activeTurn = Array.isArray(session.active_turns)
      ? session.active_turns[0]
      : undefined;
    if (options?.revalidate) {
      // Background refresh of a session already on screen. Drop the whole
      // snapshot — data *and* the re-subscribe below — once a turn is live
      // locally: this tab is already receiving that turn's events, so
      // re-subscribing from ``after_seq: 0`` would replay them on top of
      // what we have, and the snapshot predates the turn anyway.
      const local = conversations.get().sessions[key];
      if (!local || local.isStreaming || local.status === "running") return;
    }
    steps.startOver(key);
    const messages = hydrateMessages(session.messages ?? []);
    const savedBranches = normalizeSelectedBranches(session.preferences?.selected_branches);
    const selectedBranches = options?.revealMessageId === undefined
      ? savedBranches
      : selectPathTo(messages, savedBranches, options.revealMessageId);
    const loadedWorkspaceMode = normalizeWorkspaceMode(
      session.preferences?.workspace_mode,
      session.preferences?.capability,
    );
    const storedAnswerBy = session.preferences?.answer_by;
    // A stored `running` is only believable while it is recent — see
    // `resolveLoadedRunStatus`. A turn the backend never got to close out
    // (crash, restart) would otherwise open the conversation into a
    // permanent "answering" state: Stop instead of Send, with no stream to
    // stop and no way back except starting a new conversation.
    const loadedStatus = resolveLoadedRunStatus(
      (session.status as SessionRuntimeStatus | undefined) ||
        (activeTurn ? "running" : "idle"),
      Number(session.updated_at) > 0 ? Number(session.updated_at) * 1000 : 0,
      Date.now(),
      answerTimeoutMs(),
    );
    // Restore every pending submission. A matching client_submission_id on
    // a persisted user row is the only evidence that this particular send
    // was accepted; equal text from another tab is not enough.
    let restoredMessages = messages;
    let restoredStatus = loadedStatus;
    const pendingRecords = readFailedSubmissions(key).filter(record => {
      if (!serverContainsFailedSubmission(session.messages ?? [], record)) return true;
      clearFailedSubmission(key, record.submissionId);
      return false;
    });
    // A background refresh must reconcile pending records exactly like a
    // foreground load; otherwise they vanish until the next full reload.
    if (loadedStatus !== "running") {
      for (const failedRecord of pendingRecords) {
        restoredMessages = [
          ...restoredMessages,
          restoredFailedMessage(
            failedRecord,
            tipMessageId(buildVisiblePath(
              restoredMessages,
              selectedBranches,
            ).messages),
          ),
        ];
        restoredStatus = "failed";
      }
    }
    if (loadedStatus !== "running") {
      for (const local of conversations.get().sessions[key]?.messages ?? []) {
        if (!local.failedSubmission || !local.failedSubmissionNotSaved ||
            !local.failedSubmissionId ||
            serverContainsFailedSubmission(session.messages ?? [], { submissionId: local.failedSubmissionId }) ||
            restoredMessages.some(message => message.failedSubmissionId === local.failedSubmissionId)) continue;
        restoredMessages = [...restoredMessages, {
          ...local,
          parentMessageId: tipMessageId(buildVisiblePath(
            restoredMessages,
            selectedBranches,
          ).messages),
        }];
        restoredStatus = "failed";
      }
    }
    // A turn that is still running has no assistant row on the server yet
    // (it is saved when the turn settles). Give the reply a row of its own
    // under the question, as sending does, so the generating state shows on
    // the new turn at once — not on the previous answer, and not nowhere
    // until the first replayed event arrives.
    const resumedTurnId = activeTurn?.turn_id || activeTurn?.id || "";
    const resumedTip = restoredMessages[restoredMessages.length - 1];
    if (
      resumedTurnId &&
      loadedStatus === "running" &&
      resumedTip?.role === "user" &&
      !resumedTip.failedSubmission
    ) {
      const placeholder: MessageItem = {
        id: nextOptimisticId(),
        role: "assistant",
        content: "",
        rawContent: "",
        events: [],
        capability:
          restoreSessionCapability(
            session.preferences?.capability,
            loadedWorkspaceMode,
          ) ?? "",
        parentMessageId: resumedTip.id ?? null,
      };
      restoredMessages = [...restoredMessages, placeholder];
    }
    conversations.step(() => {
      conversations.dispatch({
        ...(options?.revalidate
          ? { type: "REVALIDATE_SESSION", transcriptOnly: options.transcriptOnly }
          : { type: "LOAD_SESSION" }),
        key,
        sessionId: key,
        title: session.title || "",
        messages: restoredMessages,
        activeTurnId: activeTurn?.turn_id || activeTurn?.id || null,
        status: restoredStatus,
        serverStatus: loadedStatus,
        tools: Array.isArray(session.preferences?.tools)
          ? session.preferences.tools
          : [],
        capability: restoreSessionCapability(
          session.preferences?.capability,
          loadedWorkspaceMode,
        ),
        workspaceMode: loadedWorkspaceMode,
        knowledgeBases: Array.isArray(session.preferences?.knowledge_bases)
          ? session.preferences.knowledge_bases
          : [],
        llmSelection: asLLMSelection(session.preferences?.llm_selection),
        masteryPathId:
          typeof session.preferences?.mastery_path_id === "string"
            ? session.preferences.mastery_path_id
            : null,
        masterySessionMode:
          typeof session.preferences?.mastery_session_mode === "string"
            ? session.preferences.mastery_session_mode
            : null,
        createTarget:
          typeof session.preferences?.create_target === "string"
            ? session.preferences.create_target || null
            : null,
        workspaceId: session.preferences?.workspace_id || null,
        personaSelection:
          typeof session.preferences?.persona === "string"
            ? session.preferences.persona
            : "",
        answerBy: parseAnswerBy(storedAnswerBy) ? storedAnswerBy : null,
        resourceSelection: {
          skills: asStringArray(session.preferences?.skills),
          mcp: asStringArray(session.preferences?.mcp),
        },
        // Historical session language does not replace the account setting.
        language: language(),
        selectedBranches,
      });
      if (JSON.stringify(selectedBranches) !== JSON.stringify(savedBranches)) {
        // Otherwise the next reload would go back to the version chosen before.
        server.updateBranchSelection(key, persistedBranchSelections(selectedBranches)).catch((err) => {
          console.warn("Failed to persist branch selection:", err);
        });
      }
      const activeTurnId = activeTurn?.turn_id || activeTurn?.id || "";
      if (activeTurnId && loadedStatus === "running") {
        // Reached on a revalidate too, when the turn is live on the server but
        // not in this tab (started in another tab, or our socket dropped) —
        // that is exactly the case that still needs a subscribe. A turn we
        // just judged stale is not one of them: subscribing would open a
        // socket for a turn that will never speak again.
        follow(key, activeTurnId, { parked: false });
      } else if (activeTurnId && String(session.status || "") === "waiting_input") {
        // A parked turn still owns the conversation's lease, and its ask_user
        // card only lives in the live event stream: nothing about the pause is
        // persisted as a message until the turn settles. Without a
        // resubscribe, a reload loses the card while the turn keeps waiting —
        // the user can neither answer nor send, and only a backend restart
        // recovers the conversation. Once per turn per tab is enough; the
        // reducer de-duplicates a replayed stream anyway.
        const resumeKey = `${key}:${activeTurnId}`;
        if (!followedParkedTurns.has(resumeKey)) {
          followedParkedTurns.add(resumeKey);
          follow(key, activeTurnId, { parked: true });
        }
      }
    });
    return messages;
  }

  async function readMessage(sessionId: string, messageId: number): Promise<void> {
    const started = generation();
    const session = await askInTime((signal) => server.getSession(sessionId, signal));
    if (started !== generation()) return;
    const message = hydrateMessages(session.messages ?? [])
      .find((candidate) => candidate.id === messageId && candidate.role === "assistant");
    if (!message) return;
    const key = session.session_id || session.id;
    conversations.step(() => {
      conversations.dispatch({ type: "REPLACE_SAVED_MESSAGE", key, message });
    });
  }

  // A queued message can start before the read returns and void it; the entry is put
  // back then, and the end of that turn tries again.
  function readMissedTurns(): void {
    for (const [key, userMessageId] of [...missed]) {
      const session = conversations.get().sessions[key];
      if (session && (session.isStreaming || session.status === "running")) continue;
      missed.delete(key);
      if (!session?.sessionId) continue;
      const retryLater = () => {
        if (!missed.has(key)) missed.set(key, userMessageId);
      };
      read(session.sessionId, {
        revalidate: true,
        transcriptOnly: true,
        revealMessageId: userMessageId,
      })
        .then((messages) => {
          if (!messages) retryLater();
        })
        .catch(retryLater);
    }
  }

  /** The saved rows this page has shown, and the ids of its own rows it never
   *  got an id for, as after Stop or a lost connection. Those are looked up
   *  without touching what is on screen. Of what comes back only this page's
   *  own turns count as seen. */
  function readSeen(session: SessionEntry): SeenMessages | Promise<SeenMessages> {
    const seen = new Set<number>();
    const savedIds = new Map<number, number>();
    const unknown: MessageItem[] = [];
    for (const message of session.messages) {
      if (message.id === undefined) continue;
      if (message.id > 0) seen.add(message.id);
      else unknown.push(message);
    }
    if (!unknown.length || !session.sessionId) {
      return { messages: session.messages, seen, savedIds };
    }
    const addOwnTurns = (messages: MessageItem[]): SeenMessages => {
      const ownQuestions = new Set<number>();
      for (const own of unknown) {
        if (own.role === "assistant") {
          if (own.parentMessageId != null) ownQuestions.add(own.parentMessageId);
          continue;
        }
        // A card answer has no submission id; its text has to do.
        const saved = messages.findLast((message) =>
          message.role === "user" && message.id !== undefined && !seen.has(message.id) &&
          (own.failedSubmissionId
            ? message.failedSubmissionId === own.failedSubmissionId
            : message.content === own.content));
        if (own.id === undefined || saved?.id === undefined) continue;
        savedIds.set(own.id, saved.id);
        seen.add(saved.id);
        ownQuestions.add(saved.id);
      }
      for (const { id, role, parentMessageId } of messages) {
        if (id !== undefined && role === "assistant" && parentMessageId != null &&
            ownQuestions.has(parentMessageId)) seen.add(id);
      }
      return { messages, seen, savedIds };
    };
    const { sessionId } = session;
    return askInTime((signal) => server.getSession(sessionId, signal))
      .then((detail) => addOwnTurns(hydrateMessages(detail.messages ?? [])))
      .catch(() => ({ messages: session.messages, seen, savedIds }));
  }

  return {
    showCached(sessionId) {
      if (!conversations.get().sessions[sessionId]?.messages.length) return false;
      conversations.dispatch({ type: "SELECT_SESSION", key: sessionId });
      return true;
    },
    read,
    readMessage,
    noteMissedTurns: (key, questionId) => void missed.set(key, questionId),
    hasMissedTurns: (key) => missed.has(key),
    readMissedTurns,
    readSeen,
    reset: () => followedParkedTurns.clear(),
  };
}
