// Modified by the Gradus project, 2026.
"use client";

import {
  ConversationChangedError,
  supportsSubmissionReplacement,
} from "@/lib/session-api";
import { uploadInlineFiles } from "@/features/chat/api/file-uploads";
import { refusedFilesMessage } from "@/features/chat/controllers/pending-attachments";
import { releaseSentFiles } from "@/features/chat/controllers/uploads";
import {
  AttachmentsRefusedError,
  filesOfOtherMessages,
  isAttachmentRefusal,
  type MessageAttachment,
  messageFiles,
  wireAttachments,
} from "@/features/chat/model/attachments";

import {
  clearFailedSubmission,
  moveFailedSubmissions,
  readFailedSubmissions,
  storeFailedSubmission,
} from "@/lib/failed-submissions";
import { randomUuid } from "@/lib/random-uuid";
import { newCommandId, PROTOCOL_VERSION } from "@/contracts/parse/turn-command";

import { flushSync } from "react-dom";
import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import type { ClientCommand } from "@/contracts/generated/turn-protocol";
import {
  RESPONSE_LANGUAGE_EVENT,
  RESPONSE_LANGUAGE_STORAGE_KEY,
  readStoredChatResponseTimeout,
  readStoredResponseLanguage,
  resolveResponseLanguage,
  writeStoredActiveSessionId,
} from "@/context/app-shell-storage";
import type {
  StreamEvent,
  ChatMessage,
  LLMSelection,
} from "@/features/chat/model/protocol";
import { UnifiedTurnClient } from "@/features/chat/transport/UnifiedTurnClient";
import { buildStartTurnInput } from "@/features/chat/controllers/buildStartTurnInput";
import { notifySessionsChanged } from "@/lib/session-events";
import {
  getSession,
  replaceSubmission,
  getMessageTrace,
  deleteMessage,
  updateBranchSelection,
  updateSessionTitle,
  type DeleteMessageResult,
} from "@/lib/session-api";
import {
  buildVisiblePath,
  missedEarlierTurns,
  nearestSavedId,
  newestSeenBelow,
  persistedBranchSelections,
  tipMessageId,
} from "@/lib/message-branches";
import { resolvePersistedMessage } from "@/lib/optimistic-id";
import { reportPageRefused } from "@/lib/page-build";
import { recoveryPrincipal, RECOVERY_PRINCIPAL_CHANGED } from "@/lib/recovery-principal";
import {
  SUBMIT_CONNECT_RETRY_INTERVAL_MS,
  SUBMIT_CONNECT_RETRY_LIMIT,
} from "@/lib/send-retry";
import { decideFailedTurnReplay, isFailedTurnVisible } from "@/lib/chat-resend";
import { hasPendingAskUserInMessages, pendingAskUserKeyInMessages } from "@/lib/ask-user-state";
import { notify } from "@/lib/notifications";
import { decideIdleTurnRecovery } from "@/lib/chat-idle-recovery";
import i18n from "i18next";
import { MASTERY_WORKSPACE_MODE } from "@/lib/workspace-mode";
import {
  courseProposalUpdateOf,
  sessionCourseMetaOf,
} from "@/lib/course-binding";
import { createAnswerSteps } from "@/core/turn/answer-steps";
import {
  createConversationReader,
  type ConversationReaderOptions,
} from "@/core/turn/conversation-reader";
import { createConversationReducer } from "@/core/turn/conversation-reducer";
import {
  createSessionEntry,
  emptyResourceSelection,
  ensureSelectedSession,
  initialState,
  type ChatState,
  type DraftNotice,
  type HistoryReferencePayload,
  type MessageItem,
  type MessageRequestSnapshot,
  type ProviderState,
  type QuestionNotebookReferencePayload,
  type QueuedMessage,
  type ResourceSelection,
  type SendMessage,
  type SendMessageOptions,
  type SessionConfiguration,
  type SessionEntry,
  type SessionRuntimeStatus,
} from "@/core/turn/conversation-state";
import { hydrateMessageAttachments } from "@/core/turn/saved-conversation";
import { createStepStore } from "@/core/turn/step-store";
import {
  draftFailedSubmissionKey,
  isRepeatable,
  returnedMessage,
  withCurrentGenerationSettings,
  type ReturnedMessage,
} from "@/core/turn/unsent-message";

export type {
  ChatState,
  DraftNotice,
  MessageItem,
  MessageRequestSnapshot,
  QueuedMessage,
  ResourceSelection,
  SendMessageOptions,
  SessionConfiguration,
};
export type { MessageAttachment, ReturnedMessage };
export { emptyResourceSelection, hydrateMessageAttachments };

const reducer = createConversationReducer({
  responseLanguage: readStoredResponseLanguage,
});

interface Shown {
  conversations: ProviderState;
  /** A message for the composer to take back. */
  returned: ReturnedMessage | null;
}

/** The conversations, changed in steps (see `StepStore`), and the ways to change them. */
function createChatStore(followUp: () => void) {
  const store = createStepStore<Shown>({ conversations: initialState, returned: null }, followUp);
  return {
    store,
    step: store.step,
    /** Always the newest state, also when it has not been drawn yet. */
    stateRef: {
      get current() {
        return store.get().conversations;
      },
    },
    dispatch(action: Parameters<typeof reducer>[1]) {
      const shown = store.get();
      const conversations = reducer(shown.conversations, action);
      if (conversations !== shown.conversations) store.set({ ...shown, conversations });
      // Even then, something may be waiting for a step to end.
      else store.step(() => {});
    },
    setReturned(returned: ReturnedMessage | null) {
      store.set({ ...store.get(), returned });
    },
  };
}

/** The selected conversation's turn has ended and a waiting message follows at once. */
function endsBeforeNextTurn(before: ProviderState, after: ProviderState): boolean {
  const key = before.selectedKey;
  if (!key || after.selectedKey !== key || !before.sessions[key]?.isStreaming) return false;
  const session = after.sessions[key];
  return Boolean(session && !session.isStreaming && session.queuedMessages?.length);
}

/** The last message was never received by the server. */
function isUnsent(session: SessionEntry): boolean {
  const tail = session.messages.at(-1);
  return (
    !session.isStreaming &&
    (session.status === "failed" || session.status === "rejected") &&
    tail?.role === "user" &&
    tail.failedSubmission === true
  );
}

interface SessionStatusSnapshot {
  sessionId: string;
  status: SessionRuntimeStatus;
  activeTurnId: string | null;
  updatedAt: number;
}

// Grace window between the orchestrator's ``done`` event and the actual
// WS disconnect. Keeps the connection alive long enough for post-turn
// pushes like the LLM-generated ``session_meta`` title update to land.
const POST_DONE_DISCONNECT_DELAY_MS = 15_000;

/**
 * How long after DONE to refetch the sidebar so a post-turn title shows up.
 *
 * The title is written *after* the turn finishes (see `title_service`), so the
 * sidebar refresh that `STREAM_END` already triggers necessarily runs before
 * the title exists — it re-reads the list and gets the placeholder that was
 * there all along, which is why a finished conversation could sit on "New
 * conversation" forever.
 *
 * The backend publishes the title as a post-DONE `session_meta` frame and the
 * client holds the socket open for it (above), so that is the primary path —
 * it was broken until the subscription stopped closing itself on DONE
 * (`TurnApplication.subscribe_turn`). This refetch stays as the belt to that
 * brace: a socket dropped between DONE and the title would otherwise lose it
 * with no second chance, and the cost is one list fetch per turn.
 */
const POST_DONE_TITLE_REFRESH_MS = 5_000;

interface ChatContextValue {
  state: ChatState;
  setTools: (tools: string[]) => void;
  setCapability: (cap: string | null) => void;
  setKBs: (kbs: string[]) => void;
  setLLMSelection: (selection: LLMSelection | null) => void;
  setMasteryPathId: (masteryPathId: string | null) => void;
  /** What this mastery conversation is doing — see lib/mastery-mode. */
  setMasterySessionMode: (mode: string | null) => void;
  setPersonaSelection: (persona: string) => void;
  setAnswerBy: (answerBy: string | null) => void;
  setResourceSelection: (selection: ResourceSelection) => void;
  /** Create mode: the artifact kind this conversation authors towards, or
   *  null to leave it. */
  setCreateTarget: (createTarget: string | null) => void;
  setLanguage: (lang: string) => void;
  sendMessage: SendMessage;
  /** Hold a message sent while a turn runs; ``send`` is the turn it becomes
   *  if the running turn never reads it (see ``QueuedMessage``). */
  queueMessage: (
    content: string,
    send: QueuedMessage["send"],
    steerable: boolean,
  ) => void;
  /** A message for the composer to take back; accepted once it has. */
  returnedMessage?: ReturnedMessage | null;
  acceptReturnedMessage?: () => void;
  /** Take a queued message back, from the running turn too if not yet read. */
  withdrawQueuedMessage: (id: string) => void;
  cancelStreamingTurn: () => void;
  /**
   * Deliver the user's reply for a turn that is paused on an
   * ``ask_user`` tool call. Sends the reply via the unified WS so the
   * backend can substitute it into the matching ``role=tool`` message
   * and resume the agentic loop on the **same** turn.
   *
   * Resolves with whether the reply actually reached a turn that was
   * waiting for it. A question card outlives the turn that asked it — a
   * backend restart drops the waiter while the card stays on screen, fully
   * interactive — so "did this land?" has to be answerable by whoever is
   * showing the card, or the learner is left watching a spinner that will
   * never resolve.
   *
   * Accepts a plain string (legacy single-question reply) or a
   * structured object with ``answers`` (v2 multi-question reply).
   */
  submitUserReply: (
    reply:
      | string
      | {
          text?: string;
          answers?: Array<{ questionId: string; text: string }>;
        },
  ) => Promise<boolean>;
  regenerateLastMessage: () => Promise<void>;
  /** Re-send the last user message after a failed turn, preserving the
   *  original request context (attachments, capability, tools, KB, etc.)
   *  so the new turn runs with the same context as the failed one. A saved
   *  failed turn is regenerated with the model and reply language selected
   *  now; an unconfirmed submission is replayed with its own parameters so
   *  its idempotency key still matches. */
  resendLastMessage: () => void;
  deleteTurn: (messageId: number) => Promise<DeleteMessageResult>;
  /** Forget only this browser's unsent recovery copy; never mutate a server turn. */
  discardFailedSubmission: (messageId: number) => boolean;
  /** Re-send a user message under a new branch (sibling of the original).
   *  Uses the composer's current capability / refs — only the text is
   *  taken from ``newContent``. Re-runs the turn from the original's
   *  parent context. */
  editMessage: (messageId: number, newContent: string) => Promise<boolean>;
  retryFailedSubmission: (messageId: number) => Promise<boolean>;
  /** Switch which sibling is currently visible at a branch point. */
  switchBranch: (parentMessageId: number | null, childId: number) => void;
  renameSessionTitle: (title: string) => Promise<void>;
  newSession: (configuration?: SessionConfiguration) => string;
  /** Apply route-owned preferences to an explicit loaded session (or the
   * selected draft). */
  configureSession: (
    configuration: SessionConfiguration,
    sessionKey?: string,
  ) => void;
  /** Fetch a session and apply it. Pass ``revalidate`` when the session is
   *  already on screen (see ``showCachedSession``): the snapshot is then
   *  dropped rather than applied if a turn started meanwhile. */
  loadSession: (
    sessionId: string,
    options?: { signal?: AbortSignal; revalidate?: boolean },
  ) => Promise<MessageItem[] | undefined>;
  /** Select an already-loaded session without fetching. Returns false when
   *  it isn't in memory, i.e. the caller must load it. */
  showCachedSession: (sessionId: string) => boolean;
  /** Lazily fetch one persisted turn trace and retain its compact preview. */
  loadMessageTrace: (sessionId: string, messageId: number) => Promise<void>;
  /** Restore the compact preview when a full trace is collapsed. */
  releaseMessageTrace: (sessionId: string, messageId: number) => void;
  selectedSessionId: string | null;
  sessionStatuses: Record<string, SessionStatusSnapshot>;
  sidebarRefreshToken: number;
}

const ChatCtx = createContext<ChatContextValue | null>(null);

export function ChatStateAdapterProvider({
  children,
}: {
  children: React.ReactNode;
}) {
  const followUpRef = useRef(() => {});
  const [{ store, step, stateRef, dispatch, setReturned }] = useState(() =>
    createChatStore(() => followUpRef.current()),
  );
  const [{ conversations: state, returned }, setShown] = useState(store.get);
  useLayoutEffect(() => {
    let drawn = store.get().conversations;
    const show = () => {
      const next = store.get();
      const ends = endsBeforeNextTurn(drawn, next.conversations);
      drawn = next.conversations;
      // Drawn together with the start of the next turn, the end would never be seen, and the page
      // announces it and refreshes the course map by it.
      if (ends) flushSync(() => setShown(next));
      else setShown(next);
    };
    show();
    return store.subscribe(show);
  }, [store]);
  const runtimeGeneration = useRef(0);
  const followTurnRef = useRef<ConversationReaderOptions["follow"]>(() => {});
  const [{ steps, reader }] = useState(() => {
    const conversations = { get: () => stateRef.current, dispatch, step };
    const steps = createAnswerSteps(conversations, {
      getMessageTrace: (...request) => getMessageTrace(...request),
    });
    const reader = createConversationReader({
      conversations,
      steps,
      server: {
        getSession: (...request) => getSession(...request),
        updateBranchSelection: (...request) => updateBranchSelection(...request),
      },
      follow: (...turn) => followTurnRef.current(...turn),
      generation: () => runtimeGeneration.current,
      language: readStoredResponseLanguage,
      answerTimeoutMs: () => readStoredChatResponseTimeout() * 1000,
    });
    return { steps, reader };
  });
  const loadSession = reader.read;
  const runnersRef = useRef<
    Map<
      string,
      {
        key: string;
        client: UnifiedTurnClient;
        replyCommand?: { fingerprint: string; commandId: string };
      }
    >
  >(new Map());
  // Connections of turns the learner stopped, held until the turn reports what it saved.
  const stoppedClientsRef = useRef<Set<UnifiedTurnClient>>(new Set());
  const draftCounterRef = useRef(0);
  const retryTimersRef = useRef<Set<ReturnType<typeof setTimeout>>>(new Set());
  // Tracks in-flight regenerate requests so we can restore the popped
  // assistant message if the server rejects the request (e.g. ``regenerate_busy``
  // or ``nothing_to_regenerate``). Keyed by session entry key.
  const pendingRegenerateRef = useRef<Map<string, MessageItem>>(new Map());
  const acceptReturnedMessage = useCallback(() => setReturned(null), [setReturned]);
  // Messages and retries that are being prepared and not handed over yet, by their conversation.
  const preparingRef = useRef<Set<{ key: string }>>(new Set());
  // Conversations whose turn has failed or was stopped but is not over: the server is still saving
  // it and takes no other. With the connection that will report its end.
  const endingRef = useRef<Map<string, UnifiedTurnClient>>(new Map());
  // How many turns this page has started, by conversation.
  const startedTurnsRef = useRef<Map<string, number>>(new Map());
  const pendingResendRef = useRef<Map<string, MessageItem>>(new Map());
  const pendingSubmissionIdsRef = useRef<
    Map<string, { storageKey: string; sourceStorageKey?: string; submissionId: string; visibleSubmissionIds: string[] }>
  >(new Map());
  const resolvingResendRef = useRef<Set<string>>(new Set());
  const outdatedNoticeShownRef = useRef(false);
  const principalRef = useRef(recoveryPrincipal());
  const principalResolvedRef = useRef(principalRef.current !== null);

  useEffect(() => {
    const onPrincipalChanged = () => step(() => {
      const principal = recoveryPrincipal();
      if (principal === principalRef.current) return;
      const firstResolution = !principalResolvedRef.current && principalRef.current === null;
      principalRef.current = principal;
      if (principal !== null) principalResolvedRef.current = true;
      if (!firstResolution) {
        runtimeGeneration.current += 1;
        runnersRef.current.forEach(({ client }) => client.disconnect());
        runnersRef.current.clear();
        stoppedClientsRef.current.forEach((client) => client.disconnect());
        stoppedClientsRef.current.clear();
        retryTimersRef.current.forEach(clearTimeout);
        retryTimersRef.current.clear();
        steps.reset();
        pendingSubmissionIdsRef.current.clear();
        pendingRegenerateRef.current.clear();
        pendingResendRef.current.clear();
        resolvingResendRef.current.clear();
        reader.reset();
        preparingRef.current.clear();
        endingRef.current.clear();
        dispatch({ type: "RESET_ACCOUNT" });
        writeStoredActiveSessionId(null);
      }
      dispatch({ type: "ENSURE_DRAFT_SESSION", key: `draft_${Date.now()}_${++draftCounterRef.current}`,
        failedRecords: readFailedSubmissions(draftFailedSubmissionKey()) });
    });
    window.addEventListener(RECOVERY_PRINCIPAL_CHANGED, onPrincipalChanged);
    onPrincipalChanged();
    return () => window.removeEventListener(RECOVERY_PRINCIPAL_CHANGED, onPrincipalChanged);
  }, [dispatch, reader, step, steps]);

  useEffect(() => {
    if (!state.selectedKey) return;
    steps.hideOthers(state.selectedKey);
  }, [state.selectedKey, steps]);

  useEffect(
    () => () => {
      runtimeGeneration.current += 1;
      runnersRef.current.forEach(({ client }) => client.disconnect());
      runnersRef.current.clear();
      stoppedClientsRef.current.forEach((client) => client.disconnect());
      stoppedClientsRef.current.clear();
      retryTimersRef.current.forEach((id) => clearTimeout(id));
      retryTimersRef.current.clear();
      steps.stop();
    },
    [steps],
  );

  const makeDraftKey = useCallback(() => {
    draftCounterRef.current += 1;
    return `draft_${Date.now()}_${draftCounterRef.current}`;
  }, []);

  const moveRunner = useCallback((oldKey: string, newKey: string) => {
    if (oldKey === newKey) return;
    const runner = runnersRef.current.get(oldKey);
    if (!runner) return;
    runnersRef.current.delete(oldKey);
    runner.key = newKey;
    runnersRef.current.set(newKey, runner);
  }, []);

  /** Let the next turn of a conversation use a new connection. The old one stays a while: the DONE
   *  of its turn names the rows the server saved, and without them the next message could not name
   *  its parent. */
  const retireRunner = useCallback((key: string, client: UnifiedTurnClient) => {
    if (runnersRef.current.get(key)?.client === client) runnersRef.current.delete(key);
    stoppedClientsRef.current.add(client);
    const timerId = setTimeout(() => {
      retryTimersRef.current.delete(timerId);
      if (!stoppedClientsRef.current.delete(client)) return;
      client.disconnect();
      if (endingRef.current.get(key) === client) step(() => endingRef.current.delete(key));
    }, POST_DONE_DISCONNECT_DELAY_MS);
    retryTimersRef.current.add(timerId);
  }, [step]);

  /** A turn starts here. If the one before is not over yet, its connection keeps to itself what
   *  that one still reports. */
  const noteTurnStart = useCallback((key: string) => {
    startedTurnsRef.current.set(key, (startedTurnsRef.current.get(key) ?? 0) + 1);
    const ending = endingRef.current.get(key);
    endingRef.current.delete(key);
    if (ending && !stoppedClientsRef.current.has(ending)) retireRunner(key, ending);
  }, [retireRunner]);

  /** While `work` gets a message or a retry ready, nothing else is sent in this conversation. */
  const holdQueueDuring = useCallback(async <R,>(work: () => Promise<R>): Promise<R> => {
    const preparing = { key: stateRef.current.selectedKey ?? "" };
    preparingRef.current.add(preparing);
    try {
      return await work();
    } finally {
      step(() => preparingRef.current.delete(preparing));
    }
  }, [stateRef, step]);

  /** Give this page's rows the ids a finished turn saved them under. Returns
   *  false when the turn reported none, which says nothing about other pages. */
  const settleSavedRows = useCallback((key: string, event: StreamEvent): boolean => {
    const meta = event.metadata as {
      user_message_id?: number;
      assistant_message_id?: number;
      parent_message_id?: number | null;
    } | null;
    const userMessageId = meta?.user_message_id ?? null;
    const assistantMessageId = meta?.assistant_message_id ?? null;
    const savedParentId = meta?.parent_message_id;
    if (userMessageId == null && assistantMessageId == null) return false;
    const session = stateRef.current.sessions[key];
    if (
      userMessageId != null &&
      savedParentId !== undefined &&
      session &&
      (reader.hasMissedTurns(key) ||
        missedEarlierTurns(session.messages, userMessageId, savedParentId))
    ) {
      // The server put this message after turns sent from another page.
      reader.noteMissedTurns(key, userMessageId);
    }
    // A failed turn can still have persisted its user row. Reconcile its
    // id too, or Resend would treat it as an unsaved optimistic row and
    // submit a duplicate user message on the next attempt.
    dispatch({
      type: "RECONCILE_TURN",
      key,
      turnId: event.turn_id || null,
      userMessageId,
      assistantMessageId,
    });
    if (assistantMessageId != null) {
      dispatch({
        type: "SETTLE_MESSAGE_TRACE",
        key,
        messageId: assistantMessageId,
        turnId: event.turn_id || null,
      });
    }
    return true;
  }, [dispatch, reader, stateRef]);

  const handleRunnerEvent = useCallback(
    (runnerKey: string, event: StreamEvent) => {
      const runner = runnersRef.current.get(runnerKey);
      const effectiveKey = runner?.key || runnerKey;
      if (event.type === "session") {
        const sessionId =
          (event.metadata as { session_id?: string } | undefined)?.session_id ||
          event.session_id ||
          "";
        const turnId =
          (event.metadata as { turn_id?: string } | undefined)?.turn_id ||
          event.turn_id ||
          null;
        if (sessionId) {
          if (turnId) {
            const sent = stateRef.current.sessions[effectiveKey]?.messages
              .findLast((message) => message.role === "user");
            releaseSentFiles(sessionId, sent?.attachments ?? []);
          }
          const pendingSubmission = pendingSubmissionIdsRef.current.get(effectiveKey);
          const draftSession = stateRef.current.sessions[effectiveKey];
          const movedIds = pendingSubmission && !draftSession?.sessionId
            ? moveFailedSubmissions(
                pendingSubmission.storageKey,
                sessionId,
                pendingSubmission.visibleSubmissionIds,
              )
            : [];
          if (pendingSubmission && !draftSession?.sessionId &&
              movedIds.length < new Set(pendingSubmission.visibleSubmissionIds).size) {
            notify(i18n.t(
              "Some unsent messages could not be moved into this conversation. Open a new chat to recover them.",
            ), { tone: "error", durationMs: 10_000 });
          }
          if (pendingSubmission) {
            pendingSubmissionIdsRef.current.delete(effectiveKey);
            pendingSubmissionIdsRef.current.set(sessionId, movedIds.includes(pendingSubmission.submissionId)
              ? {
                  ...pendingSubmission,
                  sourceStorageKey: pendingSubmission.storageKey,
                  storageKey: sessionId,
                }
              : pendingSubmission);
          }
          dispatch({
            type: "BIND_SERVER_SESSION",
            key: effectiveKey,
            sessionId,
            turnId,
          });
          moveRunner(effectiveKey, sessionId);
        }
        return;
      }
      if (event.type === "session_meta") {
        // Post-turn metadata push: session state the backend settled during
        // the turn. It writes each value to its store *before* sending this,
        // so applying it here only catches the open client up to what a
        // reload would already show.
        const meta = event.metadata as
          | {
              title?: string;
              mastery_path_id?: string;
              mastery_session_mode?: string;
              tm_course?: unknown;
              tm_course_proposal_update?: unknown;
            }
          | undefined;
        // Course frames: the conversation's course and a
        // late name suggestion. They change no sidebar row, so they must not
        // refresh the sidebar.
        const courseFrame = Boolean(
          meta && ("tm_course" in meta || "tm_course_proposal_update" in meta),
        );
        const tmCourse = sessionCourseMetaOf(meta?.tm_course);
        if (meta && "tm_course" in meta) {
          dispatch({ type: "SET_TM_COURSE", key: effectiveKey, course: tmCourse });
        }
        const proposalUpdate = courseProposalUpdateOf(meta?.tm_course_proposal_update);
        if (proposalUpdate) {
          dispatch({
            type: "MERGE_COURSE_PROPOSAL_UPDATE",
            key: effectiveKey,
            update: proposalUpdate,
          });
        }
        // The tutor can move a conversation between mastery paths mid-turn;
        // without this the composer would keep naming the path it started on.
        if (typeof meta?.mastery_path_id === "string") {
          dispatch({
            type: "SET_MASTERY_PATH_ID",
            key: effectiveKey,
            masteryPathId: meta.mastery_path_id.trim() || null,
          });
        }
        // …and it can change what the conversation is doing. The three mode
        // buttons above the transcript are the learner's only sign of which
        // tools the tutor may reach for, so a switch the tutor made itself has
        // to move them: "I've switched to outline mode" over a header still
        // showing "Study" is the product contradicting itself out loud.
        if (typeof meta?.mastery_session_mode === "string") {
          dispatch({
            type: "SET_MASTERY_SESSION_MODE",
            key: effectiveKey,
            mode: meta.mastery_session_mode.trim() || null,
          });
        }
        const title = String(meta?.title || "").trim();
        if (title) {
          dispatch({
            type: "SET_SESSION_TITLE",
            key: effectiveKey,
            title,
          });
        } else if (!meta?.mastery_path_id && !courseFrame) {
          dispatch({ type: "BUMP_SIDEBAR_REFRESH" });
        }
        return;
      }
      if (event.type === "done") {
        endingRef.current.delete(effectiveKey);
        const status = String(
          (event.metadata as { status?: string } | undefined)?.status ||
            "completed",
        );
        // DONE identifies a persisted user row. Clear only this submission;
        // earlier failed sends in the same conversation remain recoverable.
        const pendingSubmission = pendingSubmissionIdsRef.current.get(effectiveKey);
        const doneUserMessageId = (event.metadata as {
          user_message_id?: number | string | null;
        } | undefined)?.user_message_id;
        if (pendingSubmission && doneUserMessageId != null) {
          clearFailedSubmission(pendingSubmission.storageKey, pendingSubmission.submissionId);
          if (pendingSubmission.sourceStorageKey) {
            clearFailedSubmission(pendingSubmission.sourceStorageKey, pendingSubmission.submissionId);
          }
        }
        pendingSubmissionIdsRef.current.delete(effectiveKey);
        dispatch({
          type: "STREAM_END",
          key: effectiveKey,
          status: (status as SessionRuntimeStatus) || "completed",
          turnId: event.turn_id || null,
        });
        pendingRegenerateRef.current.delete(effectiveKey);
        pendingResendRef.current.delete(effectiveKey);
        const runner = runnersRef.current.get(effectiveKey);
        // Hold the WS open briefly so post-turn ``session_meta`` events
        // (e.g. the LLM-generated title for the first user/assistant
        // pair) can still reach us. The backend generates the title
        // before its finally block sends the subscriber sentinel, but
        // the title model can take a couple of seconds — disconnecting
        // synchronously on ``done`` would race that publish.
        if (runner) {
          runnersRef.current.delete(effectiveKey);
          window.setTimeout(() => {
            runner.client.disconnect();
          }, POST_DONE_DISCONNECT_DELAY_MS);
        }
        // Pick up a title written after this point — see
        // POST_DONE_TITLE_REFRESH_MS.
        window.setTimeout(() => {
          dispatch({ type: "BUMP_SIDEBAR_REFRESH" });
        }, POST_DONE_TITLE_REFRESH_MS);
        // Reconcile optimistic client-side message ids with the
        // server's real ids after the turn finishes. Without this the
        // Edit button (which needs a real id to attach the new branch
        // under) and branch navigation (which keys off real ids) would
        // stay disabled until the user navigates away and back. The
        // backend attaches the persisted ids to the ``done`` event, so
        // this is an in-place swap — refetching the whole session here
        // (the previous approach) re-downloaded, re-normalized, and
        // re-rendered the entire transcript after every turn, freezing
        // the tab for seconds on long conversations.
        if (settleSavedRows(effectiveKey, event)) {
          return;
        }
        if (status === "completed") {
          // Older backend without ids on ``done`` — fall back to a refetch.
          const finishedSession = stateRef.current.sessions[effectiveKey];
          const sessionId = finishedSession?.sessionId;
          if (sessionId) {
            loadSession(sessionId).catch(() => {
              /* non-fatal — local state remains usable */
            });
          }
        }
        return;
      }
      const terminalError = event.type === "error" &&
        Boolean((event.metadata as { turn_terminal?: boolean } | undefined)?.turn_terminal);
      const reason = terminalError
        ? String((event.metadata as { reason?: string } | undefined)?.reason || "")
        : "";
      // An edit can be refused for the same reason as a regenerate. Only the
      // edit has a text to keep, as an unsent message.
      const editRefused = reason === "conversation_changed" &&
        pendingSubmissionIdsRef.current.has(effectiveKey);
      const filesRefused = isAttachmentRefusal(reason);
      const refusedSubmission = filesRefused
        ? pendingSubmissionIdsRef.current.get(effectiveKey) : undefined;
      const submissionRejected = editRefused || filesRefused || new Set([
        "start_turn_rejected", "invalid_command", "invalid_json",
        "unsupported_protocol_version", "unknown_message_type",
      ]).has(reason);
      // An admission rejection is not an assistant reply. Keep the
      // placeholder empty so STREAM_END can flag the optimistic user row.
      if (!submissionRejected) {
        dispatch({ type: "STREAM_EVENT", key: effectiveKey, event });
      } else if (refusedSubmission && effectiveKey === stateRef.current.selectedKey) {
        // The composer takes the message back and says what is missing.
      } else if (reason !== "unsupported_protocol_version") {
        notify(event.content, { tone: "error", durationMs: 10_000 });
      } else if (!reportPageRefused() && !outdatedNoticeShownRef.current) {
        // Only a refresh helps, so once is enough for the life of the page.
        outdatedNoticeShownRef.current = true;
        notify(i18n.t("This page has been updated. Please refresh."), {
          tone: "error",
          durationMs: 10_000,
        });
      }
      if (!editRefused && (reason === "regenerate_busy" || reason === "conversation_changed")) {
        notify(event.content, { tone: "error", durationMs: 10_000 });
      }
      if (reason === "conversation_changed") {
        reader.noteMissedTurns(effectiveKey);
      }
      if (terminalError) {
        let restored = false;
        // Pre-flight regenerate rejections never mutate server state, so we
        // roll back the optimistic POP_LAST_ASSISTANT/STREAM_START placeholder
        // to keep the transcript in sync with the server.
        if (
          reason === "regenerate_busy" ||
          reason === "conversation_changed" ||
          reason === "regenerate_rejected" ||
          reason === "nothing_to_regenerate" ||
          filesRefused ||
          reason === "start_turn_rejected"
        ) {
          const stash =
            pendingRegenerateRef.current.get(effectiveKey) ??
            pendingResendRef.current.get(effectiveKey);
          if (stash) {
            dispatch({
              type: "RESTORE_ASSISTANT",
              key: effectiveKey,
              message: stash,
            });
            restored = true;
          }
        }
        pendingRegenerateRef.current.delete(effectiveKey);
        pendingResendRef.current.delete(effectiveKey);
        // start_turn_rejected happens before the server creates a turn or
        // user row. Other terminal errors are not causal proof that the user
        // row was persisted either; transcript reconciliation uses the
        // client_submission_id stored on that row.
        pendingSubmissionIdsRef.current.delete(effectiveKey);
        // The answer a refused regenerate gave back is as it was before.
        const status = restored && !submissionRejected
          ? stateRef.current.sessions[effectiveKey]?.submissionBaseStatus ?? "completed"
          : String(
              (event.metadata as { status?: string } | undefined)?.status ||
                "failed",
            );
        dispatch({
          type: "STREAM_END",
          key: effectiveKey,
          status: status as SessionRuntimeStatus,
          turnId: event.turn_id || null,
          submissionFailed: submissionRejected,
        });
        // The server reports the end of every turn that ran, but has nothing to end for a request
        // it refused; the connection itself reports those.
        if (runner && event.turn_id && event.source !== "transport") {
          endingRef.current.set(effectiveKey, runner.client);
        }
        // In a conversation that is not open it stays an unsent message there.
        const row = refusedSubmission && effectiveKey === stateRef.current.selectedKey
          ? stateRef.current.sessions[effectiveKey]?.messages.find(
              (message) => message.failedSubmissionId === refusedSubmission.submissionId)
          : undefined;
        if (refusedSubmission && row?.id !== undefined) {
          clearFailedSubmission(refusedSubmission.storageKey, refusedSubmission.submissionId);
          if (refusedSubmission.sourceStorageKey) {
            clearFailedSubmission(refusedSubmission.sourceStorageKey, refusedSubmission.submissionId);
          }
          dispatch({ type: "DISCARD_FAILED_SUBMISSION", key: effectiveKey,
            messageId: row.id, submissionId: refusedSubmission.submissionId });
          setReturned(returnedMessage(
            effectiveKey, row.content, row.requestSnapshot?.submissionRequest,
            row.attachments ?? [],
            (event.metadata as { attachments?: unknown } | undefined)?.attachments,
          ));
        }
      }
    },
    [dispatch, loadSession, moveRunner, reader, setReturned, settleSavedRows, stateRef],
  );

  const ensureRunner = useCallback(
    (key: string, { resume = true }: { resume?: boolean } = {}) => {
      const existing = runnersRef.current.get(key);
      if (existing) {
        const session = stateRef.current.sessions[key];
        if (session) {
          existing.client.setResumeState(session.activeTurnId, session.lastSeq);
        }
        if (!existing.client.connected) existing.client.connect();
        return existing;
      }
      const generation = runtimeGeneration.current;
      const record: {
        key: string;
        client: UnifiedTurnClient;
        replyCommand?: { fingerprint: string; commandId: string };
      } = {
        key,
        client: new UnifiedTurnClient(
          (event) => {
            if (generation !== runtimeGeneration.current) return;
            if (!stoppedClientsRef.current.has(record.client)) {
              step(() => handleRunnerEvent(record.key, event));
            } else if (event.type === "done") {
              // The page already shows the turn as stopped.
              step(() => {
                settleSavedRows(record.key, event);
                if (endingRef.current.get(record.key) === record.client) {
                  endingRef.current.delete(record.key);
                }
              });
              stoppedClientsRef.current.delete(record.client);
              record.client.disconnect();
            }
          },
          () => {
            if (generation !== runtimeGeneration.current) return;
            if (stoppedClientsRef.current.has(record.client)) return;
            const session = stateRef.current.sessions[record.key];
            if (session?.isStreaming) {
              if (
                hasPendingAskUserInMessages(
                  session.messages,
                  session.activeTurnId,
                )
              ) {
                return;
              }
              dispatch({
                type: "STREAM_END",
                key: record.key,
                status: "failed",
                errorMessage: i18n.t("Connection lost while generating. Please retry your message."),
              });
              // Surface the disconnect to the user. The WS client already
              // logs to console — we add a toast so non-debugging users
              // don't see streaming silently flatline.
              notify(
                i18n.t(
                  "Connection lost while generating. Please retry your message.",
                ),
                {
                  tone: "error",
                  durationMs: 6000,
                },
              );
            }
          },
          () => {
            if (generation !== runtimeGeneration.current) return;
            // Nobody knows when its end will be reported now, so a waiting message goes.
            if (endingRef.current.get(record.key) !== record.client) return;
            step(() => {
              endingRef.current.delete(record.key);
              if (!stoppedClientsRef.current.has(record.client)) {
                retireRunner(record.key, record.client);
              }
            });
          },
        ),
      };
      runnersRef.current.set(key, record);
      const session = stateRef.current.sessions[key];
      if (resume && session?.activeTurnId) {
        record.client.setResumeState(session.activeTurnId, session.lastSeq);
      }
      record.client.connect();
      return record;
    },
    [dispatch, handleRunnerEvent, retireRunner, settleSavedRows, stateRef, step],
  );

  const sendThroughRunner = useCallback(
    function dispatchToRunner(
      key: string,
      msg: ChatMessage | ClientCommand,
      options: {
        awaitAck?: boolean;
        attempt?: number;
        /** False when `msg` itself asks for the turn's events: a new connection must not ask too. */
        resume?: boolean;
      } = {},
    ): Promise<boolean> {
      const attempt = options.attempt ?? 0;
      if (attempt > 0 && !stateRef.current.sessions[key]?.isStreaming) {
        return Promise.resolve(false);
      }
      const runner = ensureRunner(key, options);
      // The transport owns reconnection and queues durable replies. Local
      // connection retries must not end this already-running turn (#1648).
      if (options.awaitAck) {
        return runner.client.sendAwaitingAck(msg as ClientCommand);
      }
      if (!runner.client.connected) {
        if (attempt >= SUBMIT_CONNECT_RETRY_LIMIT) {
          console.error("WebSocket failed to connect after retries");
          dispatch({
            type: "STREAM_END",
            key,
            status: "failed",
            errorMessage: i18n.t(
              "Couldn't reach the server. Please check your connection and retry.",
            ),
            // The start_turn command never left this tab — mark the turn
            // as an unsent submission rather than a failed assistant
            // reply (#1594).
            submissionFailed: true,
          });
          // Surfaces the dead-after-N-retries case (different code path
          // from the close-while-streaming handler above). Same user
          // mental model, so same toast copy.
          notify(
            i18n.t(
              "Couldn't reach the server. Please check your connection and retry.",
            ),
            {
              tone: "error",
              durationMs: 6000,
            },
          );
          return Promise.resolve(false);
        }
        return new Promise<boolean>((resolve) => {
          const timerId = setTimeout(() => {
            retryTimersRef.current.delete(timerId);
            resolve(
              dispatchToRunner(key, msg, { ...options, attempt: attempt + 1 }),
            );
          }, SUBMIT_CONNECT_RETRY_INTERVAL_MS);
          retryTimersRef.current.add(timerId);
        });
      }
      runner.client.send(msg);
      return Promise.resolve(true);
    },
    [dispatch, ensureRunner, stateRef],
  );

  useEffect(() => {
    if (typeof window === "undefined") return;
    const current = state.selectedKey
      ? state.sessions[state.selectedKey]
      : null;
    writeStoredActiveSessionId(current?.sessionId ?? null);
  }, [state.selectedKey, state.sessions]);

  useEffect(() => {
    if (typeof window === "undefined") return;

    const syncLanguage = (language: string | null | undefined) => {
      dispatch({
        type: "SET_LANGUAGE",
        lang: resolveResponseLanguage(language, readStoredResponseLanguage()),
      });
    };
    const onResponseLanguage = (event: Event) => {
      const detail = (event as CustomEvent<{ language?: string }>).detail;
      syncLanguage(detail?.language);
    };
    const onStorage = (event: StorageEvent) => {
      if (event.key === RESPONSE_LANGUAGE_STORAGE_KEY)
        syncLanguage(event.newValue);
    };

    window.addEventListener(RESPONSE_LANGUAGE_EVENT, onResponseLanguage);
    window.addEventListener("storage", onStorage);
    return () => {
      window.removeEventListener(RESPONSE_LANGUAGE_EVENT, onResponseLanguage);
      window.removeEventListener("storage", onStorage);
    };
  }, [dispatch]);

  // URL is now the source of truth for session loading.
  // Initialize a draft session, restoring first-message failures before a
  // server session ID exists. A page with a URL-selected session still wins.
  //
  // React flushes a child's effects before its parent's, so any page under
  // this provider has already picked and configured its session by the time
  // this runs — a plain NEW_SESSION here would throw that away (it is what
  // used to silently drop ``/chat?capability=…&mastery_path_id=…``). The
  // reducer decides on live state; this only supplies the key it may need.
  useEffect(() => {
    if (typeof window === "undefined") return;
    dispatch({
      type: "ENSURE_DRAFT_SESSION",
      key: makeDraftKey(),
      failedRecords: readFailedSubmissions(draftFailedSubmissionKey()),
    });
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  // Idle recovery: if a streaming session receives no events for the
  // configured window (default 180s, set in Settings > Network), re-subscribe
  // from the last sequence. A quiet stream is not terminal: long research
  // calls can emit nothing for minutes, while a dropped browser connection
  // leaves the backend turn alive with replayable events.
  useEffect(() => {
    const CHECK_INTERVAL_MS = 10_000;

    const timer = setInterval(() => {
      const timeoutSeconds = readStoredChatResponseTimeout();
      const idleTimeoutMs = timeoutSeconds * 1000;
      const current = stateRef.current;
      for (const [key, session] of Object.entries(current.sessions)) {
        const decision = decideIdleTurnRecovery({
          isStreaming: session.isStreaming,
          hasPendingUserInput: hasPendingAskUserInMessages(
            session.messages,
            session.activeTurnId,
          ),
          activeTurnId: session.activeTurnId,
          lastSeq: session.lastSeq,
          updatedAt: session.updatedAt,
          now: Date.now(),
          idleTimeoutMs,
        });
        if (decision.kind === "none") continue;

        if (decision.kind === "resubscribe") {
          // Avoid retrying on every watchdog tick while the re-subscription is
          // opening. The next event will replace this timestamp naturally.
          dispatch({ type: "STREAM_TOUCH", key });
          sendThroughRunner(key, decision.message);
          continue;
        }

        // A local timeout cannot invent a terminal state. Mark the session as
        // observed so the runtime/session reconciliation path can query the
        // authoritative turn once the server supplies its id.
        dispatch({ type: "STREAM_TOUCH", key });
      }
    }, CHECK_INTERVAL_MS);

    return () => clearInterval(timer);
  }, [dispatch, sendThroughRunner, stateRef]);

  const prepareAndSend = useCallback(
    async (
      content: string,
      attachments?: MessageAttachment[],
      config?: Record<string, unknown>,
      historyReferences?: HistoryReferencePayload,
      options?: SendMessageOptions,
      questionNotebookReferences?: QuestionNotebookReferencePayload,
      persona?: string,
    ) => {
      const generation = runtimeGeneration.current;
      const currentState = stateRef.current;
      let key = currentState.selectedKey;
      if (!key) {
        key = makeDraftKey();
        dispatch({ type: "NEW_SESSION", key });
      }
      const session = currentState.sessions[key] ?? createSessionEntry(key, readStoredResponseLanguage());
      const replaySnapshot = options?.requestSnapshotOverride;
      const exactReplay = Boolean(replaySnapshot);
      const effectiveCapability =
        exactReplay ? (replaySnapshot?.capability ?? null) :
        replaySnapshot?.capability ??
        options?.capability ??
        session.activeCapability;
      const capabilityOnce = replaySnapshot
        ? replaySnapshot.capabilityOnce === true
        : Boolean(options?.capability);
      const effectiveWorkspaceMode =
        exactReplay ? (replaySnapshot?.workspaceMode ?? null) :
        replaySnapshot?.workspaceMode ?? session.workspaceMode;
      const effectiveTools =
        replaySnapshot?.enabledTools ?? session.enabledTools;
      const effectiveKnowledgeBases =
        effectiveWorkspaceMode === MASTERY_WORKSPACE_MODE
          ? []
          : replaySnapshot?.knowledgeBases ?? session.knowledgeBases;
      const effectiveLLMSelection =
        exactReplay ? (replaySnapshot?.llmSelection ?? null) :
        replaySnapshot && "llmSelection" in replaySnapshot
          ? (replaySnapshot.llmSelection ?? null)
          : session.llmSelection;
      const effectiveMasteryPathId =
        exactReplay ? (replaySnapshot?.masteryPathId ?? null) :
        replaySnapshot?.masteryPathId ?? session.masteryPathId;
      const effectiveMasterySessionMode =
        exactReplay ? (replaySnapshot?.masterySessionMode ?? null) :
        replaySnapshot?.masterySessionMode ?? session.masterySessionMode;
      const effectiveLanguage = replaySnapshot?.language ?? readStoredResponseLanguage();
      // Persona resolution: replay snapshot wins; then an explicit per-call
      // persona (quiz follow-up surface); then the session-level preference.
      // Always a string — "" means Default / no persona.
      const effectivePersona =
        exactReplay ? (replaySnapshot?.persona ?? "") :
        replaySnapshot?.persona ?? persona ?? session.personaSelection ?? "";
      // Replays retain the original resource selection, including one-turn choices.
      const effectiveResources =
        exactReplay ? (replaySnapshot?.resourceSelection ?? emptyResourceSelection()) :
        replaySnapshot?.resourceSelection ?? session.resourceSelection ?? emptyResourceSelection();
      // Create mode: a replay restates the exact kind it ran with (the chip
      // may have been removed, or the session moved on, since); a live turn
      // sends the session's current choice.
      const effectiveCreateTarget =
        exactReplay ? (replaySnapshot?.createTarget ?? null) :
        replaySnapshot?.createTarget ?? session.createTarget ?? null;
      const effectiveBookReferences =
        exactReplay ? replaySnapshot?.bookReferences :
        replaySnapshot?.bookReferences ?? options?.bookReferences;
      const chosenAttachments = exactReplay ? replaySnapshot?.attachments : attachments;
      let effectiveAttachments = chosenAttachments && messageFiles(chosenAttachments);
      if (effectiveAttachments?.some((item) => item.base64)) {
        try {
          effectiveAttachments = await uploadInlineFiles(effectiveAttachments);
        } catch {
          notify(i18n.t("The files of this message could not be uploaded. Try again later."), {
            tone: "error", durationMs: 10_000,
          });
          return false;
        }
        if (generation !== runtimeGeneration.current) return false;
      }
      const effectiveConfig = exactReplay ? replaySnapshot?.config : config ?? replaySnapshot?.config;
      const effectiveHistoryReferences =
        exactReplay ? replaySnapshot?.historyReferences :
        replaySnapshot?.historyReferences ?? historyReferences;
      const effectiveQuestionNotebookReferences =
        exactReplay ? replaySnapshot?.questionNotebookReferences :
        replaySnapshot?.questionNotebookReferences ??
        questionNotebookReferences;
      // The bubble names who it was handed to, as the stored snapshot will.
      const snapshotConfig =
        session.answerBy && effectiveConfig?.answer_by === undefined
          ? { ...(effectiveConfig ?? {}), answer_by: session.answerBy }
          : effectiveConfig;
      const requestSnapshot: MessageRequestSnapshot = replaySnapshot ? {
        ...replaySnapshot,
        ...(effectiveAttachments ? { attachments: effectiveAttachments } : {}),
      } : {
        resourceSelection: {skills:[...effectiveResources.skills],mcp:[...effectiveResources.mcp]},
        content,
        capability: effectiveCapability,
        workspaceMode: effectiveWorkspaceMode,
        workspaceId: session.workspaceId ?? null,
        enabledTools: [...effectiveTools],
        knowledgeBases: [...effectiveKnowledgeBases],
        language: effectiveLanguage,
        ...(effectiveAttachments?.length
          ? { attachments: effectiveAttachments }
          : {}),
        ...(snapshotConfig && Object.keys(snapshotConfig).length > 0
          ? { config: snapshotConfig }
          : {}),
        ...(effectiveHistoryReferences?.length
          ? { historyReferences: [...effectiveHistoryReferences] }
          : {}),
        ...(effectiveQuestionNotebookReferences?.length
          ? {
              questionNotebookReferences: [
                ...effectiveQuestionNotebookReferences,
              ],
            }
          : {}),
        ...(effectiveBookReferences?.length
          ? { bookReferences: effectiveBookReferences }
          : {}),
        ...(effectiveMasteryPathId
          ? { masteryPathId: effectiveMasteryPathId }
          : {}),
        ...(effectiveMasterySessionMode
          ? { masterySessionMode: effectiveMasterySessionMode }
          : {}),
        ...(options?.masteryAnswer ? { masteryAnswer: options.masteryAnswer } : {}),
        ...(options?.masterySkip ? { masterySkip: options.masterySkip } : {}),
        ...(effectivePersona ? { persona: effectivePersona } : {}),
        ...(effectiveCreateTarget ? { createTarget: effectiveCreateTarget } : {}),
        ...(effectiveLLMSelection
          ? { llmSelection: effectiveLLMSelection }
          : {}),
        ...(capabilityOnce ? { capabilityOnce: true } : {}),
      };
      // Default the new message's parent to the tip of the currently-
      // visible path so the local chat tree stays connected during
      // streaming. The wire-level ``parent_message_id`` is computed
      // separately further down: only persisted (positive) ids or an
      // explicit ``null`` (root edit) are sent — optimistic negative ids
      // would be meaningless to the server.
      const visible = buildVisiblePath(
        session.messages,
        session.selectedBranches,
      ).messages;
      const tipId = tipMessageId(visible);
      const localParentId =
        options?.parentMessageId !== undefined
          ? options.parentMessageId
          : tipId;
      const wireParentId: number | null | undefined =
        options?.parentMessageId !== undefined
          ? options.parentMessageId
          : // An unsent tip has no id the server knows. Name the last saved
            // message above it, so the server can place the send after it.
            nearestSavedId(session.messages, tipId) ?? undefined;
      const trackNewSubmission =
        options?.displayUserMessage !== false &&
        !options?.masteryAnswer &&
        !options?.masterySkip &&
        (content.trim() !== "" || Boolean(effectiveAttachments?.length));
      const submissionId = options?.retrySubmissionId ??
        (trackNewSubmission ? randomUuid() : undefined);
      const persistSubmission = Boolean(submissionId) &&
        (trackNewSubmission || Boolean(options?.retrySubmissionId));
      const replacesSubmissionId = options?.replacesSubmissionId ?? replaySnapshot?.replacesSubmissionId;
      if (replacesSubmissionId && !(await supportsSubmissionReplacement())) return false;
      if (generation !== runtimeGeneration.current) return false;
      const originalRequest = replaySnapshot?.submissionRequest;
      const resending = !replacesSubmissionId && submissionId !== undefined &&
        originalRequest?.client_submission_id === submissionId && isRepeatable(originalRequest);
      // Rewording an edit that never arrived still replaces the same message,
      // unless that message has been deleted since.
      const unsentEditTarget = replacesSubmissionId
        ? originalRequest?.edited_message_id : undefined;
      const resentEditTarget = typeof unsentEditTarget === "number" &&
        session.messages.some((message) => message.id === unsentEditTarget)
        ? unsentEditTarget : undefined;
      const editTarget = options?.editedMessageId ??
        (resending ? originalRequest?.edited_message_id : resentEditTarget);
      let newestSeenMessageId = options?.newestSeenMessageId;
      if (newestSeenMessageId === undefined &&
          (typeof editTarget === "number" || replacesSubmissionId)) {
        const { messages, seen } = await reader.readSeen(session);
        if (generation !== runtimeGeneration.current) return false;
        const edited = messages.find((message) => message.id === editTarget);
        newestSeenMessageId = typeof editTarget !== "number"
          ? Math.max(0, ...seen)
          : edited ? newestSeenBelow(messages, seen, edited.parentMessageId) : editTarget;
      }
      const showSubmission = (snapshot = requestSnapshot) => step(() => {
        if (options?.displayUserMessage !== false) {
        dispatch({
          type: "ADD_USER_MSG",
          key,
          content,
          capability: effectiveCapability,
          attachments: effectiveAttachments,
          requestSnapshot: snapshot,
          parentMessageId: localParentId,
          failedSubmissionId: submissionId,
        });
        }
        noteTurnStart(key);
        dispatch({
          type: "STREAM_START", key, startedAt: Date.now() / 1000,
          capability: effectiveCapability,
        });
      });
      const {
        _persist_user_message: legacyPersistUserMessage,
        followup_question_context: followupQuestionContext,
        selection_tutor_context: selectionTutorContext,
        subagent_consult_budget: subagentConsultBudget,
        answer_by: answerBy,
        auto_route: autoRoute,
        ...finalTurnConfig
      } = effectiveConfig ?? {};
      const persistUserMessage =
        options?.persistUserMessage === false ||
        legacyPersistUserMessage === false
          ? false
          : undefined;
      // Capture the complete command before persisting or displaying its snapshot.
      const submissionStorageKey = session.sessionId ?? draftFailedSubmissionKey();
      if (submissionId) {
        pendingSubmissionIdsRef.current.set(key, {
          storageKey: submissionStorageKey,
          submissionId,
          visibleSubmissionIds: [
            ...session.messages
              .map((message) => message.failedSubmissionId)
              .filter((id): id is string => Boolean(id)),
            submissionId,
          ],
        });
      }
      let command = buildStartTurnInput({
        content,
        clientSubmissionId: submissionId,
        tools: effectiveTools,
        capability: effectiveCapability,
        workspaceMode: effectiveWorkspaceMode ?? "",
        knowledgeBases: effectiveKnowledgeBases,
        skills: effectiveResources.skills,
        mcp: effectiveResources.mcp,
        sessionId: session.sessionId,
        // Existing sessions inherit server ownership; new drafts declare it once.
        ...(!session.sessionId ? {
          workspaceId: exactReplay
            ? (replaySnapshot?.workspaceId ?? null)
            : (session.workspaceId ?? null),
        } : {}),
        persistUserMessage,
        followupQuestionContext:
          followupQuestionContext && typeof followupQuestionContext === "object"
            ? (followupQuestionContext as Record<string, unknown>)
            : null,
        selectionTutorContext:
          selectionTutorContext && typeof selectionTutorContext === "object"
            ? (selectionTutorContext as Record<string, unknown>)
            : null,
        // A replay restates the answerer it ran with; a new turn goes to
        // whoever this conversation is handed to now.
        answerBy: typeof answerBy === "string"
          ? answerBy
          : exactReplay ? null : session.answerBy,
        subagentConsultBudget:
          typeof subagentConsultBudget === "number"
            ? subagentConsultBudget
            : null,
        autoRoute: typeof autoRoute === "boolean" ? autoRoute : null,
        capabilityOnce,
        attachments: wireAttachments(
          effectiveAttachments ?? [],
          filesOfOtherMessages(session.messages, [
            options?.editedMessageId ?? resentEditTarget,
            options?.replacedMessageId,
          ]),
        ),
        language: effectiveLanguage,
        historyReferences: effectiveHistoryReferences,
        questionNotebookReferences: effectiveQuestionNotebookReferences,
        bookReferences: effectiveBookReferences,
        masteryPathId: effectiveMasteryPathId || null,
        masterySessionMode: effectiveMasterySessionMode || null,
        // Always sent, string or null — the wire contract for create mode.
        createTarget: effectiveCreateTarget,
        masteryAnswer: options?.masteryAnswer ?? replaySnapshot?.masteryAnswer ?? null,
        masterySkip: options?.masterySkip ?? replaySnapshot?.masterySkip ?? null,
        // Always sent (possibly ""): an explicit key is the backend's signal
        // to persist the value into session.preferences — "" clears back to
        // Default. Omitting the key would make the backend fall back to the
        // stored preference, so a clear could never propagate.
        persona: effectivePersona,
        llmSelection: effectiveLLMSelection,
        capabilityConfig: finalTurnConfig,
        // Send ``parent_message_id`` only when the visible path holds a
        // saved message to chain under, or when the caller explicitly pinned
        // a parent (incl. ``null`` for editing the session's first
        // message). Otherwise omit the key and let the backend auto-append
        // to the latest persisted row.
        parentMessageId: wireParentId,
        editedMessageId: options?.editedMessageId ?? resentEditTarget,
        newestSeenMessageId,
        });
      if (resending && originalRequest) {
        // Only the assigned session can change; it is excluded from the
        // server's submission digest. Preserve even omitted/null fields.
        // Older drafts may still carry the removed
        // reply_language_override field, which the server now rejects.
        const { reply_language_override: _removed, ...currentFields } =
          originalRequest as typeof originalRequest & { reply_language_override?: unknown };
        command = { ...currentFields,
          session_id: session.sessionId ?? originalRequest.session_id,
          // A refused edit is sent again once this page has seen more.
          ...(newestSeenMessageId !== undefined
            ? { newest_seen_message_id: newestSeenMessageId } : {}),
        } as typeof command;
      }
      requestSnapshot.submissionRequest = { ...command };
      if (!replacesSubmissionId) showSubmission();
      // Persist before attempting the socket, including a first turn that
      // has no server session yet. Replays reuse their original identity.
      if (persistSubmission && submissionId && !replacesSubmissionId) {
        const saved = storeFailedSubmission(submissionStorageKey, {
          content, capability: effectiveCapability, requestSnapshot, submissionId,
        });
        dispatch({ type: "SET_SUBMISSION_PERSISTENCE", key, submissionId, saved: saved !== null });
        if (!saved) {
          notify(i18n.t(
            "This unsent message could not be saved in your browser. Copy it before leaving this page.",
          ), { tone: "error", durationMs: 10_000 });
        }
      }
      if (replacesSubmissionId && submissionId) {
        // Resending a reworded message repeats that request, apart from how far
        // this page has seen, which is not part of the message.
        if (replaySnapshot?.replacementRequest && isRepeatable(replaySnapshot.replacementRequest)) {
          command = { ...replaySnapshot.replacementRequest,
            newest_seen_message_id: newestSeenMessageId } as typeof command;
        }
        requestSnapshot.replacesSubmissionId = replacesSubmissionId;
        requestSnapshot.replacementRootSubmissionId = options?.replacementRootSubmissionId ??
          replaySnapshot?.replacementRootSubmissionId ?? replacesSubmissionId;
        requestSnapshot.replacementRequest = { ...command };
        // Save the edit and its identity before fencing the original. A lost
        // HTTP receipt then retries the same native reservation after reload.
        if (!storeFailedSubmission(submissionStorageKey, {
          content, capability: effectiveCapability, requestSnapshot, submissionId,
        })) return false;
        const durable = readFailedSubmissions(submissionStorageKey).find((record) => record.submissionId === submissionId);
        if (!durable || durable.retryRequiresReview || JSON.stringify(durable.requestSnapshot) !== JSON.stringify(requestSnapshot)) {
          notify(i18n.t("This unsent message could not be saved in your browser. Copy it before leaving this page."), { tone: "error" });
          return false;
        }
        try {
          const receipt = await replaceSubmission(replacesSubmissionId, { ...command });
          if (generation !== runtimeGeneration.current) return true;
          command.session_id = receipt.session_id;
          // The server receipt, not transcript absence, authorizes retirement
          // of the superseded local copy. The new durable record already exists.
          clearFailedSubmission(submissionStorageKey, replacesSubmissionId);
          step(() => {
            if (options?.replacedMessageId != null) {
              const replaced = session.messages.find((message) => message.id === options.replacedMessageId);
              if (replaced?.failedSubmissionId) dispatch({ type: "DISCARD_FAILED_SUBMISSION", key,
                messageId: options.replacedMessageId, submissionId: replaced.failedSubmissionId });
            }
            showSubmission();
          });
          // HTTP acknowledged native admission. Subscribe/replay the same
          // turn; never send another start command for this edit.
          ensureRunner(key).client.send({ type: "subscribe_turn", turn_id: receipt.turn.id, after_seq: 0 });
          return true;
        } catch (error) {
          if (generation !== runtimeGeneration.current) return true;
          pendingSubmissionIdsRef.current.delete(key);
          // The server has retired the original and holds the new wording back.
          // From here on that is an ordinary unsent message with its own id.
          const {
            replacesSubmissionId: _replaced, replacementRootSubmissionId: _root,
            replacementRequest: _request, ...unsent
          } = requestSnapshot;
          const unsentSnapshot = { ...unsent, submissionRequest: { ...command } };
          const keepUnsent = () => {
            if (!storeFailedSubmission(submissionStorageKey, {
              content, capability: effectiveCapability, submissionId, requestSnapshot: unsentSnapshot,
            })) return false;
            clearFailedSubmission(submissionStorageKey, replacesSubmissionId);
            const replaced = session.messages.find((message) => message.id === options?.replacedMessageId);
            if (replaced?.id !== undefined && replaced.failedSubmissionId) {
              dispatch({ type: "DISCARD_FAILED_SUBMISSION", key,
                messageId: replaced.id, submissionId: replaced.failedSubmissionId });
            }
            return true;
          };
          if (error instanceof AttachmentsRefusedError && key !== stateRef.current.selectedKey) {
            // The conversation is not open: it stays an unsent message there.
            if (!keepUnsent()) return false;
            step(() => {
              showSubmission(unsentSnapshot);
              dispatch({ type: "STREAM_END", key, status: "failed", submissionFailed: true });
            });
            notify(refusedFilesMessage(
              returnedMessage(key, content, { ...command }, effectiveAttachments ?? [], error.refused).missing,
              i18n.t,
            ), { tone: "error", durationMs: 10_000 });
            return true;
          }
          if (error instanceof AttachmentsRefusedError) {
            // The server has retired the original here as well.
            clearFailedSubmission(submissionStorageKey, submissionId);
            clearFailedSubmission(submissionStorageKey, replacesSubmissionId);
            step(() => {
              const row = session.messages.find((message) => message.id === options?.replacedMessageId);
              if (row?.id !== undefined && row.failedSubmissionId) {
                dispatch({ type: "DISCARD_FAILED_SUBMISSION", key,
                  messageId: row.id, submissionId: row.failedSubmissionId });
              }
              setReturned(returnedMessage(
                key, content, { ...command }, effectiveAttachments ?? [], error.refused,
              ));
            });
            return true;
          }
          if (!(error instanceof ConversationChangedError) || !session.sessionId) return false;
          if (!keepUnsent()) return false;
          notify(error.message, { tone: "error", durationMs: 10_000 });
          await loadSession(session.sessionId, { revalidate: true, transcriptOnly: true })
            .catch(() => undefined);
          return true;
        }
      }
      return sendThroughRunner(key, command);
    },
    [stateRef, sendThroughRunner, makeDraftKey, dispatch, reader, step, noteTurnStart, ensureRunner, loadSession, setReturned],
  );

  const sendMessage = useCallback(
    (...message: Parameters<SendMessage>) => holdQueueDuring(() => prepareAndSend(...message)),
    [holdQueueDuring, prepareAndSend],
  );

  const cancelStreamingTurn = useCallback(async () => {
    const generation = runtimeGeneration.current;
    const currentState = stateRef.current;
    const key = currentState.selectedKey;
    if (!key) return;
    const session = currentState.sessions[key];
    if (!session) return;
    const turnId = session.activeTurnId;
    const startedTurns = startedTurnsRef.current.get(key);
    const runner = runnersRef.current.get(key);
    if (runner) {
      if (turnId) {
        try {
          if (!await runner.client.sendAwaitingAck({ type: "cancel_turn", turn_id: turnId })) {
            notify(i18n.t("Couldn't reach the server. Please check your connection and retry."), { tone: "error" });
            return;
          }
          if (generation !== runtimeGeneration.current) return;
          // The turn was over before the stop was confirmed, and the next one may have begun.
          const live = stateRef.current.sessions[key];
          if (startedTurnsRef.current.get(key) !== startedTurns ||
              (live?.isStreaming && live.activeTurnId !== turnId)) return;
        } catch {
          notify(i18n.t("Couldn't reach the server. Please check your connection and retry."), { tone: "error" });
          return;
        }
      }
      if (turnId) {
        if (stateRef.current.sessions[key]?.isStreaming) endingRef.current.set(key, runner.client);
        retireRunner(key, runner.client);
      } else {
        runnersRef.current.delete(key);
        runner.client.disconnect();
      }
    }
    if (session.isStreaming) {
      // Stop is not proof that the server accepted the user row. In
      // particular, before a turn ID exists another tab may have stored a
      // newer attempt with this same logical submission ID. Keep the record
      // until a server transcript or DONE proves acceptance.
      const pendingSubmission = pendingSubmissionIdsRef.current.get(key);
      if (pendingSubmission) pendingSubmissionIdsRef.current.delete(key);
      dispatch({
        type: "STREAM_END", key,
        turnId,
        status: pendingSubmission && !turnId ? "failed" : "cancelled",
        submissionFailed: Boolean(pendingSubmission && !turnId),
      });
    }
  }, [dispatch, retireRunner, stateRef]);

  const submitUserReply = useCallback(
    async (
      reply:
        | string
        | {
            text?: string;
            answers?: Array<{ questionId: string; text: string }>;
          },
    ): Promise<boolean> => {
      const currentState = stateRef.current;
      const key = currentState.selectedKey;
      if (!key) return false;
      const session = currentState.sessions[key];
      const turnId = session?.activeTurnId;
      const pendingAskUser = session
        ? hasPendingAskUserInMessages(session.messages, turnId)
        : false;
      // Only meaningful while a turn is live. A paused ask_user turn can be
      // silent long enough for the socket to reconnect, so allow submission
      // whenever the unresolved card and active turn id are still present.
      if (!session || !turnId || (!session.isStreaming && !pendingAskUser)) {
        return false;
      }
      const message: import("@/features/chat/model/protocol").SubmitUserReplyMessage =
        {
          type: "submit_user_reply",
          turn_id: turnId,
        };
      if (typeof reply === "string") {
        message.text = reply;
      } else {
        if (typeof reply.text === "string") message.text = reply.text;
        if (Array.isArray(reply.answers)) message.answers = reply.answers;
      }
      const runner = ensureRunner(key);
      const fingerprint = JSON.stringify([
        message, pendingAskUserKeyInMessages(session.messages, turnId),
      ]);
      // Retrying an unconfirmed answer reuses its idempotency key. The server
      // may already have accepted it even if its ACK was lost (#1648).
      const commandId = runner.replyCommand?.fingerprint === fingerprint
        ? runner.replyCommand.commandId
        : newCommandId();
      runner.replyCommand = { fingerprint, commandId };
      message.command_id = commandId;
      return sendThroughRunner(key, message, { awaitAck: true });
    },
    [ensureRunner, sendThroughRunner, stateRef],
  );

  const regenerateLastMessage = useCallback((replaySnapshot = false) => holdQueueDuring(async () => {
    const currentState = stateRef.current;
    const key = currentState.selectedKey;
    if (!key) return;
    const session = currentState.sessions[key];
    if (!session || !session.sessionId) return;
    if (session.isStreaming) return;
    const lastTurn = ({ messages, selectedBranches }: SessionEntry) => {
      const visible = buildVisiblePath(messages, selectedBranches).messages;
      const tip = visible.at(-1);
      return {
        lastUser: visible.findLast((message) => message.role === "user"),
        answer: tip?.role === "assistant" ? tip : undefined,
      };
    };
    const asked = lastTurn(session).lastUser;
    if (asked?.id === undefined) return;
    // Only wait when there is something to look up, so that the answer is
    // cleared at the click.
    const view = reader.readSeen(session);
    const { messages, seen, savedIds } = view instanceof Promise ? await view : view;
    const live = stateRef.current;
    const liveSession = live.sessions[key];
    if (live.selectedKey !== key || !liveSession || liveSession.isStreaming) return;
    // The end of a stopped turn may have given its rows their saved ids meanwhile.
    const { lastUser, answer } = lastTurn(liveSession);
    if (lastUser?.id === undefined) return;
    // An id taken over from the server can be a string.
    const ownId = Number(lastUser.id);
    const askedId = Number(asked.id);
    // A turn of another page may have come instead, and that one was not asked for.
    if (ownId !== askedId && ownId !== savedIds.get(askedId) &&
        (!asked.failedSubmissionId || lastUser.failedSubmissionId !== asked.failedSubmissionId)) return;
    const questionId = ownId > 0 ? ownId : savedIds.get(ownId);
    if (questionId === undefined) {
      // The server never saved the question, so there is nothing to run again.
      await loadSession(session.sessionId, { revalidate: true, transcriptOnly: true })
        .catch(() => undefined);
      return;
    }
    const newestSeen = Math.max(
      questionId, Number(answer?.id ?? 0), newestSeenBelow(messages, seen, questionId),
    );
    // Keep the answer so we can put it back when the server rejects the
    // request, with its events and attachments so the bubble round-trips.
    step(() => {
      if (answer) {
        pendingRegenerateRef.current.set(key, { ...answer });
        dispatch({ type: "POP_LAST_ASSISTANT", key, messageId: answer.id });
      } else {
        pendingRegenerateRef.current.delete(key);
      }
      noteTurnStart(key);
      dispatch({
        type: "STREAM_START", key, startedAt: Date.now() / 1000,
        capability: lastUser.requestSnapshot?.capability ?? lastUser.capability ?? null,
        questionId: ownId,
      });
    });
    void sendThroughRunner(key, {
      type: "regenerate",
      session_id: session.sessionId,
      message_id: answer?.id !== undefined && answer.id > 0 ? answer.id : questionId,
      newest_seen_message_id: newestSeen,
      overrides: replaySnapshot
        ? {
            replay_snapshot: true,
            // The failed turn's context is replayed, but the model and the
            // reply language are the ones selected right now (#2105).
            llm_selection: session.llmSelection ?? null,
            language: readStoredResponseLanguage(),
          }
        : { language: readStoredResponseLanguage() },
    });
  }), [dispatch, holdQueueDuring, loadSession, noteTurnStart, reader, sendThroughRunner, stateRef, step]);

  const resendLastMessage = useCallback(() => holdQueueDuring(async () => {
    const currentState = stateRef.current;
    const key = currentState.selectedKey;
    if (!key) return;
    const session = currentState.sessions[key];
    if (!session) return;
    if (!isFailedTurnVisible(
      session.messages,
      session.selectedBranches,
      session.status,
      session.isStreaming,
    )) return;
    const lastUser = [...session.messages]
      .reverse()
      .find((m) => m.role === "user" && m.requestSnapshot);
    if (!lastUser?.requestSnapshot) return;
    // Retry the failed tail as a new turn, keeping the existing optimistic
    // user row visible. An unconfirmed submission is replayed with its own
    // parameters: the server may already hold that submission id, and a
    // changed request would no longer match it (#2105).
    const retryUnsavedTail = () => {
      const live = stateRef.current;
      const liveSession = live.sessions[key];
      if (
        live.selectedKey !== key ||
        !liveSession ||
        !isFailedTurnVisible(
          liveSession.messages,
          liveSession.selectedBranches,
          liveSession.status,
          liveSession.isStreaming,
        )
      ) return;
      const liveLastUser = [...liveSession.messages]
        .reverse()
        .find((message) => message.role === "user" && message.requestSnapshot);
      if (!liveLastUser?.requestSnapshot) return;
      const lastMessage =
        liveSession.messages[liveSession.messages.length - 1];
      if (lastMessage?.role === "assistant") {
        pendingResendRef.current.set(key, { ...lastMessage });
      }
      // Remove the trailing failed assistant bubble so the new turn's
      // STREAM_START placeholder replaces it rather than stacking below.
      const snapshot = liveLastUser.requestSnapshot;
      void step(() => {
        dispatch({ type: "POP_LAST_ASSISTANT", key });
        return sendMessage(
          snapshot.content,
          undefined,
          undefined,
          undefined,
          {
            displayUserMessage: false,
            requestSnapshotOverride: snapshot,
            retrySubmissionId: liveLastUser.failedSubmissionId,
            parentMessageId:
              typeof liveLastUser.parentMessageId === "number" &&
              liveLastUser.parentMessageId <= 0
                ? undefined
                : liveLastUser.parentMessageId,
          },
        );
      }).then((sent) => {
        if (sent) return;
        const stash = pendingResendRef.current.get(key);
        pendingResendRef.current.delete(key);
        // A submission failure settles the tail itself (pops the
        // placeholder, flags the user row) — restoring the stash then
        // would resurrect an empty assistant bubble (#1594).
        const tail = stateRef.current.sessions[key]?.messages.at(-1);
        if (!stash || tail?.role === "user") return;
        dispatch({ type: "RESTORE_ASSISTANT", key, message: stash });
      });
    };
    // A draft has no server session to reconcile against — nothing was
    // persisted, so retry directly (#1594).
    if (!session.sessionId) {
      retryUnsavedTail();
      return;
    }
    // A dropped socket can hide a successfully persisted user row before its
    // DONE ids reach this tab. Query the server before deciding whether this
    // is a regenerate or a genuinely unsaved first attempt.
    if (resolvingResendRef.current.has(key)) return;
    resolvingResendRef.current.add(key);
    let remote: Awaited<ReturnType<typeof getSession>>;
    try {
      remote = await getSession(session.sessionId);
    } catch {
      notify(i18n.t("Couldn't reach the server. Please check your connection and retry."), {
        tone: "error",
      });
      return;
    } finally {
      resolvingResendRef.current.delete(key);
    }
    const live = stateRef.current;
    const liveSession = live.sessions[key];
    if (
      live.selectedKey !== key ||
      !liveSession ||
      !isFailedTurnVisible(
        liveSession.messages,
        liveSession.selectedBranches,
        liveSession.status,
        liveSession.isStreaming,
      )
    ) return;
    const liveLastUser = [...liveSession.messages]
      .reverse()
      .find((message) => message.role === "user" && message.requestSnapshot);
    if (!liveLastUser?.requestSnapshot) return;
    const decision = decideFailedTurnReplay(
      liveSession.messages,
      { ...liveLastUser, requestSnapshot: liveLastUser.requestSnapshot },
      remote,
    );
    if (decision.kind === "refresh") {
      void loadSession(session.sessionId);
      return;
    }
    if (decision.kind === "reconcile_regenerate") {
      dispatch({
        type: "RECONCILE_TURN",
        key,
        turnId: null,
        // Persisted IDs may arrive as strings; the existing
        // reconciliation path preserves them despite its numeric legacy type.
        userMessageId: decision.userId as number,
        assistantMessageId: null,
      });
    }
    if (decision.kind === "regenerate" || decision.kind === "reconcile_regenerate") {
      await regenerateLastMessage(true);
      return;
    }
    // The first attempt failed before the user row reached storage.
    retryUnsavedTail();
  }), [dispatch, holdQueueDuring, loadSession, regenerateLastMessage, sendMessage, stateRef, step]);

  const derivedState = useMemo<ChatState>(() => {
    const current = ensureSelectedSession(state, readStoredResponseLanguage);
    return {
      sessionKey: current.key,
      boundFromKey: current.boundFromKey ?? null,
      sessionId: current.sessionId,
      sessionTitle: current.sessionTitle,
      enabledTools: current.enabledTools,
      activeCapability: current.activeCapability,
      workspaceMode: current.workspaceMode,
      knowledgeBases: current.knowledgeBases,
      llmSelection: current.llmSelection,
      masteryPathId: current.masteryPathId,
      masterySessionMode: current.masterySessionMode,
      tmCourse: current.tmCourse,
      courseProposalUpdates: current.courseProposalUpdates,
      createTarget: current.createTarget,
      workspaceId: current.workspaceId,
      personaSelection: current.personaSelection,
      answerBy: current.answerBy,
      resourceSelection: current.resourceSelection,
      messages: current.messages,
      isStreaming: current.isStreaming,
      currentStage: current.currentStage,
      language: readStoredResponseLanguage(),
      selectedBranches: current.selectedBranches,
      queuedMessages: current.queuedMessages ?? [],
      lastTurnFailed: isFailedTurnVisible(
        current.messages,
        current.selectedBranches,
        current.status,
        current.isStreaming,
      ),
      submissionFailed: isUnsent(current),
      submissionNeedsReview: (() => {
        const tail = current.messages[current.messages.length - 1];
        return tail?.role === "user" && tail.failedSubmissionNeedsReview === true;
      })(),
      submissionNotSaved: (() => {
        const tail = current.messages[current.messages.length - 1];
        return tail?.role === "user" && tail.failedSubmissionNotSaved === true;
      })(),
    };
  }, [state]);

  const sessionStatuses = useMemo<Record<string, SessionStatusSnapshot>>(() => {
    const entries: Record<string, SessionStatusSnapshot> = {};
    for (const session of Object.values(state.sessions)) {
      if (!session.sessionId || session.status !== "running") continue;
      entries[session.sessionId] = {
        sessionId: session.sessionId,
        status: session.status,
        activeTurnId: session.activeTurnId,
        updatedAt: session.updatedAt,
      };
    }
    return entries;
  }, [state.sessions]);

  const setTools = useCallback((tools: string[]) => {
    dispatch({ type: "SET_TOOLS", tools });
  }, [dispatch]);

  const setCapability = useCallback((cap: string | null) => {
    dispatch({ type: "SET_CAPABILITY", cap });
  }, [dispatch]);

  const setKBs = useCallback((kbs: string[]) => {
    dispatch({ type: "SET_KB", kbs });
  }, [dispatch]);

  const setLLMSelection = useCallback((selection: LLMSelection | null) => {
    dispatch({ type: "SET_LLM_SELECTION", selection });
  }, [dispatch]);

  const setMasteryPathId = useCallback((masteryPathId: string | null) => {
    const normalized = masteryPathId?.trim() || null;
    dispatch({ type: "SET_MASTERY_PATH_ID", masteryPathId: normalized });
  }, [dispatch]);

  const setMasterySessionMode = useCallback((mode: string | null) => {
    dispatch({
      type: "SET_MASTERY_SESSION_MODE",
      mode: mode?.trim() || null,
    });
  }, [dispatch]);

  const setPersonaSelection = useCallback((persona: string) => {
    dispatch({ type: "SET_PERSONA_SELECTION", persona });
  }, [dispatch]);

  const setAnswerBy = useCallback((answerBy: string | null) => {
    dispatch({ type: "SET_ANSWER_BY", answerBy });
  }, [dispatch]);

  const setResourceSelection = useCallback((selection: ResourceSelection) => {
    dispatch({ type: "SET_RESOURCE_SELECTION", selection });
  }, [dispatch]);
  const setCreateTarget = useCallback((createTarget: string | null) => {
    dispatch({ type: "SET_CREATE_TARGET", createTarget });
  }, [dispatch]);

  const setLanguage = useCallback((lang: string) => {
    dispatch({ type: "SET_LANGUAGE", lang });
  }, [dispatch]);

  const renameSessionTitle = useCallback(async (title: string) => {
    const trimmed = title.trim();
    if (!trimmed) return;
    const currentState = stateRef.current;
    const key = currentState.selectedKey;
    if (!key) return;
    const session = currentState.sessions[key];
    const sessionId = session?.sessionId;
    if (!sessionId) return;
    const updated = await updateSessionTitle(sessionId, trimmed);
    dispatch({
      type: "SET_SESSION_TITLE",
      key,
      title: updated.title || trimmed,
    });
  }, [dispatch, stateRef]);

  const newSession = useCallback(
    (configuration?: SessionConfiguration) => {
      const key = makeDraftKey();
      step(() => {
        dispatch({ type: "NEW_SESSION", key, configuration });
        // The provider stays mounted while /chat pages come and go. Restore
        // unsent first turns every time a page creates a fresh draft, too.
        dispatch({
          type: "ENSURE_DRAFT_SESSION",
          key,
          failedRecords: readFailedSubmissions(draftFailedSubmissionKey()),
        });
      });
      return key;
    },
    [dispatch, makeDraftKey, step],
  );

  const configureSession = useCallback(
    (configuration: SessionConfiguration, sessionKey?: string) => {
      dispatch({
        type: "CONFIGURE_SESSION",
        key: sessionKey,
        configuration,
      });
    },
    [dispatch],
  );

  const discardFailedSubmission = useCallback((messageId: number): boolean => {
    const currentState = stateRef.current;
    const key = currentState.selectedKey;
    const session = key ? currentState.sessions[key] : undefined;
    if (!key || !session || session.isStreaming) return false;
    const message = session.messages.find((item) => item.id === messageId);
    if (message?.role !== "user" || !message.failedSubmission || messageId >= 0 || !message.failedSubmissionId) return false;
    const storageKey = session.sessionId ?? draftFailedSubmissionKey();
    const rootId = message.requestSnapshot?.replacementRootSubmissionId ?? message.failedSubmissionId;
    const pendingEdits = readFailedSubmissions(storageKey, true).filter((record) => {
      const snapshot = record.requestSnapshot as MessageRequestSnapshot;
      return (snapshot?.replacementRootSubmissionId ?? snapshot?.replacesSubmissionId) === rootId;
    });
    for (const pendingEdit of pendingEdits) {
      if (pendingEdit.submissionId && !clearFailedSubmission(storageKey, pendingEdit.submissionId)) return false;
    }
    if (rootId !== message.failedSubmissionId && !clearFailedSubmission(storageKey, rootId)) return false;
    if (!clearFailedSubmission(storageKey, message.failedSubmissionId) && !message.failedSubmissionNotSaved) return false;
    dispatch({ type: "DISCARD_FAILED_SUBMISSION", key, messageId, submissionId: message.failedSubmissionId });
    return true;
  }, [dispatch, stateRef]);

  const editMessage = useCallback(
    async (messageId: number, newContent: string): Promise<boolean> => {
      const generation = runtimeGeneration.current;
      const trimmed = newContent.trim();
      if (!trimmed) return false;
      const currentState = stateRef.current;
      const key = currentState.selectedKey;
      if (!key) return false;
      const session = currentState.sessions[key];
      if (!session) return false;
      // Edits create a new branch via a fresh turn — block while one is
      // already running so we don't queue against an in-flight stream
      // (matches the delete-turn guard).
      if (session.isStreaming) return false;
      const local = session.messages.find((message) => message.id === messageId && message.role === "user");
      if (local?.failedSubmission && local.failedSubmissionId && local.requestSnapshot && !local.failedSubmissionNeedsReview) {
        if (!(await supportsSubmissionReplacement()) || generation !== runtimeGeneration.current) return false;
        const rootId = local.requestSnapshot.replacementRootSubmissionId ?? local.failedSubmissionId;
        const pending = readFailedSubmissions(session.sessionId ?? draftFailedSubmissionKey()).find((record) => {
          const snapshot = record.requestSnapshot as MessageRequestSnapshot;
          return (snapshot?.replacementRootSubmissionId ?? snapshot?.replacesSubmissionId) === rootId;
        });
        const pendingRequest = (pending?.requestSnapshot as MessageRequestSnapshot | undefined)
          ?.replacementRequest;
        const sameEdit = pending?.content === trimmed && isRepeatable(pendingRequest);
        if (pending && !sameEdit) {
          const priorEdit = pending.requestSnapshot as MessageRequestSnapshot;
          if (!priorEdit.replacesSubmissionId || !priorEdit.replacementRequest) return false;
          // A request of an older page is refused whenever it arrives.
          if (isRepeatable(priorEdit.replacementRequest)) try {
            // Before chaining another edit, resolve the uncertain predecessor.
            // It might never have reached the server, so replacing its ID alone
            // would leave the original delayed request free to be admitted.
            await replaceSubmission(priorEdit.replacesSubmissionId, priorEdit.replacementRequest);
            if (generation !== runtimeGeneration.current) return false;
          } catch (error) {
            // A refusal settles it as well: the predecessor will not run.
            if (!(error instanceof ConversationChangedError ||
              error instanceof AttachmentsRefusedError)) return false;
          }
        }
        const snapshot = { ...(sameEdit ? pending.requestSnapshot as MessageRequestSnapshot : local.requestSnapshot), content: trimmed };
        if (!sameEdit) {
          delete snapshot.replacementRequest;
          delete snapshot.replacesSubmissionId;
        }
        return sendMessage(trimmed, undefined, undefined, undefined, {
          requestSnapshotOverride: snapshot,
          retrySubmissionId: sameEdit ? pending.submissionId : undefined,
          replacesSubmissionId: sameEdit ? (pending.requestSnapshot as MessageRequestSnapshot).replacesSubmissionId : pending?.submissionId ?? local.failedSubmissionId,
          replacementRootSubmissionId: rootId,
          replacedMessageId: messageId,
          parentMessageId: local.parentMessageId != null && local.parentMessageId > 0 ? local.parentMessageId : null,
        });
      }
      const view = await reader.readSeen(session);
      const savedId = messageId > 0 ? messageId : view.savedIds.get(messageId);
      const original = view.messages.find(
        (message) => message.id === savedId && message.role === "user",
      ) ?? (messageId > 0 ? local : undefined);
      if (original?.id === undefined || generation !== runtimeGeneration.current) return false;
      const parentId = original.parentMessageId ?? null;
      return sendMessage(
        trimmed,
        original.attachments,
        undefined,
        undefined,
        { parentMessageId: parentId,
          editedMessageId: original.id,
          newestSeenMessageId: newestSeenBelow(view.messages, view.seen, original.parentMessageId),
          requestSnapshotOverride: (local?.requestSnapshot ?? original.requestSnapshot)
            ? withCurrentGenerationSettings(
                {
                  ...(local?.requestSnapshot ?? original.requestSnapshot)!,
                  content: trimmed,
                  // An edit is a new turn under the current settings; it does
                  // not inherit the failed submission's replacement identity.
                  replacesSubmissionId: undefined,
                  replacementRequest: undefined,
                },
                session,
                readStoredResponseLanguage(),
              )
            : undefined },
        undefined,
        undefined,
      );
    },
    [reader, sendMessage, stateRef],
  );

  const retryFailedSubmission = useCallback(async (messageId: number): Promise<boolean> => {
    const current = stateRef.current;
    const key = current.selectedKey;
    const session = key ? current.sessions[key] : undefined;
    const message = session?.messages.find((item) => item.id === messageId);
    if (!key || !session || session.isStreaming || !message?.failedSubmission ||
      !message.failedSubmissionId || !message.requestSnapshot || message.failedSubmissionNeedsReview) return false;
    if (message.requestSnapshot.replacesSubmissionId && !(await supportsSubmissionReplacement())) return false;
    const rootId = message.requestSnapshot.replacementRootSubmissionId ?? message.failedSubmissionId;
    const pending = readFailedSubmissions(session.sessionId ?? draftFailedSubmissionKey()).find((record) => {
      const snapshot = record.requestSnapshot as MessageRequestSnapshot;
      return (snapshot?.replacementRootSubmissionId ?? snapshot?.replacesSubmissionId) === rootId;
    });
    if (pending && pending.submissionId !== message.failedSubmissionId) return editMessage(messageId, pending.content);
    // Older recovery records did not retain the actual wire request. Reusing
    // their ID can conflict with an already-reserved digest after a reload.
    // Fence that ID before starting anew, including attachment-only drafts.
    // The same way out when the message this edit replaces was deleted: that
    // request can never be admitted, so its text goes out as a new message.
    const editTarget = message.requestSnapshot.submissionRequest?.edited_message_id;
    const targetGone = typeof editTarget === "number" &&
      !message.requestSnapshot.replacementRequest &&
      !session.messages.some((item) => item.id === editTarget);
    // So does a request that an older page has stored.
    if (targetGone ||
        (!isRepeatable(message.requestSnapshot.submissionRequest) &&
          !isRepeatable(message.requestSnapshot.replacementRequest))) {
      return sendMessage(message.content, undefined, undefined, undefined, {
        requestSnapshotOverride: message.requestSnapshot,
        replacesSubmissionId: message.failedSubmissionId,
        replacementRootSubmissionId: rootId,
        replacedMessageId: messageId,
        parentMessageId: message.parentMessageId != null && message.parentMessageId > 0 ? message.parentMessageId : null,
      });
    }
    // Move this exact local row to the active tail while retaining its causal
    // ID; retrying an older draft must never resend the newest row instead.
    // One step: the row holds back a waiting message until it is gone, and `sendMessage` does so
    // from its start.
    const { requestSnapshot, failedSubmissionId: submissionId } = message;
    return step(() => {
      dispatch({ type: "DISCARD_FAILED_SUBMISSION", key, messageId, submissionId });
      return sendMessage(message.content, undefined, undefined, undefined, {
        requestSnapshotOverride: requestSnapshot, retrySubmissionId: submissionId,
        parentMessageId: message.parentMessageId != null && message.parentMessageId > 0 ? message.parentMessageId : null,
      });
    });
  }, [stateRef, editMessage, step, sendMessage, dispatch]);

  const switchBranch = useCallback(
    (parentMessageId: number | null, childId: number) => {
      const currentState = stateRef.current;
      const key = currentState.selectedKey;
      if (!key) return;
      const session = currentState.sessions[key];
      if (!session) return;
      const parentKey =
        parentMessageId == null ? "null" : String(parentMessageId);
      dispatch({
        type: "SET_SELECTED_BRANCH",
        key,
        parentKey,
        childId,
      });
      const sessionId = session.sessionId;
      if (!sessionId || childId < 0) return;
      const nextSelections = persistedBranchSelections({
        ...session.selectedBranches,
        [parentKey]: childId,
      });
      if (Object.keys(nextSelections).length === 0) return;
      // Fire-and-forget — local state is the source of truth for the UI;
      // the server copy only matters for reload-time hydration.
      updateBranchSelection(sessionId, nextSelections).catch((err) => {
        console.warn("Failed to persist branch selection:", err);
      });
    },
    [dispatch, stateRef],
  );

  const deleteTurn = useCallback(
    async (messageId: number): Promise<DeleteMessageResult> => {
      const generation = runtimeGeneration.current;
      const currentState = stateRef.current;
      const key = currentState.selectedKey;
      const empty = (): DeleteMessageResult => ({
        detachedThreadIds: [],
        deletedMessageIds: [],
      });
      if (!key) return empty();
      const session = currentState.sessions[key];
      if (!session || !session.sessionId) return empty();
      if (session.isStreaming) return empty();
      // The row may still have its temporary id (#739): look the message up
      // in what the server returns.
      let target: MessageItem | undefined;
      try {
        target = await resolvePersistedMessage(
          session.messages,
          messageId,
          "user",
          async () =>
            session.sessionId
              ? await loadSession(session.sessionId)
              : undefined,
        );
      } catch {
        return empty();
      }
      if (
        !target ||
        typeof target.id !== "number" ||
        target.id < 0 ||
        generation !== runtimeGeneration.current
      ) {
        return empty();
      }
      const effectiveId = target.id;
      try {
        const result = await deleteMessage(session.sessionId, effectiveId);
        dispatch({ type: "DELETE_TURN", key, messageId: effectiveId });
        // The server detached any Little Tutor thread filed under the deleted
        // message. Both the thread list and the open side-chat tabs subscribe
        // to this bus, so marker/popover/context state refresh together.
        notifySessionsChanged();
        return result;
      } catch (err) {
        console.error("Failed to delete turn:", err);
        return empty();
      }
    },
    [dispatch, loadSession, stateRef],
  );

  // ── Messages sent while a turn runs ───────────────────────────
  const queueMessage = useCallback(
    (content: string, send: QueuedMessage["send"], steerable: boolean) => {
      const key = stateRef.current.selectedKey;
      if (!key) return;
      dispatch({
        type: "QUEUE_MESSAGE",
        key,
        message: { id: newCommandId(), content, send, steerable, offeredTo: null },
      });
    },
    [dispatch, stateRef],
  );

  const withdrawQueuedMessage = useCallback(
    (id: string) => {
      const key = stateRef.current.selectedKey;
      const session = key ? stateRef.current.sessions[key] : undefined;
      const queued = session?.queuedMessages?.find((item) => item.id === id);
      if (!key || !session || !queued) return;
      dispatch({ type: "DROP_QUEUED", key, ids: [id] });
      // Already offered: take it back before the turn's next step reads it.
      if (queued.offeredTo && queued.offeredTo === session.activeTurnId) {
        void sendThroughRunner(key, {
          type: "user_input",
          turn_id: queued.offeredTo,
          content: "",
          withdraw: id,
          command_id: newCommandId(),
          protocol_version: PROTOCOL_VERSION,
        });
      }
    },
    [dispatch, sendThroughRunner, stateRef],
  );

  // Offer what can steer to the turn running now; it reads them between steps.
  const offerQueued = useCallback(
    (key: string, session: SessionEntry) => {
      const turnId = session.activeTurnId;
      if (!session.isStreaming || !turnId) return;
      const offers = (session.queuedMessages ?? []).filter(
        (queued) => queued.steerable && queued.offeredTo !== turnId,
      );
      if (!offers.length) return;
      dispatch({ type: "OFFER_QUEUED", key, ids: offers.map((queued) => queued.id), turnId });
      for (const queued of offers) {
        void sendThroughRunner(
          key,
          {
            type: "user_input",
            turn_id: turnId,
            content: queued.content,
            command_id: queued.id,
            protocol_version: PROTOCOL_VERSION,
          },
          { awaitAck: true },
        );
      }
    },
    [dispatch, sendThroughRunner],
  );

  // Once the turn has ended, what it never read goes as the next turn — one
  // at a time, so later messages can steer that one in turn.
  const sendNextQueued = useCallback(
    (key: string, session: SessionEntry) => {
      const next = session.queuedMessages?.[0];
      if (
        !next ||
        session.isStreaming ||
        session.status === "running" ||
        // A send the server never received is retried by hand, not queued past.
        isUnsent(session) ||
        endingRef.current.has(key) ||
        // The one before is still on its way out: its files, or what the server has by now.
        [...preparingRef.current].some((message) => message.key === key)
      ) {
        return;
      }
      // One step: with the message out of the queue but not taken yet, the one after it would go.
      void step(() => {
        dispatch({ type: "DROP_QUEUED", key, ids: [next.id] });
        return sendMessage(...next.send);
      });
    },
    [dispatch, sendMessage, step],
  );

  useLayoutEffect(() => {
    followTurnRef.current = (key, turnId, { parked }) => {
      const message = { type: "subscribe_turn", turn_id: turnId, after_seq: 0 } as const;
      // `sendThroughRunner` drops a command once the conversation is not streaming, and a parked
      // turn is exactly that.
      if (parked) ensureRunner(key, { resume: false }).client.send(message);
      else void sendThroughRunner(key, message, { resume: false });
    };
  }, [ensureRunner, sendThroughRunner]);

  useLayoutEffect(() => {
    followUpRef.current = () => {
      reader.readMissedTurns();
      const { selectedKey: key, sessions } = stateRef.current;
      const session = key ? sessions[key] : undefined;
      if (!key || !session) return;
      offerQueued(key, session);
      sendNextQueued(key, session);
    };
    // A page that is gone sends nothing more.
    return () => void (followUpRef.current = () => {});
  }, [offerQueued, reader, sendNextQueued, stateRef]);

  // Memoize the context value so consumers don't re-render on every render of
  // this provider. Without this wrap, every stream-event-driven reducer
  // dispatch produced a fresh object identity, cascading a re-render through
  // every adapter consumer (chat page, composer, sidebar) on each
  // token. The callbacks below are already stable via useCallback; the only
  // things that should change identity are derivedState, sessionStatuses,
  // and sidebarRefreshToken.
  const value = useMemo<ChatContextValue>(
    () => ({
      state: derivedState,
      setTools,
      setCapability,
      setKBs,
      setLLMSelection,
      setMasteryPathId,
      setMasterySessionMode,
      setPersonaSelection,
      setAnswerBy,
      setResourceSelection,
      setCreateTarget,
      setLanguage,
      sendMessage,
      queueMessage,
      withdrawQueuedMessage,
      returnedMessage: returned,
      acceptReturnedMessage,
      cancelStreamingTurn,
      submitUserReply,
      regenerateLastMessage,
      resendLastMessage,
      deleteTurn,
      discardFailedSubmission,
      retryFailedSubmission,
      editMessage,
      switchBranch,
      renameSessionTitle,
      newSession,
      configureSession,
      loadSession,
      showCachedSession: reader.showCached,
      loadMessageTrace: steps.show,
      releaseMessageTrace: steps.hide,
      selectedSessionId: derivedState.sessionId,
      sessionStatuses,
      sidebarRefreshToken: state.sidebarRefreshToken,
    }),
    [
      derivedState,
      setTools,
      setCapability,
      setKBs,
      setLLMSelection,
      setMasteryPathId,
      setMasterySessionMode,
      setPersonaSelection,
      setAnswerBy,
      setResourceSelection,
      setCreateTarget,
      setLanguage,
      sendMessage,
      queueMessage,
      returned,
      acceptReturnedMessage,
      withdrawQueuedMessage,
      cancelStreamingTurn,
      submitUserReply,
      regenerateLastMessage,
      resendLastMessage,
      deleteTurn,
      discardFailedSubmission,
      retryFailedSubmission,
      editMessage,
      switchBranch,
      renameSessionTitle,
      newSession,
      configureSession,
      loadSession,
      reader,
      steps,
      sessionStatuses,
      state.sidebarRefreshToken,
    ],
  );

  return <ChatCtx.Provider value={value}>{children}</ChatCtx.Provider>;
}

/** Transitional state adapter for surfaces that have not moved to store selectors yet. */
/** The chat state where a provider holds it, or null (a surface that also renders outside chat). */
export function useOptionalChatStateAdapter() {
  return useContext(ChatCtx);
}

export function useChatStateAdapter() {
  const ctx = useContext(ChatCtx);
  if (!ctx)
    throw new Error(
      "useChatStateAdapter must be inside ChatStateAdapterProvider",
    );
  return ctx;
}
