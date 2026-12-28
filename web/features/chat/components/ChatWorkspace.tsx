"use client";
// Modified by the Gradus project, 2026.

import { COMMAND_CONFIRMATION_FAILED } from "@/features/chat/transport/command-delivery";
import { Wordmark } from "@/components/layout/Wordmark";
import { CourseChip } from "@/features/ui-layout/tm/course/CourseChip";
import { CourseHeaderEntry } from "@/components/chat/home/CourseHeaderEntry";
import type { ComposerMode, GradusComposerOptions } from "@/features/ui-layout/tm/composer/ComposerControls";
import { useUiLayout } from "@/hooks/useUiLayout";
import { fetchWebSearchTool, type WebSearchTool } from "@/lib/web-search-tool";
import {
  useTeachingModelTurn,
  useTurnTools,
  useWebSearchChoice,
} from "@/features/ui-layout/tm/composer/useGradusTurn";
import { useLeaveCourse } from "@/features/ui-layout/tm/course/course-choices";
import { learningChatRequest, readerPageRoute } from "@/lib/learning-routes";
import { MASTERY_WORKSPACE_MODE } from "@/core/turn/workspace-mode";
import {
  learningDraftConfiguration,
  useLearningMode,
} from "@/features/chat/learning/useLearningMode";
import {
  LearningCelebration,
  LearningPanel,
  LearningTranscriptLead,
  LearningTranscriptTail,
  useLearningWaypoint,
} from "@/features/chat/learning/LearningSurfaces";
import {
  LearningRequestWatcher,
  learningRequestKey,
} from "@/features/chat/learning/LearningRequestWatcher";
import { ReplyActions } from "@/features/ui-layout/tm/chat/ReplyActions";

import { ResourceReuseContext, useResourceReusePolicy } from "@/components/chat/home/ResourceReuse";
import { onRecoveryPrincipalChange, pageAccountChanges } from "@/core/account/recovery-principal";
import { retainedKnowledgeBases } from "@/lib/resource-reuse";
import { isGrantedLibraryRef, knowledgeBaseRef } from "@/lib/knowledge-helpers";
import { moveWithinChat, navigateTask, scopedUrl } from "@/lib/workspace-scope";

import { useChatWorkspaces } from "@/hooks/useChatWorkspaces";
import { useComposerResources } from "@/hooks/useComposerResources";
import { useActiveWorkspaceId } from "@/hooks/useActiveWorkspaceId";
import dynamic from "next/dynamic";
import {
  type KeyboardEvent,
  Suspense,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import {
  clearOpeningChatSession,
  COMPOSER_OPEN_SLIDE_DURATION_MS,
  COMPOSER_SLIDE_EASING,
} from "@/lib/chat-opening";
import { useOpeningChatSession } from "@/hooks/useOpeningChatSession";
import { useSearchParams } from "next/navigation";
import { useFreshPage } from "@/features/chat/controllers/useFreshPage";
import { useChatRouteSession } from "@/features/chat/controllers/useChatRouteSession";

import {
  AlertCircle,
  ArrowDown,
  NotebookPen,
  PenLine,
  RotateCcw,
  Search,
  X,
} from "lucide-react";
import { useTranslation } from "react-i18next";
import type { SelectedHistorySession } from "@/components/chat/HistorySessionPicker";
import type { SelectedQuestionEntry } from "@/components/chat/QuestionBankPicker";
import ChatComposer from "@/components/chat/home/ChatComposer";
import {
  noComposeTab,
  type ComposeTabState,
} from "@/components/chat/home/ComposeTabContext";
import { ChatMessageList, type ChatMessageListHandle } from "@/features/chat/messages";
import { TurnNavigator } from "@/components/chat/home/TurnNavigator";
import { ChatFindBar } from "@/components/chat/home/ChatFindBar";
import { useChatFindShortcut } from "@/hooks/useChatFindShortcut";
import { useChatTurnJump } from "@/hooks/useChatTurnJump";
import SessionLoadingView from "@/components/chat/home/SessionLoadingView";
import {
  SESSION_LOAD_TIMEOUT_MS,
  shouldSurfaceLoadFailure,
} from "@/lib/session-load";
import { PageCustomizeButton } from "@/components/customization/PageCustomizeButton";
// Imported eagerly so the drawer shell is always mounted off-screen —
// clicking a chip becomes a single CSS class flip, no chunk fetch + double
// render. The heavy renderers inside still load lazily.
import FilePreviewDrawer from "@/components/chat/preview/FilePreviewDrawer";
import { buildSessionActivity } from "@/lib/session-activity";
import Tooltip from "@/shared/ui/Tooltip";
import { IconButton } from "@/shared/ui/IconButton";
import SessionViewerPanel, {
  type SessionViewerPanelHandle,
} from "@/components/chat/home/LazySessionViewerPanel";
import {
  QuizFollowupProvider,
  useQuizFollowupController,
} from "@/context/QuizFollowupContext";
import {
  GeogebraTabProvider,
  useGeogebraTabOpener,
} from "@/context/GeogebraTabContext";
import {
  ReaderTabProvider,
  useReaderTabOpener,
} from "@/context/ReaderTabContext";
import {
  CitationNavigation,
  clearSidebarReaderState,
  readSidebarReaderState,
} from "@/lib/reader";
import { Archive, PanelRight } from "lucide-react";
import ChatSessionMenu from "@/features/chat/components/ChatSessionMenu";
import HeaderActionButton from "@/features/chat/components/HeaderActionButton";
import { ChatLocation } from "@/features/chat/components/ChatLocation";
import { CrumbRename } from "@/components/layout/LocationCrumbs";
import { PageBarSlot, usePageBarOffers } from "@/components/layout/PageChrome";
import { useSessionOrganization } from "@/hooks/useSessionOrganization";
import { SHORTCUTS, matchesShortcut } from "@/lib/shortcuts";
import { sessionRoute } from "@/lib/mastery-session";
import {
  useChatStateAdapter,
  type MessageAttachment,
  type MessageRequestSnapshot,
} from "@/features/chat/ChatStateAdapter";
import { buildVisiblePath } from "@/core/turn/message-branches";
import { useAppShell } from "@/context/AppShellContext";

import type { PrefillInput, SendAsMessage } from "@/components/chat/home/ChatComposer";
import type { FilePreviewSource } from "@/components/chat/preview/previewerFor";
import type { StreamEvent } from "@/core/turn/protocol";
import { selectAttachmentProcessing } from "@/features/chat/selectors/attachment-processing";
import {
  ATTACHMENT_ERROR_MS,
  discardPending,
  fromMessageAttachment,
  hasAttachableFile,
  keptForNextMessage,
  pendingFile,
  type PendingAttachment,
  pendingPreviewUrl,
  refusedFilesMessage,
  toOutgoingAttachment,
} from "@/features/chat/controllers/pending-attachments";
import { useCurrentUrl } from "@/features/chat/controllers/use-uploads";
import { useAttachmentIntake } from "@/features/chat/controllers/useAttachmentIntake";
import { readChatLaunchIntent } from "@/lib/chat-launch-intent";
import { useAttachmentLimits } from "@/hooks/useAttachmentLimits";
import {
  hasPendingAskUser,
  hasPendingUserCard,
  REPLY_NOT_DELIVERED,
  REPLY_SENT_AS_NEW_MESSAGE,
} from "@/lib/ask-user-state";
import { notify } from "@/lib/notifications";
import { copyText } from "@/lib/clipboard";
import { useChatAutoScroll } from "@/hooks/useChatAutoScroll";
import { useContextBudget } from "@/hooks/useContextBudget";
import { useMeasuredHeight } from "@/hooks/useMeasuredHeight";
import { useSessionThreads } from "@/hooks/useSessionThreads";
import { useSetupSync } from "@/hooks/useSetupSync";
import { consumePendingPrompt } from "@/lib/pending-prompt";
import {
  deleteSession,
  updateSessionOrganization,
  type SessionDetail,
  type SessionSummary,
} from "@/lib/session-api";
import {
  buildResearchWSConfig,
  createEmptyResearchConfig,
  validateResearchConfig,
  type DeepResearchFormConfig,
  type OutlineItem,
} from "@/lib/research-types";
import { isKnowledgeBaseGone, listKnowledgeBases } from "@/features/knowledge/api/catalog";
import { getSubagentSettings } from "@/lib/subagents-api";
import { useLLMOptions } from "@/hooks/useLLMOptions";
import {
  getEnabledOptionalTools,
  invalidateEnabledOptionalToolsCache,
} from "@/lib/tools-settings";
import {
  ALL_TOOLS,
  getChatCapability,
  type ToolName,
} from "@/features/capabilities/presentation";
import { useCapabilityCatalog } from "@/features/capabilities/useCapabilityCatalog";
import { browserStorage } from "@/shared/storage";
import { downloadChatMarkdown } from "@/lib/chat-export";
import { buildChatOutline } from "@/lib/chat-outline";
import {
  addToWorkspaceDraft,
  currentWorkspaceDraftLocation,
} from "@/lib/workspace-drafts";
import { isPlaceholderSessionTitle } from "@/lib/session-title";
import { normalizeSelectedText, textFromDomSelection } from "@/lib/selection-text";
import { listPersonas } from "@/lib/personas-api";
import { personaLabel } from "@/lib/persona-display";
import {
  isQuoteAttachment,
  quoteAttachment,
} from "@/core/turn/quote-attachments";
import type { SideChatResponder } from "@/lib/side-chat";
import QueuedMessages from "@/features/chat/components/QueuedMessages";
import SelectionActions, {
  type SelectionAnchor,
} from "@/features/chat/components/SelectionActions";
import { shouldReturnToChatAfterResearch } from "@/core/turn/research";

// The Gradus layout's reference panels (one chunk, loaded with the page's
// first render in that layout; they stay mounted so a selection survives a close).
const HistoryReferencePanel = dynamic(
  () => import("@/features/ui-layout/tm/reference/ReferencePanels").then((module) => module.HistoryReferencePanel),
  { ssr: false },
);
const QuestionBankReferencePanel = dynamic(
  () => import("@/features/ui-layout/tm/reference/ReferencePanels").then((module) => module.QuestionBankReferencePanel),
  { ssr: false },
);
const HistorySessionPicker = dynamic(
  () => import("@/components/chat/HistorySessionPicker"),
  {
    ssr: false,
  },
);
const MyAgentsPicker = dynamic(
  () => import("@/components/chat/MyAgentsPicker"),
  {
    ssr: false,
  },
);
const QuestionBankPicker = dynamic(
  () => import("@/components/chat/QuestionBankPicker"),
  {
    ssr: false,
  },
);
// Activity-panel config card hosts the capability-specific form (Quiz /
// Research). Lazy-loaded so capabilities that
// don't need a form (Chat / Solve) don't ship the form JS.
const CapabilityConfigCard = dynamic(
  () => import("@/components/chat/home/CapabilityConfigCard"),
  {
    ssr: false,
  },
);
const ResearchConfigPanel = dynamic(
  () => import("@/components/research/ResearchConfigPanel"),
  {
    ssr: false,
  },
);

/* ------------------------------------------------------------------ */
/*  Type & data definitions                                           */
/* ------------------------------------------------------------------ */

interface KnowledgeBase {
  name: string;
  is_default?: boolean;
  metadata?: {
    /** Connected-source kind, e.g. "obsidian" | "subagent". */
    type?: string;
    /** Backend of a connected subagent: "claude_code" | "codex" | other supported agent kinds. */
    agent_kind?: string;
    rag_provider?: string;
  };
  statistics?: {
    rag_provider?: string;
  };
}

/* ------------------------------------------------------------------ */
/*  Helpers                                                           */
/* ------------------------------------------------------------------ */

/** Learning mode offers no action menu: its one loop is the tutor's. */
const NO_CAPABILITIES: ReturnType<typeof useCapabilityCatalog>["visibleCapabilities"] = [];

/* ------------------------------------------------------------------ */
/*  Chat page                                                         */
/* ------------------------------------------------------------------ */

/** The Gradus right panel's width until the learner drags it. */
const GRADUS_PANEL_WIDTH = 440;

export default function ChatWorkspace() {
  const { router, sessionId: sessionIdParam } = useChatRouteSession();
  const requestedWorkspaceId = useActiveWorkspaceId() || null;
  const { t } = useTranslation();
  const {
    capabilities,
    visibleCapabilities,
    isLoading: isCapabilityCatalogLoading,
    error: capabilityCatalogError,
  } = useCapabilityCatalog();
  const { setActiveSessionId, language: appLanguage } = useAppShell();

  const {
    state,
    setTools,
    setCapability,
    setKBs,
    setLLMSelection,
    setPersonaSelection,
    setMasteryPathId,
    setAnswerBy,
    setResourceSelection,
    setCreateTarget,
    sendMessage,
    queueMessage,
    withdrawQueuedMessage,
    prepareSend,
    forgetUnsentEdit,
    returnedMessage,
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
    newSession,
    loadSession,
    showCachedSession,
    loadMessageTrace,
    releaseMessageTrace,
    renameSessionTitle,
    configureSession,
    sessionStatuses,
  } = useChatStateAdapter();

  // Incremented whenever the active conversation resets so in-flight async
  // writebacks from a previous conversation cannot mutate the next one.
  const sessionGenerationRef = useRef(0);
  // Learning mode is the conversation's own: its workspace mode.
  const isLearning = state.workspaceMode === MASTERY_WORKSPACE_MODE;
  // What the URL asks a new conversation to be: `/chat?mode=learning…` opens
  // one in learning mode (on a course path, in a conversation type). Read
  // from the location at the first render, then kept by the watcher below.
  const learningRequestRef = useRef<ReturnType<typeof learningChatRequest> | undefined>(undefined);
  if (learningRequestRef.current === undefined) {
    learningRequestRef.current =
      typeof window === "undefined"
        ? null
        : learningChatRequest(new URLSearchParams(window.location.search));
  }
  const learningRequestKeyRef = useRef(learningRequestKey(learningRequestRef.current));
  /** A new conversation as the URL asks for it, in the requested workspace. */
  const draftConfiguration = useCallback(
    (workspaceId: string | null) => {
      const request = learningRequestRef.current;
      return {
        workspaceId,
        ...(request ? learningDraftConfiguration(request) : {}),
      };
    },
    [],
  );
  const resourceReuse = useResourceReusePolicy(state.sessionKey || "draft", state.messages[0]?.id);
  const [knowledgeBases, setKnowledgeBases] = useState<KnowledgeBase[]>([]);
  const [knowledgeBasesLoaded, setKnowledgeBasesLoaded] = useState(false);
  const availableKbNames = useMemo(
    () => new Set(knowledgeBases.map(knowledgeBaseRef)),
    [knowledgeBases],
  );
  // Sent-message reference chips show the readable KB name; the snapshot
  // stores the qualified ref, so the label is resolved through this map.
  const kbDisplayNames = useMemo(
    () => Object.fromEntries(knowledgeBases.map((kb) => [knowledgeBaseRef(kb), kb.name])),
    [knowledgeBases],
  );
  const [routeSearch, setRouteSearch] = useState<string>(() =>
    typeof window === "undefined" ? "" : window.location.search,
  );
  const handleRouteSearchChange = useCallback((search: string) => {
    setRouteSearch((prev) => (prev === search ? prev : search));
  }, []);
  // A connected agent to preselect once it loads, from `?agent=<name>` on the
  // URL. Captured on initial render and updated on client-side navigation
  // back to `/chat` — the URL is rewritten to `/chat/<sessionId>` as soon as
  // the new session is created, dropping the query.
  const pendingAgentRef = useRef<string | null | undefined>(undefined);
  if (pendingAgentRef.current === undefined) {
    pendingAgentRef.current = new URLSearchParams(routeSearch).get("agent");
  }
  // Which workspace's files this conversation shares. The list is shared with
  // the sidebar groups and the settings page through one hook, so a workspace
  // created or renamed elsewhere shows up here without a reload.
  const { workspaces } = useChatWorkspaces();
  // What the composer's skill / MCP pickers may offer, clipped to what this
  // conversation's workspace already allows.
  const resourceCatalog = useComposerResources(state.workspaceId, workspaces);
  const [draftTaskSelections, setDraftTaskSelections] = useState<Record<string, string[]>>({});
  const draftTaskIds = useMemo(
    () => draftTaskSelections[state.sessionKey] ?? [],
    [draftTaskSelections, state.sessionKey],
  );
  const appliedLaunchKeyRef = useRef<string | null>(null);
  const agentPreselectKeyRef = useRef<string | null>(null);
  const {
    options: llmOptions,
    activeDefault: activeLLMDefault,
    loading: llmOptionsLoading,
    error: llmOptionsError,
    refresh: refreshLLMOptions,
  } = useLLMOptions();
  // User-toggleable tools the user has enabled in /settings#tools. This is
  // the single source of truth for which optional tools the chat agent may
  // use; the chat composer no longer exposes a picker.
  const [userEnabledTools, setUserEnabledTools] = useState<string[] | null>(
    null,
  );
  // The Gradus layout (`tm`): course chip, Gradus composer, wordmark.
  const gradusLayout = useUiLayout() === "tm";
  // Whether web search can be switched on here (granted and configured).
  const [webSearchTool, setWebSearchTool] = useState<WebSearchTool | null>(null);
  useEffect(() => {
    if (!gradusLayout) return;
    let alive = true;
    fetchWebSearchTool()
      .then((tool) => {
        if (alive) setWebSearchTool(tool);
      })
      .catch(() => {
        if (alive) setWebSearchTool({ available: false, enabled: false });
      });
    return () => {
      alive = false;
    };
  }, [gradusLayout]);
  const [attachments, setAttachments] = useState<PendingAttachment[]>([]);
  // Whose words and files the composer holds. A new conversation keeps them when it gets its id;
  // any other change replaces both at once, so that neither is stored for the wrong one.
  const draftSessionId = sessionIdParam || state.sessionId || "";
  const draftAccount = useSyncExternalStore(onRecoveryPrincipalChange, pageAccountChanges, () => 0);
  const [draft, setDraft] = useState({
    number: 0, sessionId: draftSessionId, sessionKey: state.sessionKey, account: draftAccount,
  });
  if (
    draft.sessionId !== draftSessionId ||
    draft.sessionKey !== state.sessionKey ||
    draft.account !== draftAccount
  ) {
    const isNamed =
      !draft.sessionId &&
      draftSessionId === state.sessionId &&
      state.boundFromKey === draft.sessionKey;
    const isOther =
      draft.account !== draftAccount || (draft.sessionId !== draftSessionId && !isNamed);
    setDraft({
      number: draft.number + (isOther ? 1 : 0),
      sessionId: draftSessionId,
      sessionKey: state.sessionKey,
      account: draftAccount,
    });
    if (isOther) setAttachments([]);
  }
  const attachmentLimits = useAttachmentLimits();
  const [dragging, setDragging] = useState(false);
  const [attachmentError, setAttachmentError] = useState<string | null>(null);
  const [previewSource, setPreviewSource] = useState<FilePreviewSource | null>(
    null,
  );
  const previewUrl = useCurrentUrl(previewSource?.url);
  const shownPreview = useMemo(
    () => previewSource && { ...previewSource, url: previewUrl },
    [previewSource, previewUrl],
  );
  // Right-side panels — Activity (floating cards) and Viewer (full sidebar
  // with tabs for file previews + web pages). Each independently togglable
  // and persisted across reloads.
  //
  // We initialise both to `false` so the SSR-rendered HTML matches the
  // first client render exactly (no hydration mismatch). The persisted
  // preference is then applied in a post-mount effect below.
  // Single right-side panel: the Activity/Viewer. Its home view is the
  // session activity; files and web pages open as tabs alongside it.
  const [viewerPanelOpen, setViewerPanelOpen] = useState(false);
  // A passage selected in a reply, and where its actions float. The message
  // it came from rides along: it is what files a Little Tutor thread under
  // the message that prompted it.
  const [selectedPassage, setSelectedPassage] = useState<{
    text: string;
    anchor: SelectionAnchor;
    messageId: number | string | null;
  } | null>(null);
  useEffect(() => {
    if (typeof window === "undefined") return;
    if (browserStorage.readRaw("local", "dt:chat:viewer-panel") === "1") {
      setViewerPanelOpen(true);
    }
  }, []);
  const setViewerOpen = useCallback((next: boolean) => {
    if (!next) clearSidebarReaderState();
    setViewerPanelOpen(next);
    if (typeof window !== "undefined") {
      browserStorage.writeRaw(
        "local",
        "dt:chat:viewer-panel",
        next ? "1" : "0",
      );
    }
  }, []);
  /**
   * Force the panel open on its Activity home. Used by the send-gate when the
   * user tries to send while the active capability still needs its config
   * confirmed — the config card lives on the Activity home, so we open the
   * panel and switch to it. Also used by the capability-switch auto-open
   * effect below.
   */
  const viewerPanelRef = useRef<SessionViewerPanelHandle | null>(null);
  const openViewerPanel = useCallback(() => setViewerOpen(true), [setViewerOpen]);
  // The composer's writing surface lives in the sidebar as a tab. The
  // composer keeps the draft; these only open/close that tab.
  const [composeTab, setComposeTab] = useState<ComposeTabState>(noComposeTab);
  const [composeTabHost, setComposeTabHost] = useState<HTMLDivElement | null>(
    null,
  );
  const openComposeTab = useCallback(() => {
    setViewerOpen(true);
    viewerPanelRef.current?.openComposeTab();
  }, [setViewerOpen]);
  const closeComposeTab = useCallback(() => {
    viewerPanelRef.current?.closeComposeTab();
  }, []);
  /** Closing the sidebar returns the draft to the inline composer. */
  const closeViewerPanel = useCallback(() => {
    // Unconditional: an Expand still queued behind the lazy panel must not
    // leave a Compose tab in a sidebar the user just closed.
    viewerPanelRef.current?.closeComposeTab();
    setViewerOpen(false);
  }, [setViewerOpen]);
  /** The top bar's panel button and every in-panel close share one path, so
   *  a Compose tab always hands its draft back and never outlives the panel. */
  const toggleViewerPanel = useCallback(() => {
    if (viewerPanelOpen) {
      closeViewerPanel();
      return;
    }
    setViewerOpen(true);
  }, [closeViewerPanel, setViewerOpen, viewerPanelOpen]);
  const ensureActivityPanelOpen = useCallback(() => {
    setViewerOpen(true);
    viewerPanelRef.current?.focusActivityHome();
  }, [setViewerOpen]);
  // A refresh keeps the side-panel reader's book/page/cited state in the URL.
  // Phones do not have a side panel for reading, so the same link continues
  // into the full-screen reader at the cited page.
  const readerRestoreChecked = useRef(false);
  useEffect(() => {
    if (readerRestoreChecked.current) return;
    readerRestoreChecked.current = true;
    const restored = readSidebarReaderState();
    if (!restored) return;
    const phone =
      typeof window !== "undefined" &&
      window.matchMedia("(max-width: 767px)").matches;
    if (phone) {
      window.location.assign(
        readerPageRoute(
          restored.bookId,
          restored.citedPageId || restored.pageId,
          { source: restored.source },
        ),
      );
      return;
    }
    setViewerOpen(true);
  }, [setViewerOpen]);
  const attachmentErrorTimer = useRef<ReturnType<typeof setTimeout> | null>(
    null,
  );
  const [capMenuOpen, setCapMenuOpen] = useState(false);
  const [researchConfig, setResearchConfig] = useState<DeepResearchFormConfig>(
    createEmptyResearchConfig(),
  );
  // Capability-config confirmation gate.
  //
  // For capabilities that need explicit configuration (Quiz, Research),
  // the user must click *Confirm* in the right-side Activity
  // panel before sending. Any subsequent edit to the underlying config
  // invalidates the confirmation, so the user re-confirms once they've
  // adjusted settings. Capability switches also reset this flag.
  const [capabilityConfigConfirmed, setCapabilityConfigConfirmed] =
    useState(false);
  // Per-session persistence of the capability-config form. The form lives
  // in local React state, so anything that remounts the page (browser
  // back/forward to /chat/<id>, URL-driven session swap, etc.) would
  // otherwise wipe a confirmed-and-already-sent setup back to defaults.
  // Storing the form by sessionId in localStorage keeps the selections —
  // and the Confirmed badge — stable for the rest of the session.
  const capabilityConfigStorageKey = useMemo(() => {
    const sid = state.sessionId || sessionIdParam || "";
    return sid ? `dt:chat:capability-config:${sid}` : null;
  }, [state.sessionId, sessionIdParam]);
  const lastHydratedConfigKeyRef = useRef<string | null>(null);
  const [syncedCapabilityConfigKey, setSyncedCapabilityConfigKey] = useState<
    string | null
  >(null);
  // Hydrate the form configs on first encounter of each session id, so
  // the user's prior selections come back when they return to a session.
  // Also reset when switching to another session or back to `/chat`, while
  // preserving an already-confirmed draft when `/chat` receives its first
  // server-assigned `state.sessionId`.
  useEffect(() => {
    if (typeof window === "undefined") return;
    if (!capabilityConfigStorageKey) {
      if (lastHydratedConfigKeyRef.current !== null) {
        lastHydratedConfigKeyRef.current = null;
        setSyncedCapabilityConfigKey(null);
        setResearchConfig(createEmptyResearchConfig());
        setCapabilityConfigConfirmed(false);
      }
      return;
    }
    if (lastHydratedConfigKeyRef.current === capabilityConfigStorageKey) return;
    const isDraftPromotion =
      lastHydratedConfigKeyRef.current === null &&
      !sessionIdParam &&
      Boolean(state.sessionId);
    lastHydratedConfigKeyRef.current = capabilityConfigStorageKey;
    if (isDraftPromotion) {
      setSyncedCapabilityConfigKey(capabilityConfigStorageKey);
      return;
    }
    const raw = browserStorage.readRaw("local", capabilityConfigStorageKey);
    if (raw) {
      try {
        const parsed = JSON.parse(raw) as {
          researchConfig?: DeepResearchFormConfig;
          capabilityConfigConfirmed?: boolean;
        };
        setResearchConfig(
          parsed.researchConfig ?? createEmptyResearchConfig(),
        );
        setCapabilityConfigConfirmed(
          typeof parsed.capabilityConfigConfirmed === "boolean"
            ? parsed.capabilityConfigConfirmed
            : false,
        );
      } catch {
        /* corrupted entry — reset to defaults */
        setResearchConfig(createEmptyResearchConfig());
        setCapabilityConfigConfirmed(false);
      }
    } else {
      setResearchConfig(createEmptyResearchConfig());
      setCapabilityConfigConfirmed(false);
    }
    setSyncedCapabilityConfigKey(capabilityConfigStorageKey);
  }, [capabilityConfigStorageKey, sessionIdParam, state.sessionId]);
  // Persist on every change once the current session's config has been
  // hydrated/reset, so a session switch never writes the previous session's
  // stale state into the next session's localStorage key.
  useEffect(() => {
    if (typeof window === "undefined") return;
    if (
      !capabilityConfigStorageKey ||
      syncedCapabilityConfigKey !== capabilityConfigStorageKey
    ) {
      return;
    }
    browserStorage.writeRaw(
      "local",
      capabilityConfigStorageKey,
      JSON.stringify({
        researchConfig,
        capabilityConfigConfirmed,
      }),
    );
  }, [
    capabilityConfigStorageKey,
    syncedCapabilityConfigKey,
    researchConfig,
    capabilityConfigConfirmed,
  ]);
  const [showHistoryPicker, setShowHistoryPicker] = useState(false);
  const [showAgentsPicker, setShowAgentsPicker] = useState(false);
  const [showQuestionBankPicker, setShowQuestionBankPicker] = useState(false);
  // Session persona selector (toolbar chip / `/persona` / @space entry all
  // open the same dropdown). The selection itself lives in the unified chat
  // context (state.personaSelection) so it follows the session.
  const [personaSelectorOpen, setPersonaSelectorOpen] = useState(false);
  const [spaceMenuOpen, setSpaceMenuOpen] = useState(false);
  const [selectedHistorySessions, setSelectedHistorySessions] = useState<
    SelectedHistorySession[]
  >([]);
  // Imported-agent conversation references. Same shape as history sessions —
  // they fold into the same history_references payload (see below), so the
  // backend treats them identically; the separate state only keeps the
  // composer's "My Agents" group distinct from "Chat History".
  const [selectedAgentSessions, setSelectedAgentSessions] = useState<
    SelectedHistorySession[]
  >([]);
  const [selectedQuestionEntries, setSelectedQuestionEntries] = useState<
    SelectedQuestionEntry[]
  >([]);
  const dragCounter = useRef(0);
  const capMenuRef = useRef<HTMLDivElement>(null);
  const capBtnRef = useRef<HTMLButtonElement>(null);
  const spaceMenuRef = useRef<HTMLDivElement>(null);
  const spaceBtnRef = useRef<HTMLButtonElement>(null);
  const initialLoadRef = useRef(false);
  // Session-loading overlay: shown while navigating from chat-history →
  // session detail. Holds an AbortController so the user can cancel.
  // Opened on a conversation the chat state does not hold yet, the first
  // frame is already "loading": never the previous conversation, nor the
  // empty page, for a moment before the load starts.
  const [sessionLoading, setSessionLoading] = useState(
    () => Boolean(sessionIdParam && sessionIdParam !== state.sessionId),
  );
  const openingSessionId = useOpeningChatSession();
  const prevSessionIdParam = useRef(sessionIdParam);
  // Also treat an in-flight navigation from a click handler (before Next.js
  // updates route params) or the first render of a route-level transition to
  // a different sessionId as loading so /chat -> /chat/[id] switches layout
  // on the very next frame without flashing the hero view.
  const effectiveSessionLoading =
    sessionLoading ||
    Boolean(openingSessionId && openingSessionId !== state.sessionId) ||
    Boolean(
      sessionIdParam &&
        sessionIdParam !== prevSessionIdParam.current &&
        sessionIdParam !== state.sessionId,
    );
  useEffect(() => {
    clearOpeningChatSession(sessionIdParam ?? null);
  }, [sessionIdParam]);
  useEffect(() => () => clearOpeningChatSession(), []);
  // The Gradus web search switch (in the ＋ menu): on for a new chat, kept
  // per conversation.
  // Learning mode has no web search switch.
  const webSearch = useWebSearchChoice({
    available: gradusLayout && !isLearning && Boolean(webSearchTool?.available),
    loading: sessionLoading,
  });
  // A turn learning mode sends for the learner (a hand-off's opening).
  const submitLearningTurn = useCallback(
    (content: string) => {
      if (!content.trim() || state.isStreaming) return false;
      sendMessage(content);
      return true;
    },
    [sendMessage, state.isStreaming],
  );
  const learning = useLearningMode({
    routeSessionId: sessionIdParam,
    sessionLoading,
    submit: submitLearningTurn,
  });
  const learningWaypoint = useLearningWaypoint(learning);
  // Learning mode's model is the teaching pipeline's: no
  // `llm_selection` of its own.
  useTeachingModelTurn(gradusLayout && isLearning);
  // A load that ended without a session: terminal, and retryable. Kept
  // separate from `sessionLoading` so the overlay can tell "still
  // arriving" apart from "never arrived".
  const [sessionLoadFailed, setSessionLoadFailed] = useState(false);
  const loadAbortRef = useRef<AbortController | null>(null);
  // Bridge ref: ``ChatComposer`` writes a prefill function into this on
  // mount; ``ChatMessageList`` reads it via ``handlePrefillComposer`` so an
  // ``AskUserOptions`` chip click can drop text into the composer textarea.
  const prefillInputRef = useRef<PrefillInput | null>(null);
  const sendAsMessageRef = useRef<SendAsMessage | null>(null);
  const focusComposerRef = useRef<(() => void) | null>(null);
  const handlePrefillComposer = useCallback((text: string) => {
    prefillInputRef.current?.(text);
  }, []);

  // A message handed over by another page (Settings' "set up with DeepTutor"
  // button). Prefilled rather than sent: the user reads what will be asked and
  // presses enter themselves. Consumed once, so a refresh does not retype it.
  //
  // Retried on a short bounded schedule rather than fired once: the composer
  // installs its prefill bridge from its own effect, and it is not mounted at
  // all while a session is still loading. A single attempt would land on a null
  // ref and drop the message silently — the user arrives from Settings at an
  // empty box with no idea the button did anything.
  useEffect(() => {
    const pending = consumePendingPrompt();
    if (!pending) return;
    let attempts = 0;
    let timer: ReturnType<typeof setTimeout>;
    const attempt = () => {
      if (prefillInputRef.current) {
        handlePrefillComposer(pending);
        return;
      }
      if (attempts++ >= 20) return; // ~2s, then give up quietly
      timer = setTimeout(attempt, 100);
    };
    timer = setTimeout(attempt, 0);
    return () => clearTimeout(timer);
  }, [handlePrefillComposer]);

  // A clickable node inside an inlined visualization SVG (data-prompt) — and the
  // html widget's sendPrompt bridge — dispatch this window event; mirror it into
  // the composer as a prefilled follow-up (user confirms before sending).
  useEffect(() => {
    const onVizPrompt = (e: Event) => {
      const text = (e as CustomEvent<string>).detail;
      if (typeof text === "string" && text) handlePrefillComposer(text);
    };
    window.addEventListener("dt:visualize-prompt", onVizPrompt);
    return () => window.removeEventListener("dt:visualize-prompt", onVizPrompt);
  }, [handlePrefillComposer]);

  const activeCap = useMemo(
    () =>
      capabilities.find(
        (capability) => capability.value === (state.activeCapability || ""),
      ) ?? getChatCapability(state.activeCapability),
    [capabilities, state.activeCapability],
  );
  // Saved conversations can outlive the capability that created them. Once
  // the catalog is available, resume those conversations with ordinary chat.
  useEffect(() => {
    if (
      !sessionIdParam ||
      state.sessionId !== sessionIdParam ||
      state.isStreaming ||
      isCapabilityCatalogLoading ||
      capabilityCatalogError ||
      !state.activeCapability ||
      // Learning mode's tutor loop is the conversation's, not a menu choice.
      state.workspaceMode === MASTERY_WORKSPACE_MODE
    ) return;
    if (!capabilities.some((capability) => capability.value === state.activeCapability)) {
      setCapability(null);
    }
  }, [
    capabilities,
    capabilityCatalogError,
    isCapabilityCatalogLoading,
    sessionIdParam,
    setCapability,
    state.activeCapability,
    state.isStreaming,
    state.sessionId,
    state.workspaceMode,
  ]);
  const isResearchMode = activeCap.value === "deep_research";
  const capabilityNeedsConfig = isResearchMode;
  const returnedResearchTurnRef = useRef<string | null>(null);

  // Deep Research is a one-shot workflow: once its confirmed-outline turn
  // reaches a terminal event, ordinary composer messages should discuss the
  // report in chat context. Keeping the mode selected caused follow-ups such
  // as "why did this stop?" to become brand-new research outlines. The Retry
  // button still submits the preserved outline explicitly as deep_research.
  useEffect(() => {
    if (state.isStreaming || state.activeCapability !== "deep_research") return;
    const latestAssistant = [...state.messages]
      .reverse()
      .find((message) => message.role === "assistant");
    if (
      !latestAssistant ||
      !shouldReturnToChatAfterResearch(latestAssistant.events)
    ) {
      return;
    }
    const terminal = [...(latestAssistant.events ?? [])]
      .reverse()
      .find((event) => event.type === "done");
    const turnKey = String(terminal?.turn_id || latestAssistant.id || "");
    if (!turnKey || returnedResearchTurnRef.current === turnKey) return;
    returnedResearchTurnRef.current = turnKey;
    setCapability(null);
    setCapabilityConfigConfirmed(false);
  }, [
    setCapability,
    state.activeCapability,
    state.isStreaming,
    state.messages,
  ]);

  // Edit-invalidates-confirm wrappers — flipping any field after the user
  // hit *Confirm* should restore the gate so they re-confirm intentionally.
  // `useCallback` keeps identities stable so the memoized ChatComposer /
  // CapabilityConfigCard don't churn on every keystroke.
  const handleChangeResearchConfig = useCallback(
    (next: DeepResearchFormConfig) => {
      setResearchConfig(next);
      setCapabilityConfigConfirmed(false);
    },
    [],
  );
  const handleConfirmCapabilityConfig = useCallback(() => {
    setCapabilityConfigConfirmed(true);
  }, []);

  /**
   * Auto-open the right-side Activity panel when the user switches into a
   * capability that requires manual configuration (Quiz / Research). We only
   * fire on the transition from "doesn't
   * need config" → "needs config" so we don't fight the user if they
   * close the panel themselves while still in a config-needing mode.
   *
   * Tracking via a ref (instead of deps) avoids re-firing whenever the
   * panel toggles — the open-state flip should be one-shot per cap
   * transition.
   */
  const lastCapabilityNeedsConfigRef = useRef(capabilityNeedsConfig);
  useEffect(() => {
    const prev = lastCapabilityNeedsConfigRef.current;
    lastCapabilityNeedsConfigRef.current = capabilityNeedsConfig;
    if (!prev && capabilityNeedsConfig) {
      ensureActivityPanelOpen();
    }
  }, [capabilityNeedsConfig, ensureActivityPanelOpen]);
  // Adopt UI preferences the assistant changed mid-conversation: the browser
  // otherwise keeps serving its own cached language/theme and the user is told
  // "done" while nothing visibly changes.
  useSetupSync(state.messages);
  const hasMessages = state.messages.length > 0;
  /** Cmd/Ctrl+F, the header button, and Escape share one transient state. */
  const {
    rootRef: chatFocusRootRef,
    findOpen,
    openFind,
    closeFind,
    focusRequest: findFocusRequest,
  } = useChatFindShortcut(hasMessages);
  // A generation's start and end are announced once each; an existing
  // conversation that is merely opened has nothing to say. The transcript
  // itself is `aria-busy` while the reply streams (WCAG 4.1.3).
  const [replyAnnouncement, setReplyAnnouncement] = useState("");
  const wasStreamingRef = useRef(false);
  useEffect(() => {
    if (state.isStreaming) {
      wasStreamingRef.current = true;
      setReplyAnnouncement(t("Generating…"));
    } else if (wasStreamingRef.current) {
      wasStreamingRef.current = false;
      const key = state.lastTurnOutcome === "interrupted"
        ? "shell.chat.replyInterrupted"
        : state.lastTurnOutcome === "failed"
          ? "shell.chat.replyFailed"
          : state.lastTurnOutcome === "stopped"
            ? "shell.chat.replyStopped"
            : "shell.chat.replyDone";
      setReplyAnnouncement(t(key));
    }
  }, [state.isStreaming, state.lastTurnOutcome, t]);
  // Gradus composer: the mode is the conversation's. A
  // conversation not yet started switches in place — same page, same header
  // and composer, no navigation; a started one keeps its mode.
  const canChangeMode = !hasMessages && !state.sessionId && !state.isStreaming;
  const { enter: enterLearning, leave: leaveLearning } = learning;
  const changeComposerMode = useCallback(
    (mode: ComposerMode) => {
      if (mode === "learning") {
        enterLearning();
        // The tutor takes no persona yet; the chip says why.
        setPersonaSelection("");
      } else leaveLearning();
    },
    [enterLearning, leaveLearning, setPersonaSelection],
  );
  // Out of its course, the conversation's next turn must not carry the
  // course's path again (the server cleared it).
  const leaveCourse = useLeaveCourse();
  // Persona: the conversation's own, from the next turn on. Changed
  // mid-conversation, a line above the composer says so until the next send.
  const [personaNote, setPersonaNote] = useState<{ name: string; at: number } | null>(null);
  const messageCount = state.messages.length;
  const choosePersona = useCallback(
    (persona: string) => {
      setPersonaSelection(persona);
      if (messageCount === 0) {
        setPersonaNote(null);
        return;
      }
      if (!persona) {
        // "" means the default voice; the note names it on its own.
        setPersonaNote({ name: "", at: messageCount });
        return;
      }
      // The stored value is an id the UI never shows: resolve the name the
      // persona is called by from the (client-cached) persona list.
      const generation = sessionGenerationRef.current;
      void listPersonas()
        .then((list) => {
          if (sessionGenerationRef.current !== generation) return;
          const chosen = list.find((item) => item.name === persona);
          setPersonaNote({
            name: chosen ? personaLabel(t, chosen) : "",
            at: messageCount,
          });
        })
        .catch(() => {
          if (sessionGenerationRef.current !== generation) return;
          setPersonaNote({ name: "", at: messageCount });
        });
    },
    [messageCount, setPersonaSelection, t],
  );
  // The persona chip is shown in learning mode, greyed with its reason, until
  // the tutor takes personas.
  const learningPersonaReason = t("shell.persona.learningReason");
  const gradusComposer = useMemo<GradusComposerOptions>(
    () => ({
      mode: isLearning ? "learning" : "normal",
      onModeChange: canChangeMode ? changeComposerMode : undefined,
      webSearch: webSearch.on === null ? null : { on: webSearch.on, onChange: webSearch.setOn },
      persona: isLearning
        ? { value: "", disabledReason: learningPersonaReason }
        : { value: state.personaSelection || "", onChange: choosePersona },
    }),
    [
      canChangeMode,
      changeComposerMode,
      choosePersona,
      isLearning,
      learningPersonaReason,
      state.personaSelection,
      webSearch.on,
      webSearch.setOn,
    ],
  );
  const attachmentProcessing = useMemo(
    () => selectAttachmentProcessing(state.messages, state.isStreaming, state.sessionId),
    [state.isStreaming, state.messages, state.sessionId],
  );
  // Learning mode names where the tutor is.
  const composerPlaceholder = isLearning
    ? learningWaypoint
      ? t("Ask your tutor about “{{waypoint}}”…", { waypoint: learningWaypoint.name })
      : t("Ask your tutor anything…")
    : undefined;
  // A line another page wrote for learning mode (the board's "tutor me on…"),
  // typed into the composer once it is there.
  const { pendingPrompt: learningPendingPrompt, takePendingPrompt } = learning;
  useEffect(() => {
    if (!learningPendingPrompt || !prefillInputRef.current) return;
    prefillInputRef.current(learningPendingPrompt);
    takePendingPrompt();
  }, [learningPendingPrompt, sessionLoading, takePendingPrompt]);
  // Time-of-day greeting: seeded once on mount from the user's local clock so
  // the heading stays stable while they're on the page. State (not useMemo)
  // because the random pick would otherwise mismatch SSR ↔ client hydration.
  const pickWelcomeGreeting = useCallback(() => {
    const hour = new Date().getHours();
    let bucket: string[];
    if (hour >= 5 && hour < 12) {
      bucket = [
        "Good morning.",
        "Morning — let's learn something.",
        "What would you like to learn?",
      ];
    } else if (hour >= 12 && hour < 17) {
      bucket = [
        "Good afternoon.",
        "Afternoon — what's on your mind?",
        "What would you like to learn?",
      ];
    } else if (hour >= 17 && hour < 22) {
      bucket = [
        "Good evening.",
        "Evening — what shall we explore?",
        "What would you like to learn?",
      ];
    } else {
      bucket = [
        "It's late today.",
        "Burning the midnight oil?",
        "What would you like to learn?",
      ];
    }
    return bucket[Math.floor(Math.random() * bucket.length)];
  }, []);
  const [welcomeGreeting, setWelcomeGreeting] = useState<string>(
    "What would you like to learn?",
  );
  useEffect(() => {
    setWelcomeGreeting(pickWelcomeGreeting());
  }, [pickWelcomeGreeting]);
  const firstUserTitle = useMemo(
    () =>
      state.messages
        .find((msg) => msg.role === "user")
        ?.content.trim()
        .replace(/\s+/g, " ")
        .slice(0, 80) || "",
    [state.messages],
  );
  const persistedSessionTitle = state.sessionTitle.trim();
  const displaySessionTitle = isPlaceholderSessionTitle(persistedSessionTitle)
    ? firstUserTitle || t("New chat")
    : persistedSessionTitle;
  const canRenameSession = Boolean(state.sessionId);
  const titleInputRef = useRef<HTMLInputElement | null>(null);
  const skipTitleCommitRef = useRef(false);
  const [sessionTitleDraft, setSessionTitleDraft] =
    useState(displaySessionTitle);
  const [sessionTitleEditing, setSessionTitleEditing] = useState(false);
  // In the page bar the title is the conversation crumb (it switches); in
  // place it is the old click-to-rename heading.
  const titleInBar = usePageBarOffers("instance");
  const [sessionTitleSaving, setSessionTitleSaving] = useState(false);
  const [sessionTitleError, setSessionTitleError] = useState<string | null>(
    null,
  );
  useEffect(() => {
    if (sessionTitleEditing) return;
    setSessionTitleDraft(displaySessionTitle);
  }, [displaySessionTitle, sessionTitleEditing]);
  useEffect(() => {
    if (!sessionTitleEditing) return;
    window.requestAnimationFrame(() => {
      titleInputRef.current?.focus();
      titleInputRef.current?.select();
    });
  }, [sessionTitleEditing]);
  const startSessionTitleEdit = useCallback(() => {
    if (!canRenameSession) return;
    skipTitleCommitRef.current = false;
    setSessionTitleError(null);
    setSessionTitleDraft(displaySessionTitle);
    setSessionTitleEditing(true);
  }, [canRenameSession, displaySessionTitle]);

  // The header's "⋯" acts on the open conversation the way its sidebar row
  // does; both read and write the same organization and hear each other
  // through the session-change event.
  const sessionStoreId = state.workspaceId ?? "";
  const { row: sessionOrganization, apply: applySessionOrganization } =
    useSessionOrganization(state.sessionId, sessionStoreId);
  const sessionArchived = Boolean(sessionOrganization?.preferences?.archived);
  const restoreArchivedSession = useCallback(() => {
    const sid = state.sessionId;
    if (!sid) return;
    void updateSessionOrganization(sid, { archived: false }, sessionStoreId)
      .then(applySessionOrganization)
      .catch(() => notify(t("Couldn't update this chat"), { tone: "error" }));
  }, [applySessionOrganization, sessionStoreId, state.sessionId, t]);
  const handleSessionMoved = useCallback(
    (row: SessionDetail) => {
      const destination = row.preferences?.workspace_id || null;
      applySessionOrganization({ ...row, content_workspace_id: destination || "" });
      configureSession({ workspaceId: destination }, state.sessionKey);
      navigateTask(
        sessionRoute({
          ...row,
          message_count: row.messages?.length ?? 0,
          last_message: "",
          content_workspace_id: destination || "",
        }),
        router.push,
      );
    },
    [applySessionOrganization, configureSession, router, state.sessionKey],
  );
  const startNewChat = useCallback(() => {
    newSession({ workspaceId: state.workspaceId });
    navigateTask("/chat", router.push);
  }, [newSession, router, state.workspaceId]);
  const handleSessionDeleted = useCallback(() => {
    cancelStreamingTurn();
    newSession({ workspaceId: state.workspaceId });
    navigateTask("/chat", router.push);
  }, [cancelStreamingTurn, newSession, router, state.workspaceId]);

  // What a side chat opened from the viewer is about: this
  // conversation up to the tip of the branch on screen. Optimistic rows have
  // negative ids and are not on the server yet, so the tip is the last
  // persisted one; none yet means nothing to talk about.
  const viewerConversation = useMemo(() => {
    if (!state.sessionId) return null;
    for (let index = state.messages.length - 1; index >= 0; index -= 1) {
      const id = state.messages[index]?.id;
      if (typeof id === "number" && id > 0) {
        return { title: displaySessionTitle, leafMessageId: id, language: state.language };
      }
    }
    return null;
  }, [displaySessionTitle, state.language, state.messages, state.sessionId]);

  useEffect(() => {
    const onKey = (event: globalThis.KeyboardEvent) => {
      if (!matchesShortcut(event, SHORTCUTS.sideChat)) return;
      event.preventDefault();
      viewerPanelRef.current?.openSideChatTab();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  // Little Tutor threads filed under this conversation's messages. The hook
  // refreshes on session-list changes, so a thread's first turn shows up under
  // its message without a reload.
  const { threads, byMessageId: threadsByMessageId } = useSessionThreads(
    state.sessionId,
    state.workspaceId,
  );

  const openMessageThread = useCallback((thread: SessionSummary) => {
    viewerPanelRef.current?.openSideChatThread(thread);
  }, []);

  const deleteMessageThread = useCallback(
    async (thread: SessionSummary) => {
      try {
        await deleteSession(thread.session_id, state.workspaceId || undefined);
        viewerPanelRef.current?.closeSideChatThread(thread.session_id);
      } catch (error) {
        notify(
          error instanceof Error
            ? error.message
            : t("The tutor thread could not be deleted."),
          { tone: "error" },
        );
        throw error;
      }
    },
    [state.workspaceId, t],
  );

  /** Remove a thread from this message without deleting the conversation. */
  const detachMessageThread = useCallback(
    async (thread: SessionSummary) => {
      try {
        await updateSessionOrganization(
          thread.session_id,
          { tutor_source_message_id: null },
          state.workspaceId || undefined,
        );
        // The tab showing this thread may still hold the old anchor; left
        // alone, its next send would file the thread back under the message
        // the learner just detached. A tab already moved by a newer selection
        // keeps that anchor.
        viewerPanelRef.current?.clearSideChatSource(
          thread.session_id,
          thread.preferences?.tutor_source_message_id ?? null,
        );
      } catch (error) {
        notify(
          error instanceof Error
            ? error.message
            : t("The tutor thread could not be detached."),
          { tone: "error" },
        );
        throw error;
      }
    },
    [state.workspaceId, t],
  );
  /** Delete a turn and release any side-chat tab the server detached from it. */
  const handleDeleteTurn = useCallback(
    async (messageId: number) => {
      const { detachedThreadIds, deletedMessageIds } = await deleteTurn(messageId);
      for (const threadSessionId of detachedThreadIds) {
        // A turn delete removes a user row and its assistant row. Only forget
        // a tab still filed under one of those rows: a learner may already
        // have selected a newer passage, and that pending anchor must survive.
        for (const deletedMessageId of deletedMessageIds) {
          viewerPanelRef.current?.clearSideChatSource(
            threadSessionId,
            deletedMessageId,
          );
        }
      }
    },
    [deleteTurn],
  );

  const cancelSessionTitleEdit = useCallback(() => {
    skipTitleCommitRef.current = true;
    setSessionTitleDraft(displaySessionTitle);
    setSessionTitleError(null);
    setSessionTitleEditing(false);
  }, [displaySessionTitle]);
  const commitSessionTitleEdit = useCallback(async () => {
    if (skipTitleCommitRef.current) {
      skipTitleCommitRef.current = false;
      return;
    }
    const next = sessionTitleDraft.trim();
    if (!next) {
      setSessionTitleDraft(displaySessionTitle);
      setSessionTitleEditing(false);
      return;
    }
    if (!canRenameSession || next === persistedSessionTitle) {
      setSessionTitleDraft(next || displaySessionTitle);
      setSessionTitleEditing(false);
      return;
    }
    const generation = sessionGenerationRef.current;
    setSessionTitleSaving(true);
    setSessionTitleError(null);
    try {
      await renameSessionTitle(next);
      if (sessionGenerationRef.current !== generation) return;
      setSessionTitleEditing(false);
    } catch (error) {
      if (sessionGenerationRef.current !== generation) return;
      console.error("Failed to rename session:", error);
      setSessionTitleError(t("Rename failed"));
      titleInputRef.current?.focus();
    } finally {
      if (sessionGenerationRef.current === generation) {
        setSessionTitleSaving(false);
      }
    }
  }, [
    canRenameSession,
    displaySessionTitle,
    persistedSessionTitle,
    renameSessionTitle,
    sessionTitleDraft,
    t,
  ]);
  const handleSessionTitleKeyDown = useCallback(
    (event: KeyboardEvent<HTMLInputElement>) => {
      if (event.key === "Enter") {
        event.preventDefault();
        void commitSessionTitleEdit();
      } else if (event.key === "Escape") {
        event.preventDefault();
        cancelSessionTitleEdit();
      }
    },
    [cancelSessionTitleEdit, commitSessionTitleEdit],
  );
  const { ref: composerRef, height: composerHeight } =
    useMeasuredHeight<HTMLDivElement>();
  const centeredComposerTopRef = useRef<number | null>(null);
  const prevCenteredLayoutRef = useRef(false);
  const composerFlipAnimRef = useRef<Animation | null>(null);
  const isPinnedOrLoading = effectiveSessionLoading || sessionLoadFailed;
  const isBottomComposerLayout = hasMessages || isPinnedOrLoading;

  useEffect(() => {
    if (isBottomComposerLayout) return;
    const updateTop = () => {
      const el = composerRef.current;
      if (el) centeredComposerTopRef.current = el.getBoundingClientRect().top;
    };
    window.addEventListener("resize", updateTop, { passive: true });
    return () => window.removeEventListener("resize", updateTop);
  }, [composerRef, isBottomComposerLayout]);

  useLayoutEffect(() => {
    const el = composerRef.current;
    const isCenteredLayout = !isBottomComposerLayout;
    const wasCenteredLayout = prevCenteredLayoutRef.current;
    prevCenteredLayoutRef.current = isCenteredLayout;

    if (!el) {
      if (isCenteredLayout) centeredComposerTopRef.current = null;
      return;
    }

    if (isCenteredLayout) {
      composerFlipAnimRef.current?.cancel();
      composerFlipAnimRef.current = null;
      centeredComposerTopRef.current = el.getBoundingClientRect().top;
      return;
    }

    if (wasCenteredLayout && isPinnedOrLoading && !hasMessages) {
      const beforeTop = centeredComposerTopRef.current;
      centeredComposerTopRef.current = null;
      const afterTop = el.getBoundingClientRect().top;
      const deltaY = beforeTop !== null ? beforeTop - afterTop : 0;
      const reducedMotion =
        typeof window !== "undefined" &&
        typeof window.matchMedia === "function" &&
        window.matchMedia("(prefers-reduced-motion: reduce)").matches;

      if (!reducedMotion && Math.abs(deltaY) > 1 && typeof el.animate === "function") {
        composerFlipAnimRef.current?.cancel();
        const anim = el.animate(
          [
            { transform: `translateY(${deltaY}px)` },
            { transform: "translateY(0px)" },
          ],
          {
            duration: COMPOSER_OPEN_SLIDE_DURATION_MS,
            easing: COMPOSER_SLIDE_EASING,
          },
        );
        composerFlipAnimRef.current = anim;
        anim.onfinish = () => {
          if (composerFlipAnimRef.current === anim) {
            composerFlipAnimRef.current = null;
          }
        };
      }
    } else {
      centeredComposerTopRef.current = null;
    }
  }, [composerRef, hasMessages, isBottomComposerLayout, isPinnedOrLoading]);
  const researchValidation = useMemo(
    () => validateResearchConfig(researchConfig),
    [researchConfig],
  );
  // Chat-history and imported-agent references are both just session ids and
  // share one backend field. Merge + de-dupe them here.
  const historyReferencesPayload = useMemo(
    () =>
      Array.from(
        new Set([
          ...selectedHistorySessions.map((session) => session.sessionId),
          ...selectedAgentSessions.map((session) => session.sessionId),
        ]),
      ),
    [selectedHistorySessions, selectedAgentSessions],
  );
  const questionNotebookReferencesPayload = useMemo(
    () => selectedQuestionEntries.map((entry) => entry.id),
    [selectedQuestionEntries],
  );
  const lastMessage = state.messages[state.messages.length - 1];
  // What is sent, and what is asked, belongs to the version on screen; another one can be the last
  // that was written, and still run.
  const lastMessageInView = useMemo(
    () => buildVisiblePath(state.messages, state.selectedBranches).messages.at(-1),
    [state.messages, state.selectedBranches],
  );
  const isAnswering = state.isStreaming && !state.isOtherVersionRunning;
  const {
    containerRef: messagesContainerRef,
    endRef: messagesEndRef,
    shouldAutoScrollRef,
    isAtBottom,
    scrollToBottom,
    handleScroll: handleMessagesScroll,
  } = useChatAutoScroll({
    hasMessages,
    isStreaming: state.isStreaming,
    composerHeight,
    messageCount: state.messages.length,
    lastMessageContent: lastMessage?.content,
    lastEventCount: lastMessage?.events?.length,
  });

  const { messageSent } = useFreshPage({
    conversation: {
      key: state.sessionKey,
      boundFromKey: state.boundFromKey,
      saved: state.sessionId !== null,
      isStreaming: state.isStreaming,
      // A lost connection ends the turn before the message is marked unsent.
      sendFailed: state.submissionFailed || state.lastTurnFailed,
    },
    isBusy: () =>
      state.isStreaming ||
      Object.keys(sessionStatuses).length > 0 ||
      sessionLoading ||
      state.queuedMessages.length > 0 ||
      attachments.length > 0 ||
      preparingAttachments ||
      selectedPassage !== null ||
      selectedHistorySessions.length > 0 ||
      selectedAgentSessions.length > 0 ||
      selectedQuestionEntries.length > 0 ||
      previewSource !== null ||
      // The address brings back the reader; the panel marks its other tabs.
      (viewerPanelOpen && readSidebarReaderState() === null),
    atEnd: isAtBottom,
    refusedMessageSaved: state.isStreaming
      ? null
      : !state.submissionNotSaved && !state.submissionNeedsReview,
    onOutdated: () =>
      notify(t("This page has been updated. Please refresh."), {
        tone: "error",
        durationMs: 10_000,
      }),
  });

  // ─── Turn navigator ───
  // One tick per question the user asked, rendered in the transcript's
  // left gutter (see ``TurnNavigator``). The outline is derived from the
  // same visible-path walk the message list uses, so switching an edit
  // branch reshapes both together.
  const chatOutline = useMemo(
    () => buildChatOutline(state.messages, state.selectedBranches),
    [state.messages, state.selectedBranches],
  );
  const messageListRef = useRef<ChatMessageListHandle>(null);
  /** Bring a question back on screen and mark where the user landed.
   *  56 px clears the scrollport's top fade so the bubble lands fully
   *  opaque rather than half-dissolved under the mask. */
  const jumpToTurn = useChatTurnJump({
    containerRef: messagesContainerRef,
    shouldAutoScrollRef,
    listRef: messageListRef,
    topOffset: 56,
    flash: true,
  });
  /** Leave history and start following the live end of the turn again. */
  const resumeFollowingLatest = useCallback(() => {
    shouldAutoScrollRef.current = true;
    scrollToBottom("instant");
  }, [scrollToBottom, shouldAutoScrollRef]);

  /* A card waiting on the user is the one thing that MUST be on screen: the
     turn cannot continue until they act on it. Reading the question that
     precedes it normally scrolls up, which releases the streaming pin — so a
     quiz card would appear below the fold, under the composer, and the
     conversation looked stalled. Re-arm the pin and land on the card. */
  /* Two questions, and a mastery card answers them differently. It must be on
     screen — it is the learner's move — but it did not pause its turn, so
     their next message is a new turn, not a reply into a finished one. Hence
     the wider predicate for the pin and the pause-only one for routing. */
  const awaitingUserCard = hasPendingUserCard(lastMessageInView?.events);
  const awaitingUserReply =
    !state.isOtherVersionRunning && hasPendingAskUser(lastMessageInView?.events);
  // Read inside ``handleSend`` without adding a dependency that would rebuild
  // the callback (and so the composer) on every streamed event.
  const awaitingUserReplyRef = useRef(awaitingUserReply);
  awaitingUserReplyRef.current = awaitingUserReply;
  useEffect(() => {
    if (!awaitingUserCard) return;
    shouldAutoScrollRef.current = true;
    // One frame later: the card has to be laid out before the bottom it
    // defines exists.
    const frame = requestAnimationFrame(() => scrollToBottom("instant"));
    return () => cancelAnimationFrame(frame);
  }, [awaitingUserCard, scrollToBottom, shouldAutoScrollRef]);

  // Deliberately does not catch. `CopyActionButton` renders 已复制 off this
  // promise resolving, so swallowing the failure here is what made the button
  // announce a success that never happened — to screen readers included.
  const copyAssistantMessage = useCallback(
    (content: string) => copyText(content),
    [],
  );
  // Gradus: a reply also exports.
  const sessionIdForActions = state.sessionId;
  const gradusReplyActions = useCallback(
    (
      message: { id?: number; content: string; capability?: string },
      question: { content: string; capability?: string } | null,
    ) => (
      <ReplyActions
        turn={{
          question: question?.content ?? "",
          answer: message.content,
          capability: message.capability ?? question?.capability,
          sessionId: sessionIdForActions,
          messageId: message.id ?? null,
        }}
      />
    ),
    [sessionIdForActions],
  );
  /* ---- URL-driven session loading ---- */

  const navigateToHome = useCallback(() => {
    const url = scopedUrl("/chat");
    if (!moveWithinChat(url, "replace")) router.replace(url, { scroll: false });
  }, [router]);

  /** Abort in-flight load + navigate home. */
  const cancelSessionLoad = useCallback(() => {
    loadAbortRef.current?.abort();
    loadAbortRef.current = null;
    setSessionLoading(false);
    setSessionLoadFailed(false);
    navigateToHome();
  }, [navigateToHome]);

  /**
   * Shared helper: kick off a load. The user can cancel via the ✕ button.
   *
   * A session we already hold in memory is painted right away and refreshed
   * in the background — switching back to a conversation read earlier in this
   * visit costs nothing, and the overlay is reserved for the case where we
   * genuinely have nothing to show.
   *
   * The wait is bounded. A fetch that never settles used to leave the overlay
   * spinning forever with no way out but abandoning the conversation, and a
   * fetch that *failed* used to replace the URL with /chat — dropping the
   * session id, so a transient error read as "my history is gone". Both now
   * end in the same terminal, retryable state with the id still in the URL.
   */
  const startSessionLoad = useCallback(
    (sid: string) => {
      loadAbortRef.current?.abort();
      const ctrl = new AbortController();
      loadAbortRef.current = ctrl;
      // Arm auto-scroll on every session switch (cached or cold) because the
      // scroll container is reused across routes; otherwise switching from a
      // scrolled-up session A to cached session B would keep A's scrollTop.
      shouldAutoScrollRef.current = true;
      const cached = showCachedSession(sid);
      setSessionLoading(!cached);
      setSessionLoadFailed(false);
      if (cached) {
        requestAnimationFrame(() => {
          requestAnimationFrame(() => {
            if (!ctrl.signal.aborted && shouldAutoScrollRef.current) {
              scrollToBottom("instant");
            }
          });
        });
      }

      // Aborting is how the timeout stops waiting, so it has to be
      // distinguishable from the user's ✕ and from a newer load taking over:
      // those two own the resulting state, a timeout does not.
      let timedOut = false;
      const timeout = setTimeout(() => {
        timedOut = true;
        ctrl.abort();
      }, SESSION_LOAD_TIMEOUT_MS);

      void loadSession(sid, { signal: ctrl.signal, revalidate: cached })
        .then(() => {
          clearTimeout(timeout);
          if (!ctrl.signal.aborted) {
            loadAbortRef.current = null;
            setSessionLoading(false);
            // Settle at the bottom once the transcript is really laid out.
            // The layout-effect pin runs as the messages first render, when
            // lazily-loaded images (ChatMessages `loading="lazy"`) and the
            // `next/dynamic` capability viewers have not contributed their
            // heights yet, so its `scrollHeight` is short and the viewport
            // stops above the true bottom. One frame later those are in.
            //
            // Only on a cold open. A cached session is already painted at
            // the bottom and this resolves after a background revalidate —
            // re-arming there would yank a reader who had scrolled up.
            if (!cached) {
              shouldAutoScrollRef.current = true;
              requestAnimationFrame(() => {
                requestAnimationFrame(() => {
                  // A newer session may have superseded this one while the
                  // two frames elapsed; that load owns the viewport now.
                  if (!ctrl.signal.aborted) scrollToBottom("instant");
                });
              });
            }
          }
        })
        .catch(() => {
          clearTimeout(timeout);
          const surface = shouldSurfaceLoadFailure({
            aborted: ctrl.signal.aborted,
            timedOut,
            cached,
          });
          // A newer load (or the user's ✕) owns the state from here, and a
          // failed background refresh leaves the cached copy on screen.
          if (!surface) return;
          loadAbortRef.current = null;
          setSessionLoading(false);
          setSessionLoadFailed(true);
        });
    },
    [loadSession, showCachedSession, scrollToBottom, shouldAutoScrollRef],
  );

  const retrySessionLoad = useCallback(() => {
    if (sessionIdParam) startSessionLoad(sessionIdParam);
  }, [sessionIdParam, startSessionLoad]);

  // Initial mount — load the session from the URL.
  // Uses a ref-based flag so Strict Mode double-mount doesn't break the flow:
  // when React tears down + re-mounts in dev, we reset initialLoadRef in
  // cleanup so the second mount restarts the load cleanly. The abort is
  // deliberately OMITTED from cleanup — cancelSessionLoad handles
  // user-initiated cancellation.
  useEffect(() => {
    if (initialLoadRef.current) return;
    initialLoadRef.current = true;
    if (sessionIdParam) {
      startSessionLoad(sessionIdParam);
    } else {
      newSession(draftConfiguration(requestedWorkspaceId));
    }
    return () => {
      initialLoadRef.current = false;
    };
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  // When URL param changes (sidebar navigation), load the corresponding session
  const prevWorkspaceParam = useRef(requestedWorkspaceId);
  useEffect(() => {
    if (prevWorkspaceParam.current === requestedWorkspaceId) return;
    prevWorkspaceParam.current = requestedWorkspaceId;
    if (!sessionIdParam && state.workspaceId !== requestedWorkspaceId) {
      newSession(draftConfiguration(requestedWorkspaceId));
    }
  }, [draftConfiguration, requestedWorkspaceId, sessionIdParam, newSession, state.workspaceId]);

  // How many times DeepTutor may consult the selected agent this turn. Seeded
  // from the configured default; the composer's stepper overrides it per turn.
  const [subagentBudget, setSubagentBudget] = useState<number | null>(null);
  const defaultSubagentBudgetRef = useRef<number | null>(null);

  const [conversationEpoch, setConversationEpoch] = useState(0);
  const showAttachmentError = useCallback((message: string) => {
    setAttachmentError(message);
    if (attachmentErrorTimer.current) {
      clearTimeout(attachmentErrorTimer.current);
    }
    attachmentErrorTimer.current = setTimeout(() => {
      setAttachmentError(null);
      attachmentErrorTimer.current = null;
    }, ATTACHMENT_ERROR_MS);
  }, []);

  const {
    preparing: preparingAttachments,
    addFiles: handleAddFiles,
    restore: handleRestoreAttachments,
  } = useAttachmentIntake({
    attachments,
    setAttachments,
    conversation: draft,
    limits: attachmentLimits,
    showError: showAttachmentError,
    t,
  });

  // Reset per-session local UI state when switching conversations because
  // ChatWorkspace stays mounted in chat/layout.tsx across route changes.
  const resetSessionLocalState = useCallback(() => {
    sessionGenerationRef.current += 1;
    setConversationEpoch((epoch) => epoch + 1);
    if (attachmentErrorTimer.current) {
      clearTimeout(attachmentErrorTimer.current);
      attachmentErrorTimer.current = null;
    }
    setAttachmentError(null);
    setPreviewSource(null);
    setDragging(false);
    dragCounter.current = 0;
    setSelectedPassage(null);
    setCapMenuOpen(false);
    setShowHistoryPicker(false);
    setShowAgentsPicker(false);
    setShowQuestionBankPicker(false);
    setPersonaSelectorOpen(false);
    setSpaceMenuOpen(false);
    setSelectedHistorySessions([]);
    setSelectedAgentSessions([]);
    setSelectedQuestionEntries([]);
    viewerPanelRef.current?.closeComposeTab();
    setComposeTab(noComposeTab);
    const preferredViewerOpen =
      typeof window !== "undefined" &&
      browserStorage.readRaw("local", "dt:chat:viewer-panel") === "1";
    if (!preferredViewerOpen) clearSidebarReaderState();
    setViewerPanelOpen(preferredViewerOpen);
    setSubagentBudget(defaultSubagentBudgetRef.current);
    pendingAgentRef.current = null;
    setWelcomeGreeting(pickWelcomeGreeting());
    returnedResearchTurnRef.current = null;
    setPersonaNote(null);
    setReplyAnnouncement("");
    wasStreamingRef.current = false;
    setSessionTitleEditing(false);
    setSessionTitleSaving(false);
    setSessionTitleError(null);
    skipTitleCommitRef.current = false;
  }, [pickWelcomeGreeting]);

  const prevSessionKeyRef = useRef(state.sessionKey);
  const skipNextSessionKeyResetForIdRef = useRef<string | null>(null);
  useEffect(() => {
    const prevKey = prevSessionKeyRef.current;
    if (prevKey === state.sessionKey) return;
    prevSessionKeyRef.current = state.sessionKey;
    // Draft -> server session promotion (BIND_SERVER_SESSION) re-keys the
    // active draft without switching conversations; keep in-flight turn state.
    if (state.boundFromKey && state.boundFromKey === prevKey) {
      return;
    }
    if (
      skipNextSessionKeyResetForIdRef.current &&
      state.sessionId === skipNextSessionKeyResetForIdRef.current
    ) {
      skipNextSessionKeyResetForIdRef.current = null;
      return;
    }
    skipNextSessionKeyResetForIdRef.current = null;
    resetSessionLocalState();
  }, [state.sessionKey, state.sessionId, state.boundFromKey, resetSessionLocalState]);

  useEffect(() => {
    if (sessionIdParam === prevSessionIdParam.current) return;
    prevSessionIdParam.current = sessionIdParam;
    // Abort any in-flight session load from the previous param
    loadAbortRef.current?.abort();
    loadAbortRef.current = null;
    if (sessionIdParam) {
      if (sessionIdParam === state.sessionId) {
        setSessionLoading(false);
        setSessionLoadFailed(false);
        return;
      }
      skipNextSessionKeyResetForIdRef.current = sessionIdParam;
      resetSessionLocalState();
      startSessionLoad(sessionIdParam);
    } else {
      skipNextSessionKeyResetForIdRef.current = null;
      const nextKey = newSession(draftConfiguration(requestedWorkspaceId));
      // When newSession re-keys the draft, the sessionKey effect performs the
      // reset; only reset directly if the key stayed unchanged (e.g. test mocks).
      if (!nextKey || nextKey === state.sessionKey) {
        resetSessionLocalState();
      }
      setSessionLoading(false);
      setSessionLoadFailed(false);
    }
  }, [
    draftConfiguration,
    sessionIdParam,
    startSessionLoad,
    newSession,
    resetSessionLocalState,
    state.sessionId,
    state.sessionKey,
    requestedWorkspaceId,
  ]);

  // `/chat` asked for another kind of new conversation (the sidebar's "new
  // learning conversation", a course's "start studying"): open it here. A
  // change of conversation in the URL is the effect above's.
  const handleLearningRequest = useCallback(
    (request: ReturnType<typeof learningChatRequest>) => {
      const key = learningRequestKey(request);
      if (key === learningRequestKeyRef.current) return;
      learningRequestKeyRef.current = key;
      learningRequestRef.current = request;
      if (sessionIdParam || prevSessionIdParam.current !== sessionIdParam) return;
      newSession(draftConfiguration(requestedWorkspaceId));
    },
    [draftConfiguration, newSession, requestedWorkspaceId, sessionIdParam],
  );

  const prevSessionIdRef = useRef(state.sessionId);
  // When a new session_id is assigned by the server (null -> id), update the URL.
  // Comparing against the previous render's sessionId avoids redirecting back to
  // the old session on the same commit where `newSession` was just dispatched.
  useEffect(() => {
    const prevSessionId = prevSessionIdRef.current;
    prevSessionIdRef.current = state.sessionId;
    if (!sessionIdParam && !prevSessionId && state.sessionId) {
      const url = scopedUrl(`/chat/${encodeURIComponent(state.sessionId)}`, state.workspaceId || "");
      if (!moveWithinChat(url, "replace")) router.replace(url, { scroll: false });
    }
  }, [state.sessionId, state.workspaceId, sessionIdParam, router]);

  useEffect(() => {
    setActiveSessionId(state.sessionId || sessionIdParam || null);
  }, [state.sessionId, sessionIdParam, setActiveSessionId]);

  const refreshKnowledgeBases = useCallback(
    async (options?: { force?: boolean }) => {
      try {
        const list = await listKnowledgeBases({ force: options?.force });
        setKnowledgeBases(list);
        setKnowledgeBasesLoaded(true);
      } catch {
        // What was shown before is still the best guess.
        setKnowledgeBasesLoaded(false);
      }
    },
    [],
  );

  /* Load KBs.
   *
   * ChatWorkspace stays mounted in chat/layout.tsx across session switches,
   * so these mount-time loads run when entering the chat workspace. They read
   * through the shared client cache rather than forcing a refetch: forcing
   * would put a handful of session-independent requests on the wire in
   * parallel with the session fetch itself, and they'd compete for the same
   * six connections — that, not the conversation's length, is what used to
   * make opening a chat feel slow. The focus/visibility listener below is
   * what keeps these values fresh. */
  useEffect(() => {
    void refreshKnowledgeBases();
  }, [refreshKnowledgeBases]);

  // A physical KB delete does not cascade into persisted session preferences.
  // Reconcile only after a successful fetch: an empty result then means every
  // KB was deleted, while a failed request must keep the existing selection.
  useEffect(() => {
    if (!knowledgeBasesLoaded) return;
    const selected = state.knowledgeBases;
    const missing = selected.filter((name) => !availableKbNames.has(name));
    const unsure = missing.filter(isGrantedLibraryRef);
    if (missing.length > unsure.length) {
      setKBs(selected.filter((name) => availableKbNames.has(name) || unsure.includes(name)));
      return;
    }
    if (!unsure.length) return;
    // The list may leave these out only because they could not be looked up.
    let cancelled = false;
    void Promise.all(unsure.map((ref) => isKnowledgeBaseGone(ref))).then((answers) => {
      const gone = unsure.filter((_, index) => answers[index]);
      if (cancelled || !gone.length) return;
      // By its key: another conversation may have been opened just now.
      configureSession(
        { knowledgeBases: selected.filter((name) => !gone.includes(name)) },
        state.sessionKey,
      );
    });
    return () => {
      cancelled = true;
    };
  }, [availableKbNames, configureSession, knowledgeBasesLoaded, setKBs, state.knowledgeBases, state.sessionKey]);

  const refreshUserEnabledTools = useCallback(
    async (options?: { force?: boolean }) => {
      try {
        const list = await getEnabledOptionalTools({ force: options?.force });
        setUserEnabledTools(list);
      } catch {
        // None are assumed only as long as nothing is known.
        setUserEnabledTools((known) => known ?? []);
      }
    },
    [],
  );

  /* Load user tool prefs */
  useEffect(() => {
    void refreshUserEnabledTools();
  }, [refreshUserEnabledTools]);

  useEffect(() => {
    // Gradus learning mode sends no model of its own (useTeachingModelTurn).
    if (state.llmSelection || !activeLLMDefault || (gradusLayout && isLearning)) return;
    setLLMSelection(activeLLMDefault);
  }, [activeLLMDefault, gradusLayout, isLearning, setLLMSelection, state.llmSelection]);

  useEffect(() => {
    if (typeof window === "undefined") return;
    const refresh = () => {
      void refreshKnowledgeBases({ force: true });
      void refreshLLMOptions({ force: true, background: true });
      // Picks up toggles the user changed in another tab (/settings#tools).
      invalidateEnabledOptionalToolsCache();
      void refreshUserEnabledTools({ force: true });
    };
    const refreshWhenVisible = () => {
      if (document.visibilityState === "visible") refresh();
    };
    window.addEventListener("focus", refresh);
    window.addEventListener("pageshow", refresh);
    document.addEventListener("visibilitychange", refreshWhenVisible);
    return () => {
      window.removeEventListener("focus", refresh);
      window.removeEventListener("pageshow", refresh);
      document.removeEventListener("visibilitychange", refreshWhenVisible);
    };
  }, [refreshKnowledgeBases, refreshLLMOptions, refreshUserEnabledTools]);

  /* Composer setup requested by the URL that opened `/chat`. Re-applies when
     navigating back to `/chat` with a launch query while mounted. */
  useEffect(() => {
    if (sessionIdParam || state.sessionId) return;
    const launchKey = `${state.sessionKey}:${routeSearch}`;
    if (appliedLaunchKeyRef.current === launchKey) return;
    const intent = readChatLaunchIntent(routeSearch);
    // Capability identity is backend-owned. Do not resolve a deep link against
    // the temporary chat-only fallback while the catalog request is in flight.
    if (intent.capability !== null && isCapabilityCatalogLoading) return;
    appliedLaunchKeyRef.current = launchKey;
    if (intent.capability !== null) handleSelectCapability(intent.capability);
    else if (intent.tools.length) {
      const valid = intent.tools.filter((t): t is ToolName =>
        ALL_TOOLS.some((d) => d.name === t),
      );
      if (valid.length) setTools(Array.from(new Set(valid)));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isCapabilityCatalogLoading, routeSearch, sessionIdParam, state.sessionId, state.sessionKey]);

  useEffect(() => {
    const handler = (e: MouseEvent) => {
      const t = e.target as Node;
      if (
        capMenuRef.current &&
        !capMenuRef.current.contains(t) &&
        capBtnRef.current &&
        !capBtnRef.current.contains(t)
      )
        setCapMenuOpen(false);
      if (
        spaceMenuRef.current &&
        !spaceMenuRef.current.contains(t) &&
        spaceBtnRef.current &&
        !spaceBtnRef.current.contains(t)
      )
        setSpaceMenuOpen(false);
    };
    document.addEventListener("mousedown", handler);
    return () => document.removeEventListener("mousedown", handler);
  }, []);

  // Keep state.enabledTools = (user's toggleable set) ∩ (capability's allowed
  // set). Re-runs when the user flips a toggle in /settings#tools or when
  // the active capability changes. The composer no longer owns this — the
  // /settings#tools page is the single switchboard.
  // The Gradus web search switch overrides Settings for web search alone
  // (on by default, per conversation); null follows Settings.
  useTurnTools({
    settingsTools: userEnabledTools,
    allowedTools: activeCap.allowedTools,
    webSearchOn: webSearch.on,
  });

  /* ---- handlers ---- */

  const handleSelectCapability = useCallback(
    (value: string) => {
      const cap =
        capabilities.find((capability) => capability.value === value) ??
        capabilities[0] ??
        getChatCapability("");
      setCapability(cap.value || null);
      // Per-capability tool selection now derives from the user's saved
      // settings (/settings#tools) intersected with the capability's
      // allow-list.
      const baseline =
        userEnabledTools === null ? cap.allowedTools : userEnabledTools;
      const enabledToolsForCap = baseline.filter((tool) =>
        cap.allowedTools.includes(tool as ToolName),
      );
      setTools(enabledToolsForCap);
      // Switching capability invalidates any prior config confirmation —
      // the new capability has its own form that needs explicit confirm.
      setCapabilityConfigConfirmed(false);
      setCapMenuOpen(false);
      // Create mode only makes sense on the plain chat loop (`cap.value`
      // empty); any other mode drops it. Picking Create itself goes through
      // `setCreateTarget` → the tray's `onChange`, which calls back here
      // with `""` — a no-op for this guard.
      if (cap.value) setCreateTarget(null);
    },
    [capabilities, setCapability, setTools, setCreateTarget, userEnabledTools],
  );

  const handlePaste = useCallback(
    async (event: React.ClipboardEvent) => {
      const items = Array.from(event.clipboardData.items);
      const files = items
        .filter((item) => item.kind === "file")
        .map((item) => item.getAsFile())
        .filter((f): f is File => f !== null);
      if (hasAttachableFile(files)) event.preventDefault();
      await handleAddFiles(files);
    },
    [handleAddFiles],
  );

  const removeAttachment = useCallback((index: number) => {
    const removed = attachments[index];
    if (!removed) return;
    discardPending(removed);
    setAttachments((prev) => prev.filter((item) => item !== removed));
  }, [attachments]);

  const handlePreviewPendingAttachment = useCallback(
    (index: number) => {
      const a = attachments[index];
      if (!a) return;
      // Gradus has one right panel: a file not yet sent opens there as a tab,
      // as a sent one does, rather than in a second drawer.
      if (gradusLayout) {
        viewerPanelRef.current?.openFileTab({
          ...toOutgoingAttachment(a),
          id: toOutgoingAttachment(a).id ?? a.uploadKey,
          url: pendingPreviewUrl(a),
        });
        return;
      }
      setPreviewSource({
        ...pendingFile(a),
        url: pendingPreviewUrl(a),
        size: a.size,
      });
    },
    [attachments, gradusLayout],
  );

  // Fold all messages once per state.messages change to power the
  // SessionActivityPanel on the right (tools, KBs, space refs, attachments).
  // Skip folding while the viewer panel is closed so route transitions don't
  // pay for non-visible panel work.
  const emptySessionActivity = useMemo(() => buildSessionActivity([]), []);
  const sessionActivity = useMemo(
    () =>
      viewerPanelOpen
        ? buildSessionActivity(state.messages, {
            availableKbNames: knowledgeBasesLoaded ? availableKbNames : undefined,
          })
        : emptySessionActivity,
    [viewerPanelOpen, state.messages, availableKbNames, knowledgeBasesLoaded, emptySessionActivity],
  );

  // Context-window readout for the composer chip: the newest turn that was
  // actually measured. Walking newest-first is what keeps the number steady
  // while a new turn streams — the in-flight assistant message has no result
  // event yet, so the walk falls through to the last completed turn and the
  // chip flips exactly once, when the new measurement lands.
  const contextBudget = useContextBudget(state.messages);

  /**
   * Capability-config card rendered at the bottom of the Activity panel.
   *
   * Returns null for capabilities that don't need explicit configuration
   * (Chat / Solve) — the Activity panel falls back to its standard
   * sections (tools, KBs, space, attachments) plus the empty-state card.
   *
   * For Quiz / Research, we wrap the matching bare
   * ConfigPanel in a `CapabilityConfigCard` that provides the header,
   * Confirm button, and validation-error display. The Confirm gate is
   * wired through `capabilityConfigConfirmed` / `handleConfirmCapabilityConfig`.
   */
  const capabilityConfigSection = useMemo(() => {
    if (!capabilityNeedsConfig) return null;
    // Research: forward validation errors so the user sees what's missing
    // before they hit Confirm. `canConfirm` only flips false when there's
    // an actual error (e.g. mode/depth not selected).
    const researchErrorMessages = Object.values(researchValidation.errors);
    return (
      <CapabilityConfigCard
        capability="deep_research"
        confirmed={capabilityConfigConfirmed}
        canConfirm={researchErrorMessages.length === 0}
        validationErrors={researchErrorMessages}
        onConfirm={handleConfirmCapabilityConfig}
      >
        <ResearchConfigPanel
          value={researchConfig}
          errors={researchValidation.errors}
          onChange={handleChangeResearchConfig}
        />
      </CapabilityConfigCard>
    );
  }, [
    capabilityNeedsConfig,
    capabilityConfigConfirmed,
    handleConfirmCapabilityConfig,
    researchConfig,
    researchValidation.errors,
    handleChangeResearchConfig,
  ]);

  // Clicking an attachment (from the Activity home or from a chat message)
  // routes into the panel as a new file tab. It auto-opens and the
  // preference is persisted so a follow-up click feels instant.
  const handlePreviewMessageAttachment = useCallback((a: MessageAttachment) => {
    viewerPanelRef.current?.openFileTab(a);
  }, []);

  // Event-delegated link interception inside the messages container. When
  // the user clicks an http(s) link in an assistant message, we open it as
  // a Viewer tab instead of letting the browser navigate / open a new tab.
  // Cmd/ctrl/shift + click keep their standard meaning (open in browser).
  const handleMessagesClick = useCallback((event: React.MouseEvent) => {
    if (event.defaultPrevented) return;
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey)
      return;
    if (event.button !== 0) return;
    const target = event.target as HTMLElement | null;
    if (!target) return;
    const anchor = target.closest<HTMLAnchorElement>("a[href]");
    if (!anchor) return;
    const href = anchor.getAttribute("href");
    if (!href) return;
    if (!/^https?:\/\//i.test(href)) return;
    event.preventDefault();
    viewerPanelRef.current?.openWebTab(href);
  }, []);

  const handleMessagesSelection = useCallback(() => {
    const container = messagesContainerRef.current;
    const selection = window.getSelection();
    if (
      !container ||
      !selection ||
      selection.isCollapsed ||
      !selection.rangeCount
    ) {
      setSelectedPassage(null);
      return;
    }
    const range = selection.getRangeAt(0);
    if (!container.contains(range.commonAncestorContainer)) {
      setSelectedPassage(null);
      return;
    }
    const text = textFromDomSelection(selection);
    // Only text inside a message: not the trace chrome around it.
    const inMessage = (node: Node | null) =>
      Boolean(
        (node instanceof HTMLElement ? node : node?.parentElement)?.closest(
          "[data-chat-message-id]",
        ),
      );
    if (text.length < 2 || !inMessage(selection.anchorNode) || !inMessage(selection.focusNode)) {
      setSelectedPassage(null);
      return;
    }
    const rects = range.getClientRects();
    const rect =
      rects.length > 0
        ? rects[rects.length - 1]
        : range.getBoundingClientRect();
    // The selection may span messages; the anchor is where the learner
    // started, so that is the message the follow-up is filed under.
    const anchorElement =
      selection.anchorNode instanceof HTMLElement
        ? selection.anchorNode
        : selection.anchorNode?.parentElement;
    const rawMessageId =
      anchorElement
        ?.closest("[data-chat-message-id]")
        ?.getAttribute("data-chat-message-id") ?? "";
    const messageId = /^-?\d+$/.test(rawMessageId)
      ? Number(rawMessageId) > 0
        ? Number(rawMessageId)
        : null
      : rawMessageId || null;
    setSelectedPassage({
      text,
      anchor: { left: rect.left, right: rect.right, top: rect.top, bottom: rect.bottom },
      messageId,
    });
  }, [messagesContainerRef]);

  const dismissSelectedPassage = useCallback(() => {
    setSelectedPassage(null);
    window.getSelection()?.removeAllRanges();
  }, []);

  // The actions follow the selection: they go when it is cleared from
  // anywhere (a click outside the transcript never reaches the handler
  // above), and move with it when the transcript scrolls.
  const passageShown = selectedPassage !== null;
  useEffect(() => {
    if (!passageShown) return;
    const onSelectionChange = () => {
      if (window.getSelection()?.isCollapsed ?? true) setSelectedPassage(null);
    };
    document.addEventListener("selectionchange", onSelectionChange);
    window.addEventListener("scroll", handleMessagesSelection, true);
    return () => {
      document.removeEventListener("selectionchange", onSelectionChange);
      window.removeEventListener("scroll", handleMessagesSelection, true);
    };
  }, [passageShown, handleMessagesSelection]);

  // "Add to chat": the passage rides the next message as a quote.
  const addSelectedPassageToChat = useCallback(() => {
    const quote = selectedPassage ? quoteAttachment(selectedPassage.text) : null;
    if (quote) {
      setAttachments((prev) =>
        prev.some((item) => isQuoteAttachment(item) && item.text === quote.text)
          ? prev
          : [...prev, quote],
      );
      focusComposerRef.current?.();
    }
    dismissSelectedPassage();
  }, [dismissSelectedPassage, selectedPassage]);

  const askAboutSelectedPassage = useCallback(
    (responder: SideChatResponder) => {
      if (selectedPassage) {
        viewerPanelRef.current?.openSideChatTab({
          responder,
          quote: selectedPassage.text,
          sourceMessageId: selectedPassage.messageId,
        });
      }
      dismissSelectedPassage();
    },
    [dismissSelectedPassage, selectedPassage],
  );

  const handleMessagesCopy = useCallback(
    (event: React.ClipboardEvent<HTMLDivElement>) => {
      const selection = window.getSelection();
      const container = messagesContainerRef.current;
      if (!selection || !container || selection.isCollapsed) return;
      if (
        !selection.rangeCount ||
        !container.contains(selection.getRangeAt(0).commonAncestorContainer)
      ) {
        return;
      }
      const remapped = textFromDomSelection(selection);
      const raw = normalizeSelectedText(selection.toString());
      if (!remapped || remapped === raw) return;
      event.clipboardData.setData("text/plain", remapped);
      event.preventDefault();
    },
    [messagesContainerRef],
  );

  const handleClosePreview = useCallback(() => {
    setPreviewSource(null);
  }, []);

  const handleDragEnter = useCallback((e: React.DragEvent) => {
    e.preventDefault();
    e.stopPropagation();
    dragCounter.current += 1;
    if (e.dataTransfer.types.includes("Files")) setDragging(true);
  }, []);

  const handleDragLeave = useCallback((e: React.DragEvent) => {
    e.preventDefault();
    e.stopPropagation();
    dragCounter.current -= 1;
    if (dragCounter.current === 0) setDragging(false);
  }, []);

  const handleDragOver = useCallback((e: React.DragEvent) => {
    e.preventDefault();
    e.stopPropagation();
  }, []);

  const handleDrop = useCallback(
    async (e: React.DragEvent) => {
      e.preventDefault();
      e.stopPropagation();
      setDragging(false);
      dragCounter.current = 0;
      await handleAddFiles(Array.from(e.dataTransfer.files));
    },
    [handleAddFiles],
  );


  // Connected subagents are stored as ``type: subagent`` KBs. Derive the
  // selected one before the send callback so the callback can depend on the
  // current selection instead of capturing an undeclared-later value.
  const agentNameSet = useMemo(
    () =>
      new Set(
        knowledgeBases
          .filter((kb) => kb.metadata?.type === "subagent" && kb.metadata?.agent_kind !== "partner")
          .map((kb) => kb.name),
      ),
    [knowledgeBases],
  );
  const selectedAgent = useMemo(
    () => state.knowledgeBases.find((name) => agentNameSet.has(name)) ?? null,
    [state.knowledgeBases, agentNameSet],
  );
  // Who answers instead of DeepTutor. The conversation holds it, so a
  // hand-over lasts until the learner takes it back, survives the draft
  // becoming a session, and never follows them to another chat.
  const answerBy = state.answerBy;

  useEffect(() => {
    void getSubagentSettings()
      .then((settings) => {
        defaultSubagentBudgetRef.current = settings.consult_budget;
        setSubagentBudget((prev) => (prev === null ? settings.consult_budget : prev));
      })
      .catch(() => undefined);
  }, []);

  // A finished turn taken back into the composer. What is sent next is a new
  // attempt at that turn — a sibling under the same parent, so the earlier
  // attempt stays as a version to switch back to — sent with whatever the
  // composer holds now, edits and all.
  const [retryingTurn, setRetryingTurn] = useState<{
    sessionKey: string;
    parentMessageId: number | null;
    editedMessageId: number | undefined;
  } | null>(null);
  const retrying =
    retryingTurn?.sessionKey === state.sessionKey ? retryingTurn : null;
  /** Quotes and files come back with the text; what is already there is not doubled. */
  const takeBackAttachments = useCallback((items: MessageAttachment[]) => {
    const back = items.map(fromMessageAttachment).filter((item) => item !== null);
    const idOf = (item: PendingAttachment) => item.sent?.id ?? item.stored?.id;
    setAttachments((prev) => {
      const known = new Set(prev.map(idOf));
      return [
        ...prev.filter((item) => !isQuoteAttachment(item)),
        ...back.filter((item) => isQuoteAttachment(item) || !known.has(idOf(item))),
      ];
    });
  }, []);
  const handleRetryTurn = useCallback(
    (user: {
      id?: number;
      content: string;
      parentMessageId?: number | null;
      attachments?: MessageAttachment[];
    }) => {
      setRetryingTurn({
        sessionKey: state.sessionKey,
        parentMessageId: user.parentMessageId ?? null,
        editedMessageId: user.id,
      });
      takeBackAttachments(user.attachments ?? []);
      prefillInputRef.current?.(user.content);
      focusComposerRef.current?.();
    },
    [state.sessionKey, takeBackAttachments],
  );

  // A message whose files the server could not use: nothing was sent, so it is
  // put back as it was, with the files to add again named.
  useEffect(() => {
    if (!returnedMessage || returnedMessage.sessionKey !== state.sessionKey) return;
    // Installed by the composer; without it the message would be lost here.
    const prefill = prefillInputRef.current;
    if (!prefill) return;
    acceptReturnedMessage?.();
    const { content, attachments: kept, missing, isRefused, edit } = returnedMessage;
    if (edit) {
      setRetryingTurn({
        sessionKey: state.sessionKey,
        parentMessageId: edit.parentMessageId,
        editedMessageId: edit.messageId,
      });
    }
    takeBackAttachments(kept);
    prefill(content, { keep: true });
    if (isRefused) showAttachmentError(refusedFilesMessage(missing, t));
    focusComposerRef.current?.();
  }, [
    acceptReturnedMessage, returnedMessage, showAttachmentError, state.sessionKey, t,
    takeBackAttachments,
  ]);

  const handleSend = useCallback(
    async (content: string, { asMessage = false }: { asMessage?: boolean } = {}) => {
      const generation = sessionGenerationRef.current;
      const originLocation =
        typeof window !== "undefined" ? currentWorkspaceDraftLocation() : null;
      const restoreOriginalDraft = (draft: string) => {
        if (!draft) return;
        if (sessionGenerationRef.current === generation) {
          prefillInputRef.current?.(draft, { keep: true });
          return;
        }
        if (originLocation) {
          // The files stayed in its draft.
          void addToWorkspaceDraft({ text: draft, attachments: [] }, originLocation).catch(() => {});
        }
      };
      if (sessionGenerationRef.current !== generation) {
        restoreOriginalDraft(content);
        return;
      }
      // A turn paused on a question: what the user typed is their answer, not
      // a new message. Routing it here means the card is one way to answer,
      // not the only one — and a card that never rendered no longer strands
      // the learner with a turn they can only cancel.
      if (awaitingUserReplyRef.current && !asMessage) {
        if (!content.trim()) return;
        try {
          if (await submitUserReply({ text: content })) return;
        } catch {
          if (sessionGenerationRef.current !== generation) {
            restoreOriginalDraft(content);
            return;
          }
          notify(t(COMMAND_CONFIRMATION_FAILED), { tone: "error" });
          prefillInputRef.current?.(content, { keep: true });
          return;
        }
        if (sessionGenerationRef.current !== generation) {
          restoreOriginalDraft(content);
          return;
        }
        // Refused: the turn that asked is gone. Do NOT stop here. The
        // composer has already cleared the box, so returning discarded what
        // they typed — while the error told them to "send a new message",
        // which is exactly what this branch was preventing them from doing.
        // Send it as one, by way of the composer: the files chosen for the
        // next message go with it, and some may still be uploading.
        if (sendAsMessageRef.current) {
          if (!sendAsMessageRef.current(content)) notify(t(REPLY_NOT_DELIVERED), { tone: "error" });
          return;
        }
        notify(t(REPLY_SENT_AS_NEW_MESSAGE));
      }
      if (asMessage) notify(t(REPLY_SENT_AS_NEW_MESSAGE));
      if (
        (!content &&
          !attachments.length &&
          !selectedHistorySessions.length &&
          !selectedQuestionEntries.length)
      )
        return;

      const extraAttachments = attachments.map(toOutgoingAttachment);
      let config: Record<string, unknown> | undefined;

      if (isResearchMode) {
        if (!researchValidation.valid) return;
        config = buildResearchWSConfig(researchConfig);
      }
      // When a connected agent is selected, carry the per-turn consult budget
      // (how many times DeepTutor may ask it) so the subagent capability uses it.
      if (selectedAgent && subagentBudget) {
        config = { ...(config ?? {}), subagent_consult_budget: subagentBudget };
      }
      config = { ...(config ?? {}),
        _resource_reuse: resourceReuse.policy,
        _persistent_knowledge_bases: isLearning ? [] : retainedKnowledgeBases(state.knowledgeBases, agentNameSet, resourceReuse.policy),
      };

      if (!state.sessionId && draftTaskIds.length) {
        config = { ...(config ?? {}), linked_task_ids: draftTaskIds };
      }
      const messageContent =
        content ||
        (selectedHistorySessions.length ||
          selectedAgentSessions.length ||
          selectedQuestionEntries.length
          ? t("Please use the selected context to help with this request.")
          : "") ||
        (extraAttachments.some((a) => a.type === "image")
          ? t("Please analyze the attached image(s).")
          : "");
      // Persona is NOT passed per-call here: it is a session-level
      // preference (state.personaSelection) that sendMessage resolves and
      // sends with every turn.
      const send: Parameters<typeof sendMessage> = [
        messageContent,
        extraAttachments,
        config,
        historyReferencesPayload,
        {
          ...(retrying && !isAnswering
            ? {
                parentMessageId: retrying.parentMessageId,
                editedMessageId: retrying.editedMessageId,
              }
            : {}),
        },
        questionNotebookReferencesPayload,
        undefined,
      ];
      if (isAnswering) {
        // Sent while a turn runs: it waits its turn. Plain words can steer
        // the running turn at its next step; anything carrying attachments,
        // references or another mode is a turn of its own.
        const plainWords =
          Boolean(content.trim()) &&
          extraAttachments.length === 0 &&
          !selectedHistorySessions.length &&
          !selectedAgentSessions.length &&
          !selectedQuestionEntries.length &&
          !isResearchMode;
        queueMessage(messageContent, send, plainWords);
      } else {
        messageSent();
        sendMessage(...send);
        setRetryingTurn(null);
      }
      // A course path's sources stay with every learning turn.
      if (!isLearning) setKBs(retainedKnowledgeBases(state.knowledgeBases, agentNameSet, resourceReuse.policy));
      if (!resourceReuse.policy.persona) setPersonaSelection("");
      setResourceSelection({skills: resourceReuse.policy.skills ? state.resourceSelection.skills : [], mcp: resourceReuse.policy.mcp ? state.resourceSelection.mcp : []});
      shouldAutoScrollRef.current = true;
      // A quote belongs to the message it was sent with, whatever the policy.
      setAttachments((prev) =>
        resourceReuse.policy.attachments ? keptForNextMessage(prev) : [],
      );
      if (!resourceReuse.policy.chat_history) setSelectedHistorySessions([]);
      if (!resourceReuse.policy.my_agents) setSelectedAgentSessions([]);
      if (!resourceReuse.policy.question_bank) setSelectedQuestionEntries([]);
    },
    [
      draftTaskIds, state.sessionId, resourceReuse, state.knowledgeBases, state.resourceSelection, agentNameSet, setKBs, setPersonaSelection, setResourceSelection,
      isLearning,
      attachments,
      historyReferencesPayload,
      isResearchMode,
      questionNotebookReferencesPayload,
      researchConfig,
      researchValidation,
      selectedAgent,
      selectedHistorySessions.length,
      selectedAgentSessions.length,
      selectedQuestionEntries.length,
      sendMessage,
      messageSent,
      queueMessage,
      retrying,
      shouldAutoScrollRef,
      isAnswering,
      subagentBudget,
      submitUserReply,
      t,
    ],
  );

  const handleConfirmOutline = useCallback(
    (
      outline: OutlineItem[],
      _topic: string,
      originalConfig?: Record<string, unknown> | null,
      originalSnapshot?: MessageRequestSnapshot | null,
    ) => {
      const config: Record<string, unknown> = {
        ...(originalConfig ?? {
          mode: researchConfig.mode,
          depth: researchConfig.depth,
        }),
        confirmed_outline: outline,
      };
      const requestSnapshotOverride: MessageRequestSnapshot | undefined =
        originalSnapshot
          ? {
              ...originalSnapshot,
              content: _topic,
              capability: "deep_research",
              config,
            }
          : undefined;
      sendMessage(
        _topic,
        originalSnapshot?.attachments ?? [],
        config,
        originalSnapshot?.historyReferences,
        {
          displayUserMessage: false,
          persistUserMessage: false,
          requestSnapshotOverride,
          bookReferences: originalSnapshot?.bookReferences,
        },
        originalSnapshot?.questionNotebookReferences,
        originalSnapshot?.persona,
      );
      shouldAutoScrollRef.current = true;
    },
    [researchConfig, sendMessage, shouldAutoScrollRef],
  );

  // Answering a mastery card starts the next turn rather than resuming a
  // paused one: posing the question ended its turn. The learner's pick is the
  // message (a bare "C" reads fine directly under the card that offered it),
  // and ``masteryAnswer`` tells the backend which question it settles so the
  // engine has the answer committed before the tutor reads anything.
  const answerMasteryQuestion = useCallback(
    (answer: { questionId: string; text: string; answers?: Array<{ questionId: string; text: string }> }) => {
      const text = answer.text.trim();
      // One live turn per path: submitting into a running one is refused, and
      // ``false`` reopens the card rather than surfacing that refusal.
      if (!text || isAnswering) return false;
      const sent = sendMessage(
        text,
        undefined,
        undefined,
        undefined,
        {
          masteryAnswer: {
            question_id: answer.questionId,
            text,
            ...(answer.answers ? { answers: Object.fromEntries(answer.answers.map((item) => [item.questionId, item.text])) } : {}),
          },
        },
      );
      shouldAutoScrollRef.current = true;
      return state.isOtherVersionRunning ? sent : true;
    },
    [isAnswering, sendMessage, shouldAutoScrollRef, state.isOtherVersionRunning],
  );

  // Declining one is the same kind of move, and has to be a turn for the same
  // reason: the engine holds one open question per path, so a question left
  // open is the one the tutor's next ``mastery_quiz`` re-presents. The message
  // says out loud what the learner did, so the transcript still reads.
  const skipMasteryQuestion = useCallback(
    (questionId: string) => {
      if (!questionId || isAnswering) return false;
      const sent = sendMessage(
        t("Let's skip this question."),
        undefined,
        undefined,
        undefined,
        { masterySkip: { question_id: questionId } },
      );
      shouldAutoScrollRef.current = true;
      return state.isOtherVersionRunning ? sent : true;
    },
    [isAnswering, sendMessage, shouldAutoScrollRef, state.isOtherVersionRunning, t],
  );

  const handleRegenerateMessage = useCallback(() => {
    regenerateLastMessage();
  }, [regenerateLastMessage]);

  const handleResendMessage = useCallback(() => {
    resendLastMessage();
  }, [resendLastMessage]);

  const handleToggleKB = useCallback(
    (name: string) => {
      const current = state.knowledgeBases;
      setKBs(
        current.includes(name)
          ? current.filter((kb) => kb !== name)
          : [...current, name],
      );
    },
    [setKBs, state.knowledgeBases],
  );

  // Real knowledge bases and connected subagents render as separate composer
  // controls even though both travel through the knowledge_bases request path.
  const kbOptions = useMemo(
    () => knowledgeBases.filter((kb) => kb.metadata?.type !== "subagent"),
    [knowledgeBases],
  );
  const agentOptions = useMemo(
    () =>
      knowledgeBases
        .filter((kb) => kb.metadata?.type === "subagent" && kb.metadata?.agent_kind !== "partner")
        .map((kb) => ({ name: kb.name, kind: kb.metadata?.agent_kind })),
    [knowledgeBases],
  );
  const selectedKbOnly = useMemo(
    () => state.knowledgeBases.filter((n) => !agentNameSet.has(n)),
    [state.knowledgeBases, agentNameSet],
  );
  const handleSelectAgent = useCallback(
    (name: string | null) => {
      // Single-select: clear any selected agent, then set the new one (if any).
      const withoutAgents = state.knowledgeBases.filter(
        (n) => !agentNameSet.has(n),
      );
      setKBs(name ? [...withoutAgents, name] : withoutAgents);
    },
    [setKBs, state.knowledgeBases, agentNameSet],
  );
  // Asking someone and handing the turn to someone exclude each other, and
  // so do the three ways of asking: one helper per turn.
  const handleAnswerBy = useCallback((value: string | null) => {
    setAnswerBy(value);
    if (value) handleSelectAgent(null);
  }, [handleSelectAgent, setAnswerBy]);

  // Honor `?agent=<name>` once its connection KB has loaded: preselect it so a
  // chat starts with the requested connected agent selected.
  useEffect(() => {
    if (sessionIdParam || state.sessionId) return;
    const requestedAgent = new URLSearchParams(routeSearch).get("agent");
    if (requestedAgent !== null) {
      pendingAgentRef.current = requestedAgent;
    }
    const name = pendingAgentRef.current;
    const agentKey = `${state.sessionKey}:${name ?? ""}`;
    if (!name || agentPreselectKeyRef.current === agentKey) return;
    if (!agentNameSet.has(name)) return;
    agentPreselectKeyRef.current = agentKey;
    pendingAgentRef.current = null;
    handleSelectAgent(name);
  }, [agentNameSet, handleSelectAgent, routeSearch, sessionIdParam, state.sessionId, state.sessionKey]);
  const handleSelectHistoryPicker = useCallback(() => {
    setShowHistoryPicker(true);
  }, []);
  const handleSelectAgentsPicker = useCallback(() => {
    setShowAgentsPicker(true);
  }, []);
  const handleSelectQuestionBankPicker = useCallback(() => {
    setShowQuestionBankPicker(true);
  }, []);
  const handleSelectPersonaPicker = useCallback(() => {
    // The @space "Persona" entry now opens the session persona selector.
    setPersonaSelectorOpen(true);
  }, []);
  const handleRemoveHistory = useCallback((sessionId: string) => {
    setSelectedHistorySessions((prev) =>
      prev.filter((item) => item.sessionId !== sessionId),
    );
  }, []);
  const handleRemoveAgent = useCallback((sessionId: string) => {
    setSelectedAgentSessions((prev) =>
      prev.filter((item) => item.sessionId !== sessionId),
    );
  }, []);
  const handleRemoveQuestion = useCallback((entryId: number) => {
    setSelectedQuestionEntries((prev) =>
      prev.filter((entry) => entry.id !== entryId),
    );
  }, []);
  const handleClearPersona = useCallback(() => {
    setPersonaSelection("");
  }, [setPersonaSelection]);

  const handleCloseHistoryPicker = useCallback(() => {
    setShowHistoryPicker(false);
    setSpaceMenuOpen(true);
  }, []);
  const handleApplyHistorySessions = useCallback(
    (sessions: SelectedHistorySession[]) => {
      setSelectedHistorySessions(sessions);
    },
    [],
  );
  const handleCloseAgentsPicker = useCallback(() => {
    setShowAgentsPicker(false);
    setSpaceMenuOpen(true);
  }, []);
  const handleApplyAgentSessions = useCallback(
    (sessions: SelectedHistorySession[]) => {
      setSelectedAgentSessions(sessions);
    },
    [],
  );
  const handleCloseQuestionBankPicker = useCallback(() => {
    setShowQuestionBankPicker(false);
    setSpaceMenuOpen(true);
  }, []);
  const handleApplyQuestionEntries = useCallback(
    (entries: SelectedQuestionEntry[]) => {
      setSelectedQuestionEntries(entries);
    },
    [],
  );

  const handleDownloadMarkdown = useCallback(() => {
    if (!state.messages.length) return;
    const title =
      state.messages
        .find((msg) => msg.role === "user")
        ?.content.trim()
        .slice(0, 80) || "Chat Session";
    downloadChatMarkdown(state.messages, { title });
  }, [state.messages]);

  const handleComposerSelectAgent = useCallback(
    (name: string | null) => {
      if (name) {
        setAnswerBy(null);
      }
      handleSelectAgent(name);
    },
    [handleSelectAgent, setAnswerBy],
  );
  const handleRefreshLLMOptions = useCallback(() => {
    void refreshLLMOptions({ force: true });
  }, [refreshLLMOptions]);
  const handleDraftTaskIdsChange = useCallback(
    (ids: string[]) =>
      setDraftTaskSelections((value) => ({ ...value, [state.sessionKey]: ids })),
    [state.sessionKey],
  );
  const handleAutoOpenViewer = useCallback(() => setViewerOpen(true), [setViewerOpen]);
  const composerInputHeader = useMemo(
    () =>
      retrying ? (
        <div className="flex items-center gap-2 px-4 pt-3 text-[12.5px]">
          <RotateCcw
            size={13}
            strokeWidth={1.8}
            aria-hidden="true"
            className="shrink-0 text-[var(--muted-foreground)]"
          />
          <span className="shrink-0 font-medium text-[var(--foreground)]">
            {t("Retrying this turn")}
          </span>
          <span className="min-w-0 flex-1 truncate text-[var(--muted-foreground)]">
            {t("The earlier attempt stays as a version you can switch back to.")}
          </span>
          <button
            type="button"
            aria-label={t("Cancel retry")}
            onClick={() => setRetryingTurn(null)}
            className="-mr-1 inline-flex size-5 shrink-0 items-center justify-center rounded-md text-[var(--muted-foreground)] transition hover:bg-[var(--muted)] hover:text-[var(--foreground)]"
          >
            <X size={12} />
          </button>
        </div>
      ) : undefined,
    [retrying, t],
  );
  const composerInputFooter = useMemo(() => {
    const showPersonaNote = Boolean(gradusLayout && personaNote && personaNote.at === messageCount);
    if (!showPersonaNote && state.queuedMessages.length === 0) return undefined;
    return (
      <>
        {showPersonaNote ? (
          <p className="tm-persona-note" role="status">
            {t("shell.persona.changed", { name: personaNote?.name || t("shell.persona.default") })}
          </p>
        ) : null}
        <QueuedMessages
          messages={state.queuedMessages}
          isStreaming={state.isStreaming}
          onWithdraw={withdrawQueuedMessage}
        />
      </>
    );
  }, [gradusLayout, messageCount, personaNote, state.isStreaming, state.queuedMessages, t, withdrawQueuedMessage]);
  const learningLeadSection = useMemo(
    () =>
      isLearning ? (
        <LearningPanel
          learning={learning}
          disabled={state.isStreaming || effectiveSessionLoading}
          onClose={closeViewerPanel}
        />
      ) : undefined,
    [closeViewerPanel, effectiveSessionLoading, isLearning, learning, state.isStreaming],
  );

  return (
    <ResourceReuseContext.Provider value={resourceReuse}>
    <QuizFollowupProvider>
      <GeogebraTabProvider>
        <ReaderTabProvider>
        <QuizFollowupBridge viewerPanelRef={viewerPanelRef} />
        <GeogebraTabBridge viewerPanelRef={viewerPanelRef} />
        <ReaderTabBridge
          viewerPanelRef={viewerPanelRef}
          onOpenPanel={openViewerPanel}
        />
        <SubagentTabWatcher
          messages={state.messages}
          viewerPanelRef={viewerPanelRef}
        />
        <div className="sr-only" role="status" aria-live="polite" aria-atomic="true">
          {replyAnnouncement}
        </div>
        <div
          ref={chatFocusRootRef}
          tabIndex={-1}
          className="relative h-full overflow-hidden focus:outline-hidden"
        >
          <div
            // When the preview drawer is open AND the viewport is wide enough,
            // push the chat content to the left by the drawer's width so the two
            // panels live side-by-side (matches Claude desktop). On smaller
            // screens the drawer overlays — squeezing a phone-width chat into
            // the remaining ~30 px would be useless. The actual padding +
            // transition lives in `chat-preview-shell` (globals.css) so we can
            // hand-tune it without fighting Tailwind's arbitrary-value parser.
            data-preview-open={previewSource ? "true" : "false"}
            data-viewer-open={viewerPanelOpen ? "true" : "false"}
            className="chat-preview-shell flex h-full flex-col overflow-hidden bg-[var(--background)]"
          >
            {/* 「聊天 / this conversation」 and the conversation's actions go
                up into the page bar; without one (phones, the classic layout)
                they stay in this row, which is then all that is left of it. */}
            <div className="dt-chat-head mx-auto flex w-full max-w-[960px] flex-wrap items-center justify-between gap-x-3 gap-y-1.5 px-6 pt-3 pb-0">
              <PageBarSlot name="instance" className="group/title min-w-0 flex flex-1 items-center gap-2">
                {titleInBar ? (
                  sessionTitleEditing ? (
                    <CrumbRename
                      value={sessionTitleDraft}
                      onChange={setSessionTitleDraft}
                      onCommit={() => void commitSessionTitleEdit()}
                      onCancel={cancelSessionTitleEdit}
                      disabled={sessionTitleSaving}
                      label={t("Session title")}
                    />
                  ) : (
                    <ChatLocation
                      sessionId={state.sessionId}
                      title={displaySessionTitle}
                      placeholder={!canRenameSession}
                      onRename={canRenameSession ? startSessionTitleEdit : undefined}
                      onNewChat={startNewChat}
                    />
                  )
                ) : (
                  <>
                    {sessionTitleEditing ? (
                      <input
                        ref={titleInputRef}
                        value={sessionTitleDraft}
                        onChange={(event) =>
                          setSessionTitleDraft(event.target.value)
                        }
                        onBlur={() => void commitSessionTitleEdit()}
                        onKeyDown={handleSessionTitleKeyDown}
                        disabled={sessionTitleSaving}
                        aria-label={t("Session title")}
                        className="dt-chat-title min-w-0 flex-1 rounded-xl border border-[var(--border)] bg-[var(--background)] px-3 py-1.5 font-sans text-[17px] font-semibold tracking-[-0.01em] text-[var(--foreground)] shadow-sm outline-hidden transition focus:border-[var(--ring)] focus:ring-2 focus:ring-[var(--ring)]/20 disabled:opacity-60"
                        maxLength={100}
                      />
                    ) : (
                      <Tooltip
                        className="min-w-0 max-w-full"
                        label={canRenameSession
                          ? t("Click to rename session")
                          : t("Start a conversation to rename")}
                        side="bottom"
                      >
                        <button
                          type="button"
                          onClick={startSessionTitleEdit}
                          disabled={!canRenameSession}
                          className="dt-chat-title inline-flex min-w-0 max-w-full items-center gap-2 rounded-xl px-2 py-1 text-left font-sans text-[17px] font-semibold tracking-[-0.01em] text-[var(--foreground)] transition hover:bg-[var(--muted)]/55 disabled:cursor-default disabled:hover:bg-transparent"
                        >
                          <span className="truncate">{displaySessionTitle}</span>
                          {canRenameSession ? (
                            <PenLine className="h-3.5 w-3.5 shrink-0 text-[var(--muted-foreground)] opacity-0 transition-opacity group-hover/title:opacity-100" />
                          ) : null}
                        </button>
                      </Tooltip>
                    )}
                  </>
                )}
                {sessionTitleSaving ? (
                  <span className="shrink-0 text-xs text-[var(--muted-foreground)]">
                    {t("Saving...")}
                  </span>
                ) : null}
                {sessionTitleError ? (
                  <span className="shrink-0 text-xs text-[var(--destructive)]">
                    {sessionTitleError}
                  </span>
                ) : null}
                {sessionArchived ? (
                  // Archiving from the header leaves the conversation open;
                  // this is where it says so, and the way back.
                  <span className="inline-flex shrink-0 items-center gap-1.5 text-[12px] text-[var(--muted-foreground)]">
                    <Archive size={12} strokeWidth={1.8} aria-hidden="true" />
                    {t("Archived")}
                    <span aria-hidden="true">·</span>
                    <button
                      type="button"
                      onClick={restoreArchivedSession}
                      className="rounded font-medium text-[var(--foreground)] underline-offset-2 hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--ring)]"
                    >
                      {t("Restore")}
                    </button>
                  </span>
                ) : null}
                {gradusLayout ? (
                  <CourseChip
                    // The route's conversation, never the adapter's: right
                    // after /chat/a → /chat/b the adapter still holds a, and
                    // the chip must not act on it. Locked until they agree.
                    sessionId={sessionIdParam || null}
                    disabled={
                      state.isStreaming ||
                      effectiveSessionLoading ||
                      sessionLoadFailed ||
                      Boolean(sessionIdParam && state.sessionId !== sessionIdParam)
                    }
                    refreshKey={state.isStreaming ? "busy" : "idle"}
                    // A new learning conversation opened in a course names it.
                    pathId={isLearning ? state.masteryPathId : null}
                    // A new conversation starts in the chosen course in
                    // learning mode, in place; choosing that course
                    // again takes it back out to an ordinary chat.
                    onStartInCourse={(course) => {
                      enterLearning({ pathId: course.path_id });
                      setPersonaSelection("");
                    }}
                    onClearNew={leaveLearning}
                    // Filed under a course, a learning conversation's next
                    // turns carry that course's path.
                    onBound={(course) => {
                      if (isLearning) setMasteryPathId(course.path_id);
                    }}
                    onRemoved={leaveCourse}
                  />
                ) : isLearning ? (
                  // The classic layout's course entry for learning mode.
                  <CourseHeaderEntry
                    sessionId={learning.courseSessionId}
                    view={learning.courseView}
                    disabled={state.isStreaming || effectiveSessionLoading}
                    className="shrink-0"
                  />
                ) : null}
              </PageBarSlot>
              <PageBarSlot name="actions" className="flex shrink-0 items-center gap-0.5">
                {/* Customising the page hides modes and controls the Gradus composer does not have. */}
                {gradusLayout ? null : (
                  <PageCustomizeButton page="chat" capabilities={visibleCapabilities} compact />
                )}
                {hasMessages ? (
                  <HeaderActionButton
                    onClick={openFind}
                    active={findOpen}
                    icon={Search}
                    label={t("Find in this conversation")}
                    title={t("Find in this conversation")}
                    shortcut={SHORTCUTS.find}
                  />
                ) : null}
                <HeaderActionButton
                  onClick={() => viewerPanelRef.current?.openMarkdownNoteTab()}
                  icon={NotebookPen}
                  label={t("Markdown note")}
                  title={t("Write Markdown in chat")}
                />
                <HeaderActionButton
                  onClick={toggleViewerPanel}
                  active={viewerPanelOpen}
                  icon={PanelRight}
                  label={t("Activity")}
                  title={t("Session activity, attachments & previews")}
                />
                <ChatSessionMenu
                  sessionId={state.sessionId}
                  workspaceId={sessionStoreId}
                  row={sessionOrganization}
                  title={displaySessionTitle}
                  workspaces={workspaces}
                  live={state.isStreaming}
                  canExport={state.messages.length > 0}
                  onExport={handleDownloadMarkdown}
                  onRename={startSessionTitleEdit}
                  onOrganized={applySessionOrganization}
                  onMoved={handleSessionMoved}
                  onDeleted={handleSessionDeleted}
                />
              </PageBarSlot>
            </div>
            <div className="flex w-full flex-1 min-h-0 flex-col">
              {effectiveSessionLoading || sessionLoadFailed ? (
                <div className="flex w-full flex-1 min-h-0 justify-center px-6">
                  <div className="h-full w-full max-w-[960px]">
                    <SessionLoadingView
                      onCancel={cancelSessionLoad}
                      failed={sessionLoadFailed}
                      onRetry={retrySessionLoad}
                    />
                  </div>
                </div>
              ) : !hasMessages ? (
                // Clipped rather than pushed under the header when a short
                // window leaves the greeting no room.
                <div className="flex w-full flex-1 min-h-0 items-end justify-center overflow-hidden pb-14 animate-fade-in px-6">
                  <div className="w-full max-w-[960px] flex items-center justify-center gap-4">
                    {/* Gradus shows its wordmark, the same in every language. */}
                    {gradusLayout ? (
                      <h1 className="tm-chat-wordmark">
                        <Wordmark />
                      </h1>
                    ) : (
                      <h1 className="font-sans text-[40px] font-medium leading-[1.1] tracking-[-0.015em] text-[var(--foreground)]">
                        {t(welcomeGreeting)}
                      </h1>
                    )}
                  </div>
                </div>
              ) : (
                // Positioned wrapper spanning exactly the scrollport, so the
                // turn navigator can overlay the left gutter without living
                // inside the masked scroll container (its top/bottom fade
                // would clip the rail's ends).
                <div className="relative flex w-full flex-1 min-h-0 flex-col">
                  <div
                    ref={messagesContainerRef}
                    data-chat-scroll-root="true"
                    aria-busy={state.isStreaming || undefined}
                    onScroll={handleMessagesScroll}
                    onClick={handleMessagesClick}
                    onCopy={handleMessagesCopy}
                    onMouseUp={handleMessagesSelection}
                    onKeyUp={handleMessagesSelection}
                    // `both-edges` reserves the scrollbar gutter on both sides so
                    // the inner mx-auto column centers on the same axis as the
                    // header and composer (siblings outside this scrollport) on
                    // classic-scrollbar platforms; plain `stable` would shift it
                    // ~half a scrollbar-width left of them.
                    className={`w-full flex-1 min-h-0 overflow-y-auto [scrollbar-gutter:stable_both-edges] ${hasMessages ? "pt-6" : "pt-2 pb-6"}`}
                    style={
                      hasMessages
                        ? (() => {
                            // The bottom 40 px of the messages area fades to
                            // transparent so content "dissolves" into the composer
                            // gutter. Without enough bottom padding, the fade
                            // overlaps the last assistant paragraph and looks like
                            // a stuck scroll — the user reaches scrollHeight but
                            // can still see only a faded sliver of text. paddingBottom
                            // is sized so the fade falls over empty space.
                            const maskImage =
                              "linear-gradient(to bottom, transparent 0px, #000 32px, #000 calc(100% - 40px), transparent 100%)";
                            return {
                              paddingBottom: "48px",
                              WebkitMaskImage: maskImage,
                              maskImage,
                            };
                          })()
                        : undefined
                    }
                  >
                    <div
                      data-chat-column="true"
                      className="mx-auto w-full max-w-[960px] space-y-9 px-6"
                    >
                      {isLearning ? (
                        <LearningTranscriptLead
                          learning={learning}
                          messages={state.messages}
                          isStreaming={state.isStreaming}
                        />
                      ) : null}
                      <ChatMessageList
                        ref={messageListRef}
                        courseProposalLive={isLearning ? learning.liveProposals : undefined}
                        courseProposalUpdates={isLearning ? state.courseProposalUpdates : undefined}
                        // A learning conversation runs one loop: no mode badge.
                        showModeBadge={!isLearning}
                        messages={state.messages}
                        isStreaming={isAnswering}
                        isConversationBusy={state.isStreaming || state.isOtherVersionRunning}
                        sessionId={state.sessionId}
                        // A new conversation takes another key once it is saved, and remembers the
                        // one it began with.
                        conversationKey={state.boundFromKey ?? state.sessionKey}
                        language={state.language}
                        onCopyAssistantMessage={copyAssistantMessage}
                        revealActions={gradusLayout}
                        assistantActions={gradusLayout ? gradusReplyActions : undefined}
                        onRegenerateMessage={handleRegenerateMessage}
                        canResendLastTurn={state.lastTurnFailed}
                        onResendLastTurn={handleResendMessage}
                        onRetryTurn={handleRetryTurn}
                        onConfirmOutline={handleConfirmOutline}
                        onPreviewAttachment={handlePreviewMessageAttachment}
                        onOpenConsultation={(events) => {
                          const meta = events[0]?.metadata ?? {};
                          const key = String(meta.turn_id || meta.call_id || meta.trace_id || "");
                          if (key) viewerPanelRef.current?.openSubagentTab(
                            key, String(meta.subagent_name || t("Subagent")), events, true,
                          );
                        }}
                        onDeleteTurn={handleDeleteTurn}
                        onDiscardFailedSubmission={discardFailedSubmission}
                        onRetryFailedSubmission={retryFailedSubmission}
                        selectedBranches={state.selectedBranches}
                        onEditMessage={editMessage}
                        unsentEdit={state.unsentEdit}
                        onForgetUnsentEdit={forgetUnsentEdit}
                        onSwitchBranch={switchBranch}
                        onSubmitUserReply={submitUserReply}
                        onAnswerMasteryQuestion={answerMasteryQuestion}
                        onSkipMasteryQuestion={skipMasteryQuestion}
                        onChallengeMasteryQuestion={(questionId) => handleSend(t('Please review assessment {{questionId}} against its original source evidence. If it is unsupported, invalidate it and recompute learning state. Do not grant mastery merely because I challenged it.', { questionId }))}
                        onLoadMessageTrace={(messageId) =>
                          state.sessionId
                            ? loadMessageTrace(state.sessionId, messageId)
                            : Promise.resolve()
                        }
                        onReleaseMessageTrace={(messageId) => {
                          if (state.sessionId) {
                            releaseMessageTrace(state.sessionId, messageId);
                          }
                        }}
                        availableKbNames={
                          knowledgeBasesLoaded ? availableKbNames : undefined
                        }
                        kbDisplayNames={
                          knowledgeBasesLoaded
                            ? isLearning
                              ? { ...kbDisplayNames, ...learning.kbDisplayNames }
                              : kbDisplayNames
                            : undefined
                        }
                        threadsByMessageId={threadsByMessageId}
                        onOpenThread={openMessageThread}
                        onDeleteThread={deleteMessageThread}
                        onDetachThread={detachMessageThread}
                      />
                      {isLearning ? <LearningTranscriptTail learning={learning} /> : null}
                      <div
                        ref={messagesEndRef}
                        className="h-px w-full shrink-0"
                      />
                    </div>
                  </div>
                  {selectedPassage ? (
                    <SelectionActions
                      anchor={selectedPassage.anchor}
                      agents={agentOptions}
                      onAddToChat={addSelectedPassageToChat}
                      onAsk={askAboutSelectedPassage}
                      onDismiss={dismissSelectedPassage}
                    />
                  ) : null}
                  {findOpen ? (
                    <ChatFindBar
                      messages={state.messages}
                      selectedBranches={state.selectedBranches}
                      onJump={jumpToTurn}
                      onClose={closeFind}
                      focusRequest={findFocusRequest}
                    />
                  ) : null}
                  {!isAtBottom ? (
                    <div className="absolute bottom-4 left-1/2 z-20 -translate-x-1/2">
                      <IconButton
                        label={t("Jump to latest")}
                        icon={
                          <ArrowDown
                            size={16}
                            strokeWidth={1.8}
                            aria-hidden="true"
                          />
                        }
                        size="sm"
                        tooltipSide="top"
                        onClick={resumeFollowingLatest}
                        className="rounded-full border border-[var(--border)] bg-[var(--popover)] shadow-[0_8px_24px_-14px_var(--overlay)]"
                      />
                    </div>
                  ) : null}
                  <TurnNavigator
                    entries={chatOutline}
                    scrollRootRef={messagesContainerRef}
                    onJump={jumpToTurn}
                    onJumpToBottom={resumeFollowingLatest}
                  />
                </div>
              )}

              {/* Submission failure banner (#1594): the server never received
                 the message, so the error belongs next to the composer — not
                 rendered as an assistant reply — with the message's text kept
                 above, marked unsent, and retryable. */}
              {state.submissionFailed ? (
                <div
                  role="alert"
                  data-submission-error="true"
                  className="mx-auto w-full max-w-[960px] px-6 pb-1"
                >
                  <div className="flex w-full items-center gap-2 rounded-xl border border-[var(--destructive)]/30 bg-[var(--destructive)]/5 px-3 py-2">
                    <AlertCircle
                      className="h-4 w-4 shrink-0 text-[var(--destructive)]"
                      aria-hidden="true"
                    />
                    <span className="min-w-0 flex-1 text-[12px] leading-[1.5] text-[var(--foreground)]">
                      {state.submissionNotSaved
                        ? t("This unsent message could not be saved in your browser. Copy it before leaving this page.")
                        : state.submissionNeedsReview
                        ? t("Message text was saved, but its attachments or settings could not be restored. Copy it and send again.")
                        : t("This message was not sent. Please send it again.")}
                    </span>
                    {!state.submissionNeedsReview ? (
                      <button
                        type="button"
                        onClick={handleResendMessage}
                        className="shrink-0 rounded-md px-2 py-1 text-[11.5px] font-medium text-[var(--foreground)] hover:bg-[var(--muted)]"
                      >
                        {t("Resend")}
                      </button>
                    ) : null}
                  </div>
                </div>
              ) : null}
              <ChatComposer
                customizable
                // Learning mode runs one loop, the tutor: no action menu.
                showCapabilityChip={!isLearning}
                gradus={gradusComposer}
                composerRef={composerRef}
                capMenuRef={capMenuRef}
                capBtnRef={capBtnRef}
                spaceMenuRef={spaceMenuRef}
                spaceBtnRef={spaceBtnRef}
                dragCounter={dragCounter}
                dragging={dragging}
                capMenuOpen={capMenuOpen}
                workspaceId={state.workspaceId || ""}
                draftSessionId={draft.sessionId}
                draftConversation={draft.number}
                isOpening={effectiveSessionLoading || sessionLoadFailed}
                composeTab={composeTab}
                composeTabHost={composeTabHost}
                onOpenComposeTab={openComposeTab}
                onCloseComposeTab={closeComposeTab}
                onCloseComposePanel={closeViewerPanel}
                spaceMenuOpen={spaceMenuOpen}
                hasMessages={hasMessages}
                pinned={effectiveSessionLoading || sessionLoadFailed}
                attachments={attachments}
                preparingAttachments={preparingAttachments}
                conversationEpoch={conversationEpoch}
                attachmentError={attachmentError}
                attachmentProcessing={attachmentProcessing}
                activeCap={activeCap}
                knowledgeBases={isLearning ? [] : kbOptions}
                connectedAgents={agentOptions}
                selectedAgent={selectedAgent}
                onSelectAgent={handleComposerSelectAgent}
        answerBy={answerBy}
        onAnswerByChange={handleAnswerBy}
                subagentBudget={subagentBudget}
                onSubagentBudgetChange={setSubagentBudget}
                llmOptions={llmOptions}
                activeLLMDefault={activeLLMDefault}
                llmSelection={state.llmSelection}
                llmOptionsLoading={llmOptionsLoading}
                llmOptionsError={llmOptionsError}
                onRefreshLLMOptions={handleRefreshLLMOptions}
                contextBudget={contextBudget}
                selectedHistorySessions={selectedHistorySessions}
                selectedAgentSessions={selectedAgentSessions}
                selectedQuestionEntries={selectedQuestionEntries}
                selectedPersona={null}
                selectedKnowledgeBases={isLearning ? [] : selectedKbOnly}
                isStreaming={isAnswering}
                prepareSend={prepareSend}
                capabilityNeedsConfig={capabilityNeedsConfig}
                capabilityConfigConfirmed={capabilityConfigConfirmed}
                onRequestConfigConfirm={ensureActivityPanelOpen}
                capabilities={isLearning ? NO_CAPABILITIES : visibleCapabilities}
                onSetCapMenuOpen={setCapMenuOpen}
                onSetSpaceMenuOpen={setSpaceMenuOpen}
                onToggleKB={handleToggleKB}
                onSelectLLM={setLLMSelection}
                taskSessionId={state.sessionId}
                draftTaskIds={draftTaskIds}
                onDraftTaskIdsChange={handleDraftTaskIdsChange}
                onTasksLinked={ensureActivityPanelOpen}
                onSelectHistoryPicker={handleSelectHistoryPicker}
                onSelectAgentsPicker={handleSelectAgentsPicker}
                onSelectQuestionBankPicker={handleSelectQuestionBankPicker}
                onSelectPersonaPicker={handleSelectPersonaPicker}
                onClearPersona={handleClearPersona}
                personaSelection={state.personaSelection}
                onPersonaSelectionChange={setPersonaSelection}
                personaSelectorOpen={personaSelectorOpen}
                onPersonaSelectorOpenChange={setPersonaSelectorOpen}
                resourceCatalog={resourceCatalog}
                resourceSelection={state.resourceSelection}
                onResourceSelectionChange={setResourceSelection}
                createTarget={state.createTarget}
                onCreateTargetChange={setCreateTarget}
                onSend={handleSend}
                awaitingUserReply={awaitingUserReply}
                onRemoveAttachment={removeAttachment}
                onPreviewAttachment={handlePreviewPendingAttachment}
                onRemoveHistory={handleRemoveHistory}
                onRemoveAgent={handleRemoveAgent}
                onRemoveQuestion={handleRemoveQuestion}
                onDragEnter={handleDragEnter}
                onDragLeave={handleDragLeave}
                onDragOver={handleDragOver}
                onDrop={handleDrop}
                onPaste={handlePaste}
                onAddFiles={handleAddFiles}
                onRestoreAttachments={handleRestoreAttachments}
                onSelectCapability={handleSelectCapability}
                onCancelStreaming={cancelStreamingTurn}
                prefillInputRef={prefillInputRef}
                sendAsMessageRef={sendAsMessageRef}
                focusInputRef={focusComposerRef}
                queueWhileStreaming
                inputHeader={composerInputHeader}
                inputFooter={composerInputFooter}
                inputPlaceholder={composerPlaceholder}
              />
              <div
                aria-hidden="true"
                data-composer-spacer
                className="shrink-0"
                style={{
                  flexGrow: hasMessages || effectiveSessionLoading || sessionLoadFailed ? 0 : 1.4,
                  ...(effectiveSessionLoading || sessionLoadFailed
                    ? {}
                    : { transition: `flex-grow 650ms ${COMPOSER_SLIDE_EASING}` }),
                }}
              />
            </div>
            {gradusLayout ? (
              <>
                <HistoryReferencePanel
                  open={showHistoryPicker}
                  onClose={handleCloseHistoryPicker}
                  onApply={handleApplyHistorySessions}
                  anchorRef={composerRef}
                  currentSessionId={state.sessionId}
                />
                <QuestionBankReferencePanel
                  open={showQuestionBankPicker}
                  initialSelected={selectedQuestionEntries}
                  onClose={handleCloseQuestionBankPicker}
                  onApply={handleApplyQuestionEntries}
                  anchorRef={composerRef}
                />
              </>
            ) : null}
            {gradusLayout ? null : (
              <HistorySessionPicker
                open={showHistoryPicker}
                onClose={handleCloseHistoryPicker}
                onApply={handleApplyHistorySessions}
              />
            )}
            <MyAgentsPicker
              open={showAgentsPicker}
              onClose={handleCloseAgentsPicker}
              onApply={handleApplyAgentSessions}
            />
            {gradusLayout ? null : (
              <QuestionBankPicker
                open={showQuestionBankPicker}
                initialSelected={selectedQuestionEntries}
                onClose={handleCloseQuestionBankPicker}
                onApply={handleApplyQuestionEntries}
              />
            )}
            <FilePreviewDrawer
              open={previewSource !== null}
              source={shownPreview}
              onClose={handleClosePreview}
            />
            {gradusLayout ? (
              // Where the panel overlays the conversation (between phone and
              // wide widths), the page behind it dims and a tap on it closes
              // the panel. Always mounted so it fades with the panel's slide;
              // shown only at those widths (tm.css).
              <div
                className="tm-panel-scrim"
                data-open={viewerPanelOpen && previewSource === null ? "true" : "false"}
                aria-hidden
                onClick={closeViewerPanel}
              />
            ) : null}
            <SessionViewerPanel
              defaultWidth={gradusLayout ? GRADUS_PANEL_WIDTH : undefined}
              taskDraftIds={draftTaskIds}
              onTaskDraftChange={handleDraftTaskIdsChange}
              ref={viewerPanelRef}
              open={viewerPanelOpen && previewSource === null}
              sessionId={state.sessionId}
              // While the address's conversation loads, the state still holds an
              // empty draft; its key would drop the reader the address restored.
              sessionKey={state.sessionId ? state.sessionKey : (sessionIdParam ?? state.sessionKey)}
              reboundFromKey={state.boundFromKey ?? null}
              conversation={viewerConversation}
              workspaceId={sessionStoreId}
              threads={threads}
              resourceCatalog={resourceCatalog}
              agents={agentOptions}
              activity={sessionActivity}
              configSection={capabilityConfigSection}
              onComposeTabStateChange={setComposeTab}
              composeTabHostRef={setComposeTabHost}
              onClose={closeViewerPanel}
              onAutoOpen={handleAutoOpenViewer}
              // Learning mode's section: the course outline with progress and
              // the conversation type, or "not in a course yet".
              leadSection={learningLeadSection}
            />
            {isLearning ? <LearningCelebration learning={learning} /> : null}
            <LearningRequestWatcher onChange={handleLearningRequest} />
            <Suspense fallback={null}>
              <ChatSearchParamsSync onSearchChange={handleRouteSearchChange} />
            </Suspense>
          </div>
        </div>
        </ReaderTabProvider>
      </GeogebraTabProvider>
    </QuizFollowupProvider>
    </ResourceReuseContext.Provider>
  );
}

function ChatSearchParamsSync({
  onSearchChange,
}: {
  onSearchChange: (search: string) => void;
}) {
  const searchParams = useSearchParams();
  const search = searchParams.toString();
  useEffect(() => {
    onSearchChange(search ? `?${search}` : "");
  }, [search, onSearchChange]);
  return null;
}

/**
 * Bridges the SessionViewerPanel's imperative ``openQuizFollowupTab`` into
 * the QuizFollowupController so descendants (QuizViewer) can call
 * ``controller.openFollowupTab(...)`` without prop-drilling the panel ref
 * through several layers of components.
 */
function QuizFollowupBridge({
  viewerPanelRef,
}: {
  viewerPanelRef: React.MutableRefObject<SessionViewerPanelHandle | null>;
}) {
  const controller = useQuizFollowupController();
  useEffect(() => {
    controller.setOpenTabHandler((ctx) => {
      viewerPanelRef.current?.openQuizFollowupTab(ctx);
    });
    return () => controller.setOpenTabHandler(null);
  }, [controller, viewerPanelRef]);
  return null;
}

/**
 * Same shape as QuizFollowupBridge, for the GeoGebra-tab opener exposed
 * to in-message CTAs (the ``ggbscript`` markdown fence becomes a card
 * that calls ``controller.openTab(...)`` here).
 */
function GeogebraTabBridge({
  viewerPanelRef,
}: {
  viewerPanelRef: React.MutableRefObject<SessionViewerPanelHandle | null>;
}) {
  const controller = useGeogebraTabOpener();
  useEffect(() => {
    if (!controller) return;
    controller.setOpenHandler((payload) => {
      viewerPanelRef.current?.openGeogebraTab(payload);
    });
    return () => controller.setOpenHandler(null);
  }, [controller, viewerPanelRef]);
  return null;
}

/**
 * Knowledge-base citations open the reader beside the conversation. On phones
 * the same click goes to the full-screen reader, because a 440px side column
 * has nowhere to sit.
 */
export function ReaderTabBridge({
  viewerPanelRef,
  onOpenPanel,
}: {
  viewerPanelRef: React.MutableRefObject<SessionViewerPanelHandle | null>;
  onOpenPanel: () => void;
}) {
  const controller = useReaderTabOpener();
  useEffect(() => {
    if (!controller) return;
    controller.setOpenHandler((target) =>
      CitationNavigation.openReader(target, {
        narrow: CitationNavigation.isNarrowViewport(),
        openBesideConversation: () => {
          // The panel is lazily loaded: while it has no handle, no reader tab
          // exists to open. Report that so the marker keeps its own href and
          // the click lands on the full reader route.
          const panel = viewerPanelRef.current;
          if (!panel || !target.bookId) return false;
          onOpenPanel();
          panel.openReaderTab(target);
          return true;
        },
        navigate: (href) => window.location.assign(href),
      }),
    );
    controller.setWebOpenHandler((url) => {
      // The panel covers the conversation on a narrow screen, so the web tab
      // simply opens there instead of leaving the chat.
      const panel = viewerPanelRef.current;
      if (!panel) return false;
      onOpenPanel();
      panel.openWebTab(url);
      return true;
    });
    return () => {
      controller.setOpenHandler(null);
      controller.setWebOpenHandler(null);
    };
  }, [controller, onOpenPanel, viewerPanelRef]);
  return null;
}

/**
 * Watches the turn's messages for connected-subagent runs and mirrors each
 * (grouped by the consult's call id) into its own side-viewer tab — opening +
 * focusing the panel when a consult starts, then live-refreshing as the
 * agent's native events stream in. Keeps the chat trace compact while the full
 * run shows in the sidebar.
 */
function SubagentTabWatcher({
  messages,
  viewerPanelRef,
}: {
  messages: { events?: StreamEvent[] }[];
  viewerPanelRef: React.MutableRefObject<SessionViewerPanelHandle | null>;
}) {
  useEffect(() => {
    // Group by turn so all of one turn's consults (DeepTutor may ask the agent
    // several questions in a row, each its own tool call) land in one tab as a
    // single running dialogue; fall back to the call id when no turn is set.
    const groups = new Map<string, { label: string; events: StreamEvent[] }>();
    for (const msg of messages) {
      for (const ev of msg.events ?? []) {
        const meta = (ev.metadata ?? {}) as Record<string, unknown>;
        if (meta.trace_kind !== "subagent_event") continue;
        const key = String(meta.turn_id || meta.call_id || meta.trace_id || "");
        if (!key) continue;
        const existing = groups.get(key);
        const label = String(
          meta.subagent_name || existing?.label || "Subagent",
        );
        if (existing) {
          existing.label = label;
          existing.events.push(ev);
        } else {
          groups.set(key, { label, events: [ev] });
        }
      }
    }
    for (const [key, group] of groups) {
      viewerPanelRef.current?.openSubagentTab(key, group.label, group.events);
    }
  }, [messages, viewerPanelRef]);
  return null;
}
