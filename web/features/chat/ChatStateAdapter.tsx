// Modified by the Gradus project, 2026.
"use client";

import { uploadInlineFiles } from "@/features/chat/api/file-uploads";
import { refusedFilesMessage } from "@/features/chat/controllers/pending-attachments";
import { releaseSentFiles } from "@/features/chat/controllers/uploads";
import type { MessageAttachment } from "@/features/chat/model/attachments";
import { readFailedSubmissions } from "@/lib/failed-submissions";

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
import {
  RESPONSE_LANGUAGE_EVENT,
  RESPONSE_LANGUAGE_STORAGE_KEY,
  readStoredChatResponseTimeout,
  readStoredResponseLanguage,
  resolveResponseLanguage,
  writeStoredActiveSessionId,
} from "@/context/app-shell-storage";
import type { LLMSelection } from "@/features/chat/model/protocol";
import { notifySessionsChanged } from "@/lib/session-events";
import {
  getSession,
  replaceSubmission,
  getMessageTrace,
  deleteMessage,
  supportsSubmissionReplacement,
  updateBranchSelection,
  updateSessionTitle,
  type DeleteMessageResult,
} from "@/lib/session-api";
import {
  persistedBranchSelections,
} from "@/lib/message-branches";
import { resolvePersistedMessage } from "@/lib/optimistic-id";
import { reportPageRefused } from "@/lib/page-build";
import { recoveryPrincipal, RECOVERY_PRINCIPAL_CHANGED } from "@/lib/recovery-principal";
import { isFailedTurnVisible } from "@/lib/chat-resend";
import { notify } from "@/lib/notifications";
import i18n from "i18next";
import {
  emptyResourceSelection,
  ensureSelectedSession,
  type ChatState,
  type DraftNotice,
  type MessageItem,
  type MessageRequestSnapshot,
  type ProviderState,
  type QueuedMessage,
  type ResourceSelection,
  type SendMessage,
  type SendMessageOptions,
  type SessionConfiguration,
  type SessionRuntimeStatus,
} from "@/core/turn/conversation-state";
import { hydrateMessageAttachments } from "@/core/turn/saved-conversation";
import { createTurnFlow } from "@/core/turn/turn-flow";
import type { ConnectionProblem, TurnProblem } from "@/core/turn/turn-report";
import {
  draftFailedSubmissionKey,
  isUnsent,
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

const problemText = (problem: ConnectionProblem) => problem === "connectionLost"
  ? i18n.t("Connection lost while generating. Please retry your message.")
  : i18n.t("Couldn't reach the server. Please check your connection and retry.");

function showProblem(problem: TurnProblem): void {
  switch (problem.code) {
    case "connectionLost":
      return notify(problemText(problem.code), { tone: "error", durationMs: 6000 });
    case "unreachable":
      return notify(problemText(problem.code), {
        tone: "error", ...(problem.turnEnded ? { durationMs: 6000 } : {}),
      });
    case "refused":
      return notify(problem.message, { tone: "error", durationMs: 10_000 });
    case "filesRefused":
      return notify(refusedFilesMessage(problem.missing, i18n.t), {
        tone: "error", durationMs: 10_000,
      });
    case "filesNotUploaded":
      return notify(i18n.t("The files of this message could not be uploaded. Try again later."), {
        tone: "error", durationMs: 10_000,
      });
    case "unsentNotMoved":
      return notify(i18n.t(
        "Some unsent messages could not be moved into this conversation. Open a new chat to recover them.",
      ), { tone: "error", durationMs: 10_000 });
    case "unsentNotSaved":
      return notify(i18n.t(
        "This unsent message could not be saved in your browser. Copy it before leaving this page.",
      ), { tone: "error", ...(problem.sent ? { durationMs: 10_000 } : {}) });
  }
}

/** The selected conversation's turn has ended and a waiting message follows at once. */
function endsBeforeNextTurn(before: ProviderState, after: ProviderState): boolean {
  const key = before.selectedKey;
  if (!key || after.selectedKey !== key || !before.sessions[key]?.isStreaming) return false;
  const session = after.sessions[key];
  return Boolean(session && !session.isStreaming && session.queuedMessages?.length);
}

interface SessionStatusSnapshot {
  sessionId: string;
  status: SessionRuntimeStatus;
  activeTurnId: string | null;
  updatedAt: number;
}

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
          turnId?: string;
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
  const outdatedNoticeShownRef = useRef(false);
  const [flow] = useState(() => createTurnFlow({
    server: {
      getSession: (...request) => getSession(...request),
      updateBranchSelection: (...request) => updateBranchSelection(...request),
      getMessageTrace: (...request) => getMessageTrace(...request),
      replaceSubmission: (...request) => replaceSubmission(...request),
      supportsSubmissionReplacement: () => supportsSubmissionReplacement(),
      uploadInlineFiles: (...request) => uploadInlineFiles(...request),
    },
    language: readStoredResponseLanguage,
    answerTimeoutMs: () => readStoredChatResponseTimeout() * 1000,
    problemText,
    onProblem: showProblem,
    onNotice(notice) {
      if (notice.code === "filesTaken") {
        releaseSentFiles(notice.sessionId, notice.files);
      } else if (!reportPageRefused() && !outdatedNoticeShownRef.current) {
        // Only a refresh helps, so once is enough for the life of the page.
        outdatedNoticeShownRef.current = true;
        notify(i18n.t("This page has been updated. Please refresh."), {
          tone: "error",
          durationMs: 10_000,
        });
      }
    },
  }));
  const { conversations, newDraftKey, reader, state: store, steps } = flow;
  const { dispatch, step } = conversations;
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
  const loadSession = reader.read;
  const [firstPrincipal] = useState(recoveryPrincipal);
  const principalRef = useRef(firstPrincipal);
  const principalResolvedRef = useRef(firstPrincipal !== null);

  useEffect(() => {
    const onPrincipalChanged = () => step(() => {
      const principal = recoveryPrincipal();
      if (principal === principalRef.current) return;
      const firstResolution = !principalResolvedRef.current && principalRef.current === null;
      principalRef.current = principal;
      if (principal !== null) principalResolvedRef.current = true;
      if (!firstResolution) {
        flow.changeAccount();
        writeStoredActiveSessionId(null);
      }
      dispatch({ type: "ENSURE_DRAFT_SESSION", key: newDraftKey(),
        failedRecords: readFailedSubmissions(draftFailedSubmissionKey()) });
    });
    window.addEventListener(RECOVERY_PRINCIPAL_CHANGED, onPrincipalChanged);
    onPrincipalChanged();
    return () => window.removeEventListener(RECOVERY_PRINCIPAL_CHANGED, onPrincipalChanged);
  }, [dispatch, flow, newDraftKey, step]);

  useLayoutEffect(() => flow.start(), [flow]);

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
      key: newDraftKey(),
      failedRecords: readFailedSubmissions(draftFailedSubmissionKey()),
    });
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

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
    const currentState = conversations.get();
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
  }, [dispatch, conversations]);

  const newSession = useCallback(
    (configuration?: SessionConfiguration) => {
      const key = newDraftKey();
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
    [dispatch, newDraftKey, step],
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

  const switchBranch = useCallback(
    (parentMessageId: number | null, childId: number) => {
      const currentState = conversations.get();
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
    [dispatch, conversations],
  );

  const deleteTurn = useCallback(
    async (messageId: number): Promise<DeleteMessageResult> => {
      const generation = flow.generation();
      const currentState = conversations.get();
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
        generation !== flow.generation()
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
    [dispatch, flow, loadSession, conversations],
  );

  const queueMessage = useCallback(
    (content: string, send: QueuedMessage["send"], steerable: boolean) =>
      flow.add({ content, send, steerable }),
    [flow],
  );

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
      sendMessage: flow.send,
      queueMessage,
      withdrawQueuedMessage: flow.withdraw,
      returnedMessage: returned,
      acceptReturnedMessage: flow.acceptReturned,
      cancelStreamingTurn: flow.stop,
      submitUserReply: flow.reply,
      regenerateLastMessage: flow.regenerate,
      resendLastMessage: flow.retryFailed,
      deleteTurn,
      discardFailedSubmission: flow.discardUnsent,
      retryFailedSubmission: flow.retryUnsent,
      editMessage: flow.edit,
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
      queueMessage,
      returned,
      deleteTurn,
      switchBranch,
      renameSessionTitle,
      newSession,
      configureSession,
      loadSession,
      flow,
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
