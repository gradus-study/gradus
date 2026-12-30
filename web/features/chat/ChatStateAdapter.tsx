// Modified by the Gradus project, 2026.
"use client";

import { uploadInlineFiles } from "@/core/turn/file-uploads";
import { refusedFilesMessage } from "@/features/chat/controllers/pending-attachments";
import { releaseSentFiles } from "@/core/composer/uploads";
import type { MessageAttachment } from "@/core/turn/attachments";

import { flushSync } from "react-dom";
import React, {
  createContext,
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
import type { LLMSelection } from "@/core/turn/protocol";
import { notifySessionsChanged } from "@/lib/session-events";
import {
  getSession,
  replaceSubmission,
  getMessageTrace,
  deleteMessage,
  supportsSubmissionReplacement,
  updateBranchSelection,
  updateSessionTitle,
} from "@/lib/session-api";
import { reportPageRefused } from "@/lib/page-build";
import { notify } from "@/lib/notifications";
import i18n from "i18next";
import {
  emptyResourceSelection,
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
} from "@/core/turn/conversation-state";
import type { ConversationChanges } from "@/core/turn/conversation-changes";
import {
  describeOpenConversation,
  runningConversations,
  type RunningConversation,
} from "@/core/turn/open-conversation";
import { hydrateMessageAttachments } from "@/core/turn/saved-conversation";
import { createTurnFlow } from "@/core/turn/turn-flow";
import type { ConnectionProblem, TurnProblem } from "@/core/turn/turn-report";
import type { ReturnedMessage } from "@/core/turn/unsent-message";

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
    case "submissionRecoveryPending":
      return notify(i18n.t(
        "The earlier send is still being checked. Your copy is kept. Wait a moment, then retry.",
      ), { tone: "error", durationMs: 10_000 });
    case "submissionRecoveryReview":
      return notify(i18n.t(
        "This message cannot be retried automatically. Copy it, check the conversation for a saved copy, and ask for help before sending it again.",
      ), { tone: "error", durationMs: 15_000 });
    case "unsentNotSaved":
      return notify(i18n.t(
        "This unsent message could not be saved in your browser. Copy it before leaving this page.",
      ), { tone: "error", ...(problem.sent ? { durationMs: 10_000 } : {}) });
    case "otherVersionNotStopped":
      return notify(problem.hasWords
        ? i18n.t("The other version has not stopped yet, so nothing was sent. What you wrote is still there. Please try again in a moment.")
        : i18n.t("The other version has not stopped yet, so nothing was done. Please try again in a moment."), { tone: "error", durationMs: 10_000 });
    case "editNotSent":
      return notify(problem.title
        ? i18n.t("Your reworded question in “{{title}}” was not sent. It is still there when you go back.", {
          title: problem.title, interpolation: { escapeValue: false },
        })
        : i18n.t("Your reworded question was not sent. It is still there when you go back."),
      { tone: "error", durationMs: 10_000 });
    case "deleteFailed":
      // The question is still on screen.
      return;
    case "replyUnconfirmed":
    case "alreadyAnswered":
    case "learningModeNotChanged":
      // This interface tells of these where it asks for them.
      return;
  }
}

/** The selected conversation's turn has ended and a waiting message follows at once. */
function endsBeforeNextTurn(before: ProviderState, after: ProviderState): boolean {
  const key = before.selectedKey;
  if (!key || after.selectedKey !== key || !before.sessions[key]?.isStreaming) return false;
  const session = after.sessions[key];
  return Boolean(session && !session.isStreaming && session.queuedMessages?.length);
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
  setResourceSelection: (selection: ResourceSelection) => void;
  /** Create mode: the artifact kind this conversation authors towards, or
   *  null to leave it. */
  setCreateTarget: (createTarget: string | null) => void;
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
  deleteTurn: ConversationChanges["deleteQuestion"];
  /** Forget only this browser's unsent recovery copy; never mutate a server turn. */
  discardFailedSubmission: (messageId: number) => boolean;
  /** Re-send a user message under a new branch (sibling of the original).
   *  Uses the composer's current capability / refs — only the text is
   *  taken from ``newContent``. Re-runs the turn from the original's
   *  parent context. */
  editMessage: (messageId: number, newContent: string) => Promise<boolean>;
  retryFailedSubmission: (messageId: number) => Promise<boolean>;
  /** Drop the new wording that was not sent (``state.unsentEdit``). */
  forgetUnsentEdit?: () => void;
  /** Stop the answer of another version, so that a message can be sent below the one on screen.
   *  Undefined when nothing has to stop; false when it did not. */
  prepareSend?: () => Promise<boolean> | undefined;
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
  sessionStatuses: Record<string, RunningConversation>;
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
      supportsSubmissionReplacement: (...request) => supportsSubmissionReplacement(...request),
      uploadInlineFiles: (...request) => uploadInlineFiles(...request),
      updateSessionTitle: (...request) => updateSessionTitle(...request),
      deleteMessage: (...request) => deleteMessage(...request),
    },
    language: readStoredResponseLanguage,
    answerTimeoutMs: () => readStoredChatResponseTimeout() * 1000,
    problemText,
    onProblem: showProblem,
    onNotice(notice) {
      if (notice.code === "filesTaken") {
        releaseSentFiles(notice.sessionId, notice.files);
      } else if (notice.code === "conversationsChanged") {
        notifySessionsChanged();
      } else if (notice.code === "accountChanged") {
        writeStoredActiveSessionId(null);
      } else if (notice.code === "pageOutdated" && !reportPageRefused() && !outdatedNoticeShownRef.current) {
        // Only a refresh helps, so once is enough for the life of the page.
        outdatedNoticeShownRef.current = true;
        notify(i18n.t("This page has been updated. Please refresh."), {
          tone: "error",
          durationMs: 10_000,
        });
      }
    },
  }));
  const { reader, state: store, steps } = flow;
  const { dispatch } = flow.conversations;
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
  useEffect(() => flow.followAccount(), [flow]);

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
  useEffect(() => flow.ensureConversation(), [flow]);

  const derivedState = useMemo(
    () => describeOpenConversation(state, readStoredResponseLanguage), [state],
  );
  const sessionStatuses = useMemo(() => runningConversations(state.sessions), [state.sessions]);

  const operations = useMemo(() => ({
    setTools: (enabledTools: string[]) => flow.change({ enabledTools }),
    setCapability: (activeCapability: string | null) => flow.change({ activeCapability }),
    setKBs: (knowledgeBases: string[]) => flow.change({ knowledgeBases }),
    setLLMSelection: (llmSelection: LLMSelection | null) => flow.change({ llmSelection }),
    setMasteryPathId: (masteryPathId: string | null) => flow.change({ masteryPathId }),
    setMasterySessionMode: (masterySessionMode: string | null) =>
      flow.change({ masterySessionMode }),
    setPersonaSelection: (personaSelection: string) => flow.change({ personaSelection }),
    setResourceSelection: (resourceSelection: ResourceSelection) =>
      flow.change({ resourceSelection }),
    setCreateTarget: (createTarget: string | null) => flow.change({ createTarget }),
    sendMessage: flow.send,
    queueMessage: (content: string, send: QueuedMessage["send"], steerable: boolean) =>
      flow.add({ content, send, steerable }),
    withdrawQueuedMessage: flow.withdraw,
    acceptReturnedMessage: flow.acceptReturned,
    cancelStreamingTurn: flow.stop,
    submitUserReply: flow.reply,
    regenerateLastMessage: flow.regenerate,
    forgetUnsentEdit: flow.forgetEdit,
    prepareSend: flow.makeRoom,
    resendLastMessage: flow.retryFailed,
    deleteTurn: flow.deleteQuestion,
    discardFailedSubmission: flow.discardUnsent,
    retryFailedSubmission: flow.retryUnsent,
    editMessage: flow.edit,
    switchBranch: flow.showVersion,
    renameSessionTitle: flow.rename,
    newSession: flow.startConversation,
    configureSession: flow.configure,
    loadSession: reader.read,
    showCachedSession: reader.showCached,
    loadMessageTrace: steps.show,
    releaseMessageTrace: steps.hide,
  }), [flow, reader, steps]);

  // Memoize the context value so consumers don't re-render on every render of
  // this provider. Without this wrap, every stream-event-driven reducer
  // dispatch produced a fresh object identity, cascading a re-render through
  // every adapter consumer (chat page, composer, sidebar) on each
  // token. The operations never change; the only things that should change
  // identity are derivedState, returned, sessionStatuses, and sidebarRefreshToken.
  const value = useMemo<ChatContextValue>(
    () => ({
      ...operations,
      state: derivedState,
      returnedMessage: returned[state.selectedKey ?? ""] ?? null,
      selectedSessionId: derivedState.sessionId,
      sessionStatuses,
      sidebarRefreshToken: state.sidebarRefreshToken,
    }),
    [operations, derivedState, returned, sessionStatuses, state.selectedKey, state.sidebarRefreshToken],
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
