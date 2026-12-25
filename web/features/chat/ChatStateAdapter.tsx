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
  type MessageAttachment,
  messageFiles,
  wireAttachments,
} from "@/features/chat/model/attachments";

import {
  clearFailedSubmission,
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
import {
  RESPONSE_LANGUAGE_EVENT,
  RESPONSE_LANGUAGE_STORAGE_KEY,
  readStoredChatResponseTimeout,
  readStoredResponseLanguage,
  resolveResponseLanguage,
  writeStoredActiveSessionId,
} from "@/context/app-shell-storage";
import type { LLMSelection } from "@/features/chat/model/protocol";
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
  nearestSavedId,
  newestSeenBelow,
  persistedBranchSelections,
  tipMessageId,
} from "@/lib/message-branches";
import { resolvePersistedMessage } from "@/lib/optimistic-id";
import { reportPageRefused } from "@/lib/page-build";
import { recoveryPrincipal, RECOVERY_PRINCIPAL_CHANGED } from "@/lib/recovery-principal";
import { decideFailedTurnReplay, isFailedTurnVisible } from "@/lib/chat-resend";
import { hasPendingAskUserInMessages, pendingAskUserKeyInMessages } from "@/lib/ask-user-state";
import { notify } from "@/lib/notifications";
import i18n from "i18next";
import { MASTERY_WORKSPACE_MODE } from "@/lib/workspace-mode";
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
import { createTurnFlow, type TurnFlow } from "@/core/turn/turn-flow";
import type { ConnectionProblem, TurnProblem } from "@/core/turn/turn-report";
import {
  draftFailedSubmissionKey,
  isRepeatable,
  isUnsent,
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

const problemText = (problem: ConnectionProblem) => problem === "connectionLost"
  ? i18n.t("Connection lost while generating. Please retry your message.")
  : i18n.t("Couldn't reach the server. Please check your connection and retry.");

const reducer = createConversationReducer({
  responseLanguage: readStoredResponseLanguage,
  problemText,
});

function showProblem(problem: TurnProblem): void {
  if (problem.code === "refused") {
    notify(problem.message, { tone: "error", durationMs: 10_000 });
  } else if (problem.code === "unsentNotMoved") {
    notify(i18n.t(
      "Some unsent messages could not be moved into this conversation. Open a new chat to recover them.",
    ), { tone: "error", durationMs: 10_000 });
  } else {
    notify(problemText(problem.code), { tone: "error", durationMs: 6000 });
  }
}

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
  const sendMessageRef = useRef<SendMessage>(() => {});
  const outdatedNoticeShownRef = useRef(false);
  const [{ store, step, stateRef, dispatch, setReturned, flow }] = useState(() => {
    const chat = createChatStore(() => flow.followUp());
    const flow: TurnFlow = createTurnFlow({
      conversations: { get: () => chat.stateRef.current, dispatch: chat.dispatch, step: chat.step },
      server: {
        getSession: (...request) => getSession(...request),
        updateBranchSelection: (...request) => updateBranchSelection(...request),
        getMessageTrace: (...request) => getMessageTrace(...request),
      },
      sendMessage: (...message) => sendMessageRef.current(...message),
      giveBack: chat.setReturned,
      language: readStoredResponseLanguage,
      answerTimeoutMs: () => readStoredChatResponseTimeout() * 1000,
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
    });
    return { ...chat, flow };
  });
  const { connections, queue, reader, requests, steps } = flow;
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
  const draftCounterRef = useRef(0);
  const acceptReturnedMessage = useCallback(() => setReturned(null), [setReturned]);
  const resolvingResendRef = useRef<Set<string>>(new Set());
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
        flow.reset();
        resolvingResendRef.current.clear();
        dispatch({ type: "RESET_ACCOUNT" });
        writeStoredActiveSessionId(null);
      }
      dispatch({ type: "ENSURE_DRAFT_SESSION", key: `draft_${Date.now()}_${++draftCounterRef.current}`,
        failedRecords: readFailedSubmissions(draftFailedSubmissionKey()) });
    });
    window.addEventListener(RECOVERY_PRINCIPAL_CHANGED, onPrincipalChanged);
    onPrincipalChanged();
    return () => window.removeEventListener(RECOVERY_PRINCIPAL_CHANGED, onPrincipalChanged);
  }, [dispatch, flow, step]);

  useEffect(() => {
    if (!state.selectedKey) return;
    steps.hideOthers(state.selectedKey);
  }, [state.selectedKey, steps]);

  useLayoutEffect(() => flow.start(), [flow]);

  const makeDraftKey = useCallback(() => {
    draftCounterRef.current += 1;
    return `draft_${Date.now()}_${draftCounterRef.current}`;
  }, []);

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
      const generation = flow.generation();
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
        if (generation !== flow.generation()) return false;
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
      if (generation !== flow.generation()) return false;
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
        if (generation !== flow.generation()) return false;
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
        connections.noteTurnStart(key);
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
        requests.submissions.set(key, {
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
          if (generation !== flow.generation()) return true;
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
          connections.open(key).client.send({ type: "subscribe_turn", turn_id: receipt.turn.id, after_seq: 0 });
          return true;
        } catch (error) {
          if (generation !== flow.generation()) return true;
          requests.submissions.delete(key);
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
      return connections.send(key, command);
    },
    [flow, stateRef, connections, makeDraftKey, dispatch, reader, step, requests.submissions, loadSession, setReturned],
  );

  const sendMessage = useCallback(
    (...message: Parameters<SendMessage>) => queue.holdDuring(() => prepareAndSend(...message)),
    [queue, prepareAndSend],
  );

  const cancelStreamingTurn = useCallback(async () => {
    const generation = flow.generation();
    const currentState = stateRef.current;
    const key = currentState.selectedKey;
    if (!key) return;
    const session = currentState.sessions[key];
    if (!session) return;
    const turnId = session.activeTurnId;
    const startedTurns = connections.startedTurns(key);
    const runner = connections.get(key);
    if (runner) {
      if (turnId) {
        try {
          if (!await runner.client.sendAwaitingAck({ type: "cancel_turn", turn_id: turnId })) {
            notify(i18n.t("Couldn't reach the server. Please check your connection and retry."), { tone: "error" });
            return;
          }
          if (generation !== flow.generation()) return;
          // The turn was over before the stop was confirmed, and the next one may have begun.
          const live = stateRef.current.sessions[key];
          if (connections.startedTurns(key) !== startedTurns ||
              (live?.isStreaming && live.activeTurnId !== turnId)) return;
        } catch {
          notify(i18n.t("Couldn't reach the server. Please check your connection and retry."), { tone: "error" });
          return;
        }
      }
      if (turnId) {
        if (stateRef.current.sessions[key]?.isStreaming) connections.noteEnding(key, runner.client);
        connections.retire(key, runner.client);
      } else {
        connections.close(key);
      }
    }
    if (session.isStreaming) {
      // Stop is not proof that the server accepted the user row. In
      // particular, before a turn ID exists another tab may have stored a
      // newer attempt with this same logical submission ID. Keep the record
      // until a server transcript or DONE proves acceptance.
      const pendingSubmission = requests.submissions.get(key);
      if (pendingSubmission) requests.submissions.delete(key);
      dispatch({
        type: "STREAM_END", key,
        turnId,
        status: pendingSubmission && !turnId ? "failed" : "cancelled",
        submissionFailed: Boolean(pendingSubmission && !turnId),
      });
    }
  }, [flow, stateRef, connections, requests.submissions, dispatch]);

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
      const runner = connections.open(key);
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
      return connections.send(key, message, { awaitAck: true });
    },
    [connections, stateRef],
  );

  const regenerateLastMessage = useCallback((replaySnapshot = false) => queue.holdDuring(async () => {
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
    // A card's answer has no submission id; its text has to do.
    if (ownId !== askedId && ownId !== Number(savedIds.get(askedId)) &&
        (asked.failedSubmissionId
          ? lastUser.failedSubmissionId !== asked.failedSubmissionId
          : lastUser.content !== asked.content)) return;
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
        requests.regenerated.set(key, { ...answer });
        dispatch({ type: "POP_LAST_ASSISTANT", key, messageId: answer.id });
      } else {
        requests.regenerated.delete(key);
      }
      connections.noteTurnStart(key);
      dispatch({
        type: "STREAM_START", key, startedAt: Date.now() / 1000,
        capability: lastUser.requestSnapshot?.capability ?? lastUser.capability ?? null,
        questionId: ownId,
      });
    });
    void connections.send(key, {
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
  }), [queue, stateRef, reader, step, connections, loadSession, dispatch, requests.regenerated]);

  const resendLastMessage = useCallback(() => queue.holdDuring(async () => {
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
        requests.resent.set(key, { ...lastMessage });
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
        const stash = requests.resent.get(key);
        requests.resent.delete(key);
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
  }), [queue, stateRef, step, requests.resent, dispatch, sendMessage, loadSession, regenerateLastMessage]);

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
      const generation = flow.generation();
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
        if (!(await supportsSubmissionReplacement()) || generation !== flow.generation()) return false;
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
            if (generation !== flow.generation()) return false;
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
      if (original?.id === undefined || generation !== flow.generation()) return false;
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
    [flow, reader, sendMessage, stateRef],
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
      const generation = flow.generation();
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
    [dispatch, flow, loadSession, stateRef],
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
        void connections.send(key, {
          type: "user_input",
          turn_id: queued.offeredTo,
          content: "",
          withdraw: id,
          command_id: newCommandId(),
          protocol_version: PROTOCOL_VERSION,
        });
      }
    },
    [dispatch, connections, stateRef],
  );

  useLayoutEffect(() => {
    sendMessageRef.current = sendMessage;
  }, [sendMessage]);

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
