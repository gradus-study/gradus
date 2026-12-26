"use client";
// Modified by the Gradus project, 2026.

import {
  memo,
  type ComponentProps,
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  useSyncExternalStore,
  type ReactNode,
  type RefObject,
} from "react";
import {
  conversationDraftLocation,
  currentWorkspaceDraftLocation,
  saveWorkspaceDraft,
  readWorkspaceDraft,
  type DraftAttachment,
  type WorkspaceDraft,
  type WorkspaceDraftLocation,
} from "@/lib/workspace-drafts";
import { mergeDraftText } from "@/lib/editor/composerDraft";
import { onRecoveryPrincipalChange, pageAccountChanges } from "@/lib/recovery-principal";
import {
  hasThumbnail,
  pendingFile,
  type PendingAttachment,
  pendingPreviewUrl,
  pendingUpload,
  toDraftAttachment,
} from "@/features/chat/controllers/pending-attachments";
import { retryUpload, type UploadState } from "@/features/chat/controllers/uploads";
import { useUploads } from "@/features/chat/controllers/use-uploads";
import { useSendAfterStop } from "@/features/chat/controllers/useSendAfterStop";
import { useSendAfterUploads } from "@/features/chat/controllers/useSendAfterUploads";
import { COMPOSER_SLIDE_EASING } from "@/lib/chat-opening";
import {
  ArrowUp,
  Bot,
  Check,
  ChevronDown,
  ChevronRight,
  ClipboardList,
  Database,
  Loader2,
  MessageSquare,
  Mic,
  Paperclip,
  PencilRuler,
  Plug,
  Sparkles,
  Square,
  UserRound,
  Wand2,
} from "lucide-react";
import {
  ATTACHMENT_ACCEPT,
} from "@/lib/doc-attachments";
import { useTranslation } from "react-i18next";

import type { SelectedHistorySession } from "@/components/chat/HistorySessionPicker";
import type { SelectedQuestionEntry } from "@/components/chat/QuestionBankPicker";
import type { LLMSelection } from "@/features/chat/model/protocol";
import type { LLMOption } from "@/lib/llm-options";
import ChatSpaceMenu from "@/components/chat/space/ChatSpaceMenu";
import ContextBudgetChip, { type ContextBudget } from "./ContextBudgetChip";
import ComposerResources, {
  type ComposerResourceItem,
} from "./ComposerResources";
import KnowledgeSelector from "./KnowledgeSelector";
import ModelSelector from "./ModelSelector";
import styles from "./ChatComposer.module.css";
import { ComposerTray, type TrayCreate, type TrayMode } from "./ComposerTray";
import type { AnswerModeProps, AgentLinkProps } from "./AnswerModeMenu";
import type { LeadToken } from "./ComposerLead";
import { modeIcon } from "./ComposerIcons";
import type { ComposerResourceCatalog } from "@/hooks/useComposerResources";
import type { ResourceSelection } from "@/features/chat/ChatStateAdapter";
import { CREATE_KINDS, isCreationKind } from "@/lib/creations";

import TaskLinkSelector from "@/components/tasks/TaskLinkSelector";
import { useTaskBoard } from "@/lib/task-board-store";
import { sessionTaskLinks } from "@/lib/task-board-api";

type SpaceSelectionCounts = {
  attachments: number;
  knowledge: number;
  chatHistory: number;
  myAgents: number;
  questionBank: number;
  persona: number;
};
import type { ContextTreeItem } from "./ContextReferenceTree";
import SelectedResources from "./SelectedResources";
import { knowledgeBaseRef, libraryRefName } from "@/lib/knowledge-helpers";
import { ComposerInput, type ComposerInputHandle } from "./ComposerInput";
import type { ComposeTabState } from "./ComposeTabContext";
import { useVoiceRecorder } from "@/hooks/useVoiceRecorder";
import type { CapabilityDef } from "@/features/capabilities/presentation";
import AttachmentProcessingStatus from "./AttachmentProcessingStatus";
import ComposerUploads, { type UploadProblem } from "./ComposerUploads";
import { QuotedPassage } from "./QuotedPassage";
import { isQuoteAttachment, quoteText } from "@/lib/quote-attachments";
import type { AttachmentProcessingItem } from "@/features/chat/selectors/attachment-processing";
import Tooltip from "@/shared/ui/Tooltip";
import { useCapabilityLabel } from "@/features/ui-layout/tokens";
import { usePageCustomization } from "@/context/PageCustomizationContext";
import { useUiLayout } from "@/hooks/useUiLayout";
import {
  GradusControls,
  TeachingModel,
  type GradusComposerOptions,
} from "@/features/ui-layout/tm/composer/ComposerControls";

interface KnowledgeBase {
  name: string;
}

/** One row in the capability picker — shared by the built-in list and the
 *  "More" flyout so both render identically. */
function CapMenuItem({
  cap,
  selected,
  onSelect,
}: {
  cap: CapabilityDef;
  selected: boolean;
  onSelect: (value: string) => void;
}) {
  const { t } = useTranslation();
  const capabilityLabel = useCapabilityLabel();

  const Icon = cap.icon;
  return (
    <button
      type="button"
      onClick={() => onSelect(cap.value)}
      className={`flex w-full items-center gap-2.5 px-3 py-1.5 text-left transition-colors active:bg-[var(--muted)]/70 ${
        selected ? "bg-[var(--primary)]/[0.06]" : "hover:bg-[var(--muted)]/45"
      }`}
    >
      <Icon
        size={15}
        strokeWidth={1.7}
        className={`shrink-0 ${selected ? "text-[var(--primary)]" : "text-[var(--muted-foreground)]"}`}
      />
      <div className="min-w-0 flex-1">
        <div className="truncate text-[12.5px] font-medium leading-snug text-[var(--foreground)]">
          {capabilityLabel(cap)}
        </div>
        <div className="truncate text-[11px] leading-snug text-[var(--muted-foreground)]">
          {t(cap.description)}
        </div>
      </div>
      {selected && (
        <Check
          size={14}
          strokeWidth={2}
          className="shrink-0 text-[var(--primary)]"
        />
      )}
    </button>
  );
}

/** Write into the composer; `keep` leaves what is already there after the new text. */
export type PrefillInput = (text: string, options?: { keep?: boolean }) => void;

/**
 * Send a refused answer as a message of its own, with the files of the composer. False when it
 * went back into the box and the student has to send it.
 */
export type SendAsMessage = (text: string) => boolean;

/** A second click this soon belongs to the first: it must not take back what that one sent. */
const DOUBLE_CLICK_MS = 500;

/**
 * The composer's primary action is a single control that spans the whole
 * turn — send, working, stop — rather than two buttons that swap places at
 * the moment of the click. These are its four states; only the skin changes.
 */
type SendState = "idle" | "blocked" | "ready" | "streaming";

/**
 * `idle` keeps a legible glyph on a hairline ring instead of fading the whole
 * button down: a translucent arrow on an equally translucent fill left the
 * arrow invisible in every theme. Readiness is carried by colour (neutral →
 * primary), not by opacity.
 *
 * Translucency goes through `color-mix` rather than Tailwind's `/NN` opacity
 * modifier. Tailwind 3 can only apply that modifier to colours it can split
 * into channels, so `bg-[var(--primary)]/90` — where the variable holds a hex
 * literal — compiles to nothing at all. `hover:ring-[5px]` and the lift carry
 * the hover state here; the fill deliberately doesn't shift, which also keeps
 * it from having to mix in a direction that reads right on all four themes.
 */
const SEND_STATE_CLASS: Record<SendState, string> = {
  idle: "cursor-default text-[var(--muted-foreground)] ring-1 ring-inset ring-[var(--border)]",
  // The glyph goes to `--foreground`, not `--primary-foreground`: this fill is
  // a wash of `--muted-foreground` and therefore sits near the background, so
  // only the foreground colour is guaranteed to read against it on all four
  // themes. (Inherited as `--primary-foreground`, which was white on pale grey
  // — invisible — but never showed because the old `/30` compiled to nothing.)
  blocked:
    "bg-[color-mix(in_srgb,var(--muted-foreground)_30%,transparent)] text-[var(--foreground)] hover:bg-[color-mix(in_srgb,var(--muted-foreground)_45%,transparent)]",
  ready:
    "bg-[var(--primary)] text-[var(--primary-foreground)] ring-[3px] ring-[color-mix(in_srgb,var(--primary)_18%,transparent)] hover:-translate-y-px hover:ring-[5px]",
  streaming: "bg-[var(--primary)] text-[var(--primary-foreground)]",
};

/** What this page knows about the stored draft of the conversation in the box. */
interface DraftState {
  /** It is in the box. */
  restored: boolean;
  /** It could not be read. */
  failed: boolean;
  /** What was stored then, once it could be. */
  base?: WorkspaceDraft;
  /** The box was changed before it arrived. */
  interacted: boolean;
  /** The box differs from it. */
  dirty: boolean;
  /** Messages that went out before it arrived. */
  sent: string[];
}

const newDraftState = (): DraftState => ({
  restored: false, failed: false, interacted: false, dirty: false, sent: [],
});

/** A stored draft without words that have gone out since; its files have not. */
const withoutSent = <T extends WorkspaceDraft | undefined>(draft: T, { sent }: DraftState): T =>
  draft && sent.some((message) => message.includes(draft.text.trim()))
    ? { ...draft, text: "" }
    : draft;

const AccountComposer = memo(function AccountComposer({
  taskSessionId,
  draftTaskIds = [],
  onDraftTaskIdsChange,
  onTasksLinked,
  composerRef,
  capMenuRef,
  capBtnRef,
  spaceMenuRef,
  spaceBtnRef,
  dragCounter,
  dragging,
  capMenuOpen,
  workspaceId = "",
  spaceMenuOpen,
  hasMessages,
  attachments,
  attachmentError,
  attachmentProcessing = [],
  activeCap,
  knowledgeBases,
  connectedAgents = [],
  answerBy = null,
  onAnswerByChange,
  selectedAgent = null,
  onSelectAgent,
  subagentBudget = null,
  onSubagentBudgetChange,
  llmOptions,
  activeLLMDefault,
  llmSelection,
  llmOptionsLoading,
  llmOptionsError,
  onRefreshLLMOptions,
  contextBudget = null,
  selectedHistorySessions,
  selectedAgentSessions,
  selectedQuestionEntries,
  selectedPersona,
  selectedKnowledgeBases,
  isStreaming,
  awaitingUserReply = false,
  preparingAttachments = false,
  conversationEpoch = 0,
  capabilityNeedsConfig,
  capabilityConfigConfirmed,
  onRequestConfigConfirm,
  capabilities: allCapabilities,
  customizable = false,
  onSetCapMenuOpen,
  onSetSpaceMenuOpen,
  onToggleKB,
  onSelectLLM,
  onSelectHistoryPicker,
  onSelectAgentsPicker,
  onSelectQuestionBankPicker,
  onSelectPersonaPicker,
  onClearPersona,
  personaSelection,
  onPersonaSelectionChange,
  personaSelectorOpen,
  onPersonaSelectorOpenChange,
  resourceCatalog,
  resourceSelection,
  onResourceSelectionChange,
  createTarget = null,
  onCreateTargetChange,
  agentsAvailable = true,
  onSend,
  onRemoveAttachment,
  onPreviewAttachment,
  onRemoveHistory,
  onRemoveAgent,
  onRemoveQuestion,
  onDragEnter,
  onDragLeave,
  onDragOver,
  onDrop,
  onPaste,
  onAddFiles,
  onRestoreAttachments,
  onSelectCapability,
  onCancelStreaming,
  prefillInputRef,
  sendAsMessageRef,
  focusInputRef,
  queueWhileStreaming = false,
  prepareSend,
  inputFooter,
  inputPlaceholder,
  inputHeader,
  showCapabilityChip = true,
  docked = false,
  pinned = false,
  draftSessionId,
  draftConversation,
  isOpening = false,
  isBesideConversation = false,
  trayEnd,
  composeTab,
  composeOwner,
  composeTabHost = null,
  onOpenComposeTab,
  onCloseComposeTab,
  onCloseComposePanel,
  gradus,
}: {
  taskSessionId?: string | null;
  draftTaskIds?: string[];
  onDraftTaskIdsChange?: (ids: string[]) => void;
  onTasksLinked?: () => void;
  composerRef: RefObject<HTMLDivElement | null>;
  capMenuRef: RefObject<HTMLDivElement | null>;
  capBtnRef: RefObject<HTMLButtonElement | null>;
  spaceMenuRef: RefObject<HTMLDivElement | null>;
  spaceBtnRef: RefObject<HTMLButtonElement | null>;
  dragCounter: RefObject<number>;
  dragging: boolean;
  capMenuOpen: boolean;
  /* The conversation's workspace, for task links. Choosing it is the
     shell's job (the sidebar and the location chip), not the composer's. */
  workspaceId?: string;
  /**
   * Conversation whose local draft the editor owns. The page passes the
   * route/session id; surfaces without a conversation omit it.
   */
  draftSessionId?: string | null;
  /**
   * Changes with `draftSessionId`, except when a new conversation gets its id: what was typed
   * meanwhile goes along.
   */
  draftConversation?: number;
  /** The conversation of this draft is not loaded yet: a message would go to the one before. */
  isOpening?: boolean;
  /** A second composer on the page, as in a side chat; its draft is not the conversation's. */
  isBesideConversation?: boolean;
  spaceMenuOpen: boolean;
  hasMessages: boolean;
  attachments: PendingAttachment[];
  attachmentError: string | null;
  attachmentProcessing?: AttachmentProcessingItem[];
  activeCap: CapabilityDef;
  knowledgeBases: KnowledgeBase[];
  /** Connected local subagents (Claude Code / Codex) selectable for this turn. */
  connectedAgents?: { name: string; kind?: string }[];
  /** The connected agent selected for this turn, if any (single-select). */
  /** Who answers instead of DeepTutor: `subagent:<name>` or null. */
  answerBy?: string | null;
  onAnswerByChange?: (value: string | null) => void;
  selectedAgent?: string | null;
  onSelectAgent?: (name: string | null) => void;
  /** Max times DeepTutor may consult the selected agent this turn. */
  subagentBudget?: number | null;
  onSubagentBudgetChange?: (budget: number) => void;
  llmOptions: LLMOption[];
  activeLLMDefault: LLMSelection | null;
  llmSelection: LLMSelection | null;
  llmOptionsLoading: boolean;
  llmOptionsError: boolean;
  onRefreshLLMOptions?: () => void;
  /**
   * Context-window breakdown measured on the last turn that reported one.
   * Omitted by surfaces that don't track it (quiz follow-up) and null until
   * the first turn completes — the chip is skipped entirely in both cases.
   */
  contextBudget?: ContextBudget | null;
  selectedHistorySessions: SelectedHistorySession[];
  selectedAgentSessions: SelectedHistorySession[];
  selectedQuestionEntries: SelectedQuestionEntry[];
  selectedPersona: string | null;
  selectedKnowledgeBases: string[];
  isStreaming: boolean;
  /** The live turn is paused on an ask_user card and needs an answer. */
  awaitingUserReply?: boolean;
  /** Added photos are still being redrawn; a message sent now waits for them. */
  preparingAttachments?: boolean;
  /** Changes when the composer moves on to another conversation. */
  conversationEpoch?: number;
  /**
   * True when the active capability (e.g. Quiz / Research)
   * requires explicit configuration before sending. When true, `canSend`
   * is gated on `capabilityConfigConfirmed`.
   */
  capabilityNeedsConfig: boolean;
  capabilityConfigConfirmed: boolean;
  /**
   * Called when the user clicks the send button while config is required
   * but not yet confirmed. The page uses this to surface the config card
   * (open the Activity panel, scroll to it, etc.).
   */
  onRequestConfigConfirm: () => void;
  capabilities: CapabilityDef[];
  customizable?: boolean;
  onSetCapMenuOpen: (open: boolean | ((prev: boolean) => boolean)) => void;
  onSetSpaceMenuOpen: (open: boolean | ((prev: boolean) => boolean)) => void;
  onToggleKB: (name: string) => void;
  onSelectLLM: (selection: LLMSelection | null) => void;
  onSelectHistoryPicker: () => void;
  onSelectAgentsPicker: () => void;
  onSelectQuestionBankPicker: () => void;
  onSelectPersonaPicker: () => void;
  onClearPersona: () => void;
  /**
   * Session-persona wiring (main chat only). When `onPersonaSelectionChange`
   * is provided, the tray's answer list offers response styles and the
   * composer accepts `/persona`, which opens that list. The quiz follow-up
   * surface omits these and keeps its per-turn persona picker flow.
   */
  personaSelection?: string;
  onPersonaSelectionChange?: (persona: string) => void;
  personaSelectorOpen?: boolean;
  onPersonaSelectorOpenChange?: (open: boolean) => void;
  /**
   * Skill / MCP narrowing for this conversation. Supplied together: the
   * catalog is what may be picked (already clipped to what the workspace
   * allows) and the selection is what was picked, where empty means the
   * conversation inherits everything. Surfaces without a rail omit all three
   * and keep inheriting, exactly as before the pickers existed.
   */
  resourceCatalog?: ComposerResourceCatalog;
  resourceSelection?: ResourceSelection;
  onResourceSelectionChange?: (selection: ResourceSelection) => void;
  /** Create mode: the artifact kind this conversation is authoring, or null.
   *  Rendered (and its tray entry shown) only when a parent supplies both. */
  createTarget?: string | null;
  onCreateTargetChange?: (value: string | null) => void;
  /** Hide the My Agents reference entry (e.g. the quiz follow-up surface). */
  agentsAvailable?: boolean;
  /** `asMessage`: not as the answer to an open question. */
  onSend: (content: string, options?: { asMessage: boolean }) => void;
  onRemoveAttachment: (index: number) => void;
  onPreviewAttachment?: (index: number) => void;
  onRemoveHistory: (sessionId: string) => void;
  onRemoveAgent: (sessionId: string) => void;
  onRemoveQuestion: (entryId: number) => void;
  onDragEnter: (event: React.DragEvent) => void;
  onDragLeave: (event: React.DragEvent) => void;
  onDragOver: (event: React.DragEvent) => void;
  onDrop: (event: React.DragEvent) => void;
  onPaste: (event: React.ClipboardEvent) => void;
  onAddFiles: (files: File[]) => void;
  /** Put the attachments of the saved draft back. */
  onRestoreAttachments: (items: DraftAttachment[]) => void;
  onSelectCapability: (value: string) => void;
  onCancelStreaming: () => void;
  /**
   * Optional ref the composer writes its ``prefillInput`` function into
   * once mounted, so the message-list side (specifically
   * ``AskUserOptions`` chips) can drop a string into the textarea
   * without owning the composer's imperative handle directly.
   */
  prefillInputRef?: React.MutableRefObject<PrefillInput | null>;
  sendAsMessageRef?: React.MutableRefObject<SendAsMessage | null>;
  /** Receives a function that puts the caret in the textarea. */
  focusInputRef?: React.MutableRefObject<(() => void) | null>;
  /** Let a message be sent while a turn runs; the surface queues it. */
  queueWhileStreaming?: boolean;
  /** Whatever has to end before a message can be sent; undefined when nothing has to. False: the
   *  message cannot go out and stays here. */
  prepareSend?: () => Promise<boolean> | undefined;
  /** Shown just above the input, under any attachments (the queue). */
  inputFooter?: ReactNode;
  /** Override the composer placeholder (e.g. quiz follow-up). */
  inputPlaceholder?: string;
  /**
   * Surface-owned context shown inside the box, above the text — the reading
   * companion's quoted passage. Inside rather than above, so it reads as part
   * of the message being written instead of a card floating over it.
   */
  inputHeader?: ReactNode;
  /**
   * Hide the capability chip. A surface that only ever runs one capability
   * — and names it in its own chrome — gains nothing from a picker that
   * cannot pick anything.
   */
  showCapabilityChip?: boolean;
  /**
   * The composer sits at the foot of a narrow pane (a side chat) rather than
   * in the middle of an empty page: it stays one line tall from the start and
   * its lists always open upward, into the pane, never off its bottom edge.
   */
  docked?: boolean;
  /**
   * Pinned at the bottom of the main chat page while a conversation is
   * loading or failed before messages arrive: keeps the exact thread-width
   * box (`max-w-[960px] px-6 pb-5 pt-1`, one-line input, upward lists)
   * without pretending `hasMessages` is true.
   */
  pinned?: boolean;
  /** A surface's own control at the far end of the tray (who answers). */
  trayEnd?: ReactNode;
  /** The right sidebar's Compose tab: exists, owner, visible. */
  composeTab?: ComposeTabState;
  /** This composer's identity in the tab's owner field. */
  composeOwner?: string;
  /** The Compose tab's body, rendered by the sidebar. */
  composeTabHost?: HTMLElement | null;
  /** Open the sidebar and focus its Compose tab. */
  onOpenComposeTab?: () => void;
  /** Close the Compose tab; the draft returns to the inline composer. */
  onCloseComposeTab?: () => void;
  /** Close the whole panel (phones: the Compose tab is a full-screen sheet). */
  onCloseComposePanel?: () => void;
  /**
   * The Gradus composer: in the `tm` layout a surface that passes
   * this gets the ＋ menu, the mode menu, the web search switch and the model
   * in place of the toolbar's own controls and the tray.
   */
  gradus?: GradusComposerOptions;
}) {
  const { t } = useTranslation();
  const capabilityLabel = useCapabilityLabel();
  const { value: pageCustomization } = usePageCustomization();
  const controls = customizable ? pageCustomization.chat.controls : undefined;
  const capabilities = customizable ? allCapabilities.filter(cap => !pageCustomization.chat.hidden_modes.includes(cap.value)) : allCapabilities;
  // The modern and Gradus layouts pick the mode in the tray and write it at the
  // start of the message; the classic one keeps its chip in the toolbar.
  const uiLayout = useUiLayout();
  const gradusBar = uiLayout === "tm" && gradus ? gradus : null;
  const modeInTray = uiLayout !== "classic" && showCapabilityChip && !gradusBar;

  const CapIcon = activeCap.icon;

  const [hasContent, setHasContent] = useState(false);
  const [moreCapsOpen, setMoreCapsOpen] = useState(false);
  const [lastCapMenuOpen, setLastCapMenuOpen] = useState(capMenuOpen);
  const textareaRef = useRef<HTMLElement>(null);
  const restoreFocusOnReturnRef = useRef(false);
  const inputHandleRef = useRef<ComposerInputHandle>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const draftAttachmentsRef = useRef(attachments);
  const restoreAttachmentsRef = useRef(onRestoreAttachments);
  useEffect(() => {
    draftAttachmentsRef.current = attachments;
  }, [attachments]);
  useEffect(() => {
    restoreAttachmentsRef.current = onRestoreAttachments;
  }, [onRestoreAttachments]);
  /** The stored draft of the conversation shown now. */
  const draftRef = useRef(newDraftState());
  const draftSessionIdRef = useRef(draftSessionId);
  // Before the effects in which the input puts another conversation's text into the box.
  useLayoutEffect(() => {
    draftSessionIdRef.current = draftSessionId;
  }, [draftSessionId]);
  const locateDraft = useCallback(() => {
    if (draftSessionIdRef.current != null) {
      return conversationDraftLocation(draftSessionIdRef.current);
    }
    const here = currentWorkspaceDraftLocation();
    return isBesideConversation ? { ...here, pathname: `${here.pathname}#side` } : here;
  }, [isBesideConversation]);
  const draftSaveTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const draftRevisionRef = useRef(0);
  const draftLocationRef = useRef<WorkspaceDraftLocation | null>(null);
  const draftTextRef = useRef("");
  const suppressDraftSaveRef = useRef(false);

  const draftWritesRef = useRef<Promise<void>>(Promise.resolve());
  const enqueueDraftWrite = useCallback((write: () => Promise<void>) => {
    const pending = draftWritesRef.current.catch(() => {}).then(write);
    draftWritesRef.current = pending;
    return pending;
  }, []);

  /** What is in the box now; an upload that ends before it is stored is noted as well. */
  const collectDraft = useCallback((): (() => WorkspaceDraft) => {
    // Keep the last value in a ref: the imperative handle may already be
    // detached when the unmount cleanup runs.
    const text = draftTextRef.current;
    const chosen = draftAttachmentsRef.current;
    return () => ({ text, attachments: chosen.map(toDraftAttachment) });
  }, []);

  const cancelDraftSave = useCallback(() => {
    if (draftSaveTimerRef.current) {
      clearTimeout(draftSaveTimerRef.current);
      draftSaveTimerRef.current = null;
    }
    draftRef.current.dirty = false;
  }, []);

  const saveDraftInBackground = useCallback(async () => {
    if (!draftRef.current.dirty) return;
    const location = draftLocationRef.current;
    if (!location) return;
    const stored = draftRef.current;
    const draftNow = collectDraft();
    draftRef.current.dirty = false;
    try {
      await enqueueDraftWrite(async () => {
      const draft = draftNow();
      if (stored.failed) {
        // The stored draft never reached the composer; merge instead of
        // overwriting it with only what was typed after the failure.
        stored.base ??= (await readWorkspaceDraft(location)) ?? { text: "", attachments: [] };
        const base = withoutSent(stored.base, stored);
        await saveWorkspaceDraft(
          {
            text: mergeDraftText(base.text, draft.text),
            attachments: [...base.attachments, ...draft.attachments],
          },
          location,
        );
      } else {
        await saveWorkspaceDraft(draft, location);
      }
      });
    } catch (error) {
      stored.dirty = true;
      console.warn("[ChatComposer] workspace draft autosave failed", error);
    }
  }, [collectDraft, enqueueDraftWrite]);

  const scheduleDraftSave = useCallback(() => {
    if (!draftRef.current.restored && !draftRef.current.failed) return;
    draftRef.current.dirty = true;
    if (draftSaveTimerRef.current) clearTimeout(draftSaveTimerRef.current);
    draftSaveTimerRef.current = setTimeout(() => {
      draftSaveTimerRef.current = null;
      void saveDraftInBackground();
    }, 500);
  }, [saveDraftInBackground]);
  useEffect(() => {
    let alive = true;
    const stored = draftRef.current;
    const location = locateDraft();
    draftLocationRef.current = location;
    // What was just written for another conversation may be this one's when the
    // student goes back and forth.
    const restore = draftWritesRef.current.catch(() => {}).then(async () =>
      withoutSent(await readWorkspaceDraft(location), stored));
    if (!stored.restored) {
      void restore
        .then((draft) => {
          if (!alive || stored.restored) return;
          stored.restored = true;
          if (!draft) {
            if (stored.interacted) scheduleDraftSave();
            return;
          }
          const current = inputHandleRef.current?.getValue() || "";
          const restoredText = mergeDraftText(draft.text, current);
          draftTextRef.current = restoredText;
          // Restoring is not user input; don't queue a save that would write
          // the draft straight back to storage.
          suppressDraftSaveRef.current = true;
          inputHandleRef.current?.setValue(restoredText);
          queueMicrotask(() => {
            suppressDraftSaveRef.current = false;
          });
          const isMoved = draftLocationRef.current?.pathname !== location.pathname;
          if (stored.interacted || isMoved) scheduleDraftSave();
          if (isMoved) {
            // The new conversation has got its id meanwhile.
            void enqueueDraftWrite(() => saveWorkspaceDraft({ text: "", attachments: [] }, location))
              .catch(() => {});
          }
          if (draft.attachments.length) restoreAttachmentsRef.current(draft.attachments);
        })
        .catch((error) => {
          if (!alive) return;
          stored.failed = true;
          console.warn(
            "[ChatComposer] workspace draft restore failed; keeping the stored draft untouched",
            error,
          );
        });
    }
    // The stored draft never made it into the composer, so saving the composer
    // as-is could clobber it. Skip when nothing new was typed; otherwise merge
    // the new input on top of the stored draft. If even the re-read fails,
    // reject the switch (as on main) instead of losing the new input.
    const saveAfterFailedRestore = (draft: WorkspaceDraft) => {
      stored.failed = true;
      if (!draft.text && !draft.attachments.length && !stored.sent.length) return Promise.resolve();
      const merge = (base: WorkspaceDraft) =>
        saveWorkspaceDraft({
          text: mergeDraftText(withoutSent(base, stored).text, draft.text),
          attachments: [...base.attachments, ...draft.attachments],
        }, location);
      // Re-read only once per mount so a retried switch merges the original
      // stored draft instead of re-appending the composer to itself. Autosave
      // shares the same cache: it may already have written base + typed text.
      if (stored.base) return merge(stored.base);
      return readWorkspaceDraft(location).then((base) => {
        stored.base = base ?? { text: "", attachments: [] };
        return merge(stored.base);
      });
    };
    const save = (event: Event) => {
      (event as CustomEvent<Promise<void>[]>).detail.push(
        enqueueDraftWrite(async () => {
          // The switch (and any draft transfer before navigation) must wait
          // for older autosaves, including their asynchronous identity reads.
          await restore.catch(() => { stored.failed = true; });
          const revision = draftRevisionRef.current;
          if (stored.failed) {
            await saveAfterFailedRestore(collectDraft()());
          } else {
            await saveWorkspaceDraft(collectDraft()(), location);
          }
          // A successful switch already persisted this revision. Do not let
          // unmount restore a source draft that beforeNavigate just moved.
          // If the user typed while the save ran, keep that newer input dirty.
          if (draftRevisionRef.current !== revision) return;
          if (draftRef.current === stored) cancelDraftSave();
          else stored.dirty = false;
        }),
      );
    };
    window.addEventListener("deeptutor:before-workspace-switch", save);
    return () => {
      alive = false;
      window.removeEventListener("deeptutor:before-workspace-switch", save);
      if (draftSaveTimerRef.current) {
        clearTimeout(draftSaveTimerRef.current);
        draftSaveTimerRef.current = null;
      }
      // From here on the box fills with the draft of another conversation.
      const leave = () => {
        draftRef.current = newDraftState();
      };
      if (!stored.dirty) return leave();
      if (stored.restored || stored.failed) {
        void saveDraftInBackground();
        return leave();
      }
      const currentNow = collectDraft();
      const target = draftLocationRef.current ?? location;
      leave();
      // The composer unmounted before the stored draft arrived. Merge it with
      // whatever was typed so neither side is lost.
      void enqueueDraftWrite(async () => {
        let draft: WorkspaceDraft | undefined;
        try {
          draft = await restore;
        } catch {
          if (stored.dirty) await saveAfterFailedRestore(currentNow());
          return;
        }
        if (!stored.dirty) return;
        const current = currentNow();
        await saveWorkspaceDraft({
          text: mergeDraftText(draft?.text, current.text),
          attachments: [...(draft?.attachments ?? []), ...current.attachments],
        }, target);
        if (target.pathname !== location.pathname) {
          await saveWorkspaceDraft({ text: "", attachments: [] }, location);
        }
      }).catch((error) => {
        console.warn("[ChatComposer] could not preserve draft after unmount", error);
      });
    };
  }, [
    cancelDraftSave, collectDraft, draftConversation, enqueueDraftWrite, locateDraft,
    saveDraftInBackground, scheduleDraftSave,
  ]);

  // A new conversation has got its id: what was typed since goes along.
  const draftOwnerRef = useRef({ draftConversation, draftSessionId });
  useEffect(() => {
    const before = draftOwnerRef.current;
    draftOwnerRef.current = { draftConversation, draftSessionId };
    if (before.draftConversation !== draftConversation || before.draftSessionId === draftSessionId) {
      return;
    }
    const from = draftLocationRef.current;
    draftLocationRef.current = locateDraft();
    if (!from || (!draftTextRef.current && !draftAttachmentsRef.current.length)) return;
    draftRef.current.dirty = true;
    void saveDraftInBackground();
    void enqueueDraftWrite(() => saveWorkspaceDraft({ text: "", attachments: [] }, from)).catch(
      () => {},
    );
  }, [draftConversation, draftSessionId, enqueueDraftWrite, locateDraft, saveDraftInBackground]);

  useUploads();
  // Attachments are part of the same draft. Their signature is a cheap way to
  // react to add/remove/uploaded without re-saving on every parent render.
  const attachmentSignature = JSON.stringify(attachments.map(toDraftAttachment));
  const signatureOwnerRef = useRef<number | undefined | null>(null);
  useEffect(() => {
    if (signatureOwnerRef.current !== draftConversation) {
      // Those of another conversation, which nobody has changed.
      signatureOwnerRef.current = draftConversation;
      return;
    }
    if (suppressDraftSaveRef.current) return;
    draftRevisionRef.current += 1;
    if (!draftRef.current.restored && !draftRef.current.failed) {
      draftRef.current.interacted = true;
      draftRef.current.dirty = true;
      return;
    }
    draftLocationRef.current = locateDraft();
    scheduleDraftSave();
  }, [attachmentSignature, draftConversation, locateDraft, scheduleDraftSave]);
  if (lastCapMenuOpen !== capMenuOpen) {
    setLastCapMenuOpen(capMenuOpen);
    if (!capMenuOpen) setMoreCapsOpen(false);
  }

  useEffect(() => {
    if (!prefillInputRef) return;
    prefillInputRef.current = (text, { keep = false } = {}) => {
      const current = keep ? inputHandleRef.current?.getValue() : "";
      inputHandleRef.current?.setValue([text, current].filter(Boolean).join("\n"));
    };
    return () => {
      if (prefillInputRef) prefillInputRef.current = null;
    };
  }, [prefillInputRef]);

  // Microphone → speech-to-text. Appends the transcript to whatever is already
  // in the composer so a dictated phrase can be combined with typed text.
  const handleTranscript = useCallback((text: string) => {
    const current = inputHandleRef.current?.getValue() || "";
    const next = current.trim() ? `${current.trimEnd()} ${text}` : text;
    inputHandleRef.current?.setValue(next);
  }, []);
  const recorder = useVoiceRecorder(handleTranscript);

  const handlePickFiles = useCallback(() => {
    fileInputRef.current?.click();
  }, []);

  const handleFileInputChange = useCallback(
    (event: React.ChangeEvent<HTMLInputElement>) => {
      const picked = Array.from(event.target.files ?? []);
      if (picked.length) onAddFiles(picked);
      // Reset so picking the same file twice still triggers `change`.
      event.target.value = "";
    },
    [onAddFiles],
  );

  const focusTextarea = useCallback(() => {
    requestAnimationFrame(() => {
      // The imperative handle targets the live surface (the CodeMirror editor
      // once it has replaced the fallback textarea, or the side panel).
      if (inputHandleRef.current) inputHandleRef.current.focus();
      else textareaRef.current?.focus();
    });
  }, []);

  useEffect(() => {
    if (!focusInputRef) return;
    focusInputRef.current = focusTextarea;
    return () => {
      focusInputRef.current = null;
    };
  }, [focusInputRef, focusTextarea]);

  useEffect(() => {
    const rememberFocus = () => {
      restoreFocusOnReturnRef.current =
        document.activeElement === textareaRef.current;
    };
    const restoreFocus = () => {
      if (
        restoreFocusOnReturnRef.current &&
        document.visibilityState === "visible"
      ) {
        focusTextarea();
      }
    };

    window.addEventListener("blur", rememberFocus);
    window.addEventListener("focus", restoreFocus);
    document.addEventListener("visibilitychange", restoreFocus);
    return () => {
      window.removeEventListener("blur", rememberFocus);
      window.removeEventListener("focus", restoreFocus);
      document.removeEventListener("visibilitychange", restoreFocus);
    };
  }, [focusTextarea]);

  const handleSelectCapability = useCallback(
    (value: string) => {
      setMoreCapsOpen(false);
      onSelectCapability(value);
    },
    [onSelectCapability, setMoreCapsOpen],
  );

  // Functional-update form keeps `handleInputChange` identity stable across
  // every keystroke (no `hasContent` in deps), so the memoized ComposerInput
  // doesn't get re-rendered just because we observed a content-empty toggle.
  const filesInState = (state: UploadState["state"]) =>
    attachments.filter((file) => pendingUpload(file)?.state === state).length;
  const uploadsRunning = preparingAttachments || filesInState("uploading") > 0;
  const uploadsFailed = filesInState("failed") > 0;
  const sendWaitingRef = useRef<(options: { asMessage: boolean }) => void>(() => {});
  const sentByHandAtRef = useRef(-Infinity);
  const {
    waiting: waitingForUploads,
    wait: waitForUploads,
    cancel: stopWaitingForUploads,
  } = useSendAfterUploads({
    running: uploadsRunning,
    failed: uploadsFailed,
    conversation: draftConversation ?? conversationEpoch,
    questionOpen: Boolean(awaitingUserReply),
    sendRef: sendWaitingRef,
  });
  const {
    waiting: waitingForStop,
    wait: waitForStop,
    cancel: stopWaitingForStop,
  } = useSendAfterStop({
    prepareSend,
    conversation: draftConversation ?? conversationEpoch,
    sendRef: sendWaitingRef,
  });
  const waitingFor = waitingForUploads ? "uploads" : waitingForStop ? "otherVersion" : null;
  const stopWaiting = useCallback(() => {
    stopWaitingForUploads();
    stopWaitingForStop();
  }, [stopWaitingForStop, stopWaitingForUploads]);
  const handleInputChange = useCallback((val: string) => {
    draftTextRef.current = val;
    // Whoever writes on has not finished the message.
    stopWaiting();
    const next = !!val.trim();
    setHasContent((prev) => (prev === next ? prev : next));
    if (suppressDraftSaveRef.current) return;
    draftRevisionRef.current += 1;
    if (!draftRef.current.restored && !draftRef.current.failed) {
      draftRef.current.interacted = true;
      draftRef.current.dirty = true;
      return;
    }
    draftLocationRef.current = locateDraft();
    scheduleDraftSave();
  }, [locateDraft, scheduleDraftSave, stopWaiting]);

  const latestManualSendStateRef = useRef({
    isOpening,
    isStreaming,
    awaitingUserReply,
    capabilityNeedsConfig,
    capabilityConfigConfirmed,
    hasReferences: false,
    uploadsRunning,
    uploadsFailed,
    queueWhileStreaming,
  });
  const requestConfigConfirmRef = useRef(onRequestConfigConfirm);

  const doSend = useCallback(
    (content: string, { asMessage = false }: { asMessage?: boolean } = {}) => {
      // Keyboard and button submissions share the same admission checks.
      // A refused submission must leave the draft in the input.
      const latest = latestManualSendStateRef.current;
      if (latest.isOpening) return false;
      const isAnswer = Boolean(latest.awaitingUserReply) && !asMessage;
      if (!content.trim() && !latest.hasReferences) return false;
      if (latest.isStreaming && !latest.awaitingUserReply && !latest.queueWhileStreaming) {
        return false;
      }
      if (
        latest.capabilityNeedsConfig &&
        !latest.capabilityConfigConfirmed
      ) {
        requestConfigConfirmRef.current();
        return false;
      }
      // An answer to the tutor's question is words only; its files stay here.
      if (!isAnswer) {
        // Listed above the input, with what can be done.
        if (latest.uploadsFailed) return false;
        if (latest.uploadsRunning) {
          sentByHandAtRef.current = performance.now();
          waitForUploads({ asMessage });
          return false;
        }
        if (waitForStop({ asMessage })) {
          sentByHandAtRef.current = performance.now();
          return false;
        }
      }
      sentByHandAtRef.current = performance.now();
      if (asMessage) onSend(content, { asMessage });
      else onSend(content);
      if (draftRef.current.restored && !draftRef.current.failed) {
        const location = draftLocationRef.current ?? locateDraft();
        void enqueueDraftWrite(() => saveWorkspaceDraft(
          {
            text: "",
            // An answer to the tutor's question leaves the files here.
            attachments: isAnswer
              ? draftAttachmentsRef.current.map(toDraftAttachment)
              : [],
          },
          location,
        )).catch(() => {});
      }
      setHasContent(false);
      // Suppress the draft save that the clear below would otherwise queue:
      // the message is sent, so there is nothing left to restore.
      suppressDraftSaveRef.current = true;
      inputHandleRef.current?.clear();
      draftTextRef.current = "";
      queueMicrotask(() => {
        suppressDraftSaveRef.current = false;
      });
      cancelDraftSave();
      const stored = draftRef.current;
      if (!stored.restored || stored.failed) {
        stored.sent.push(content);
        stored.interacted = true;
        stored.dirty = true;
        scheduleDraftSave();
      }
      // Sending can move focus to the button or rerender the empty-state
      // composer into the conversation layout. Restore it after that update
      // so the user can keep typing, including after switching back to the tab.
      focusTextarea();
      return true;
    },
    [cancelDraftSave, enqueueDraftWrite, focusTextarea, locateDraft, onSend, scheduleDraftSave, waitForStop, waitForUploads],
  );

  const sendAdmissionRef = useRef<
    (content: string) => {
      canSend: boolean;
      isConfigBlocked: boolean;
      streamingBlocksSend: boolean;
      hasReferences: boolean;
    }
  >(() => ({
    canSend: false,
    isConfigBlocked: false,
    streamingBlocksSend: false,
    hasReferences: false,
  }));
  const doSendRef = useRef(doSend);
  const cancelStreamingRef = useRef(onCancelStreaming);
  const manualSendQueuedRef = useRef(false);

  const { board: taskBoard } = useTaskBoard();
  const linkedTaskIds = taskSessionId
    ? sessionTaskLinks(taskBoard, taskSessionId, workspaceId ?? "")?.task_ids ?? []
    : draftTaskIds;
  const taskPanelPending = useRef(false);
  useEffect(() => {
    // Let users finish selecting tasks before the viewer changes the layout.
    if (taskPanelPending.current && !spaceMenuOpen && !personaSelectorOpen) {
      taskPanelPending.current = false;
      onTasksLinked?.();
    }
  }, [spaceMenuOpen, personaSelectorOpen, onTasksLinked]);

  const hasReferences =
    !!linkedTaskIds.length ||
    !!attachments.length ||
    preparingAttachments ||
    !!selectedHistorySessions.length ||
    !!selectedAgentSessions.length ||
    !!selectedQuestionEntries.length ||
    !!selectedPersona;

  // `capabilityNeedsConfig && !capabilityConfigConfirmed` blocks send so the
  // user has to click *Confirm* in the right-side Activity panel first.
  // Clicking the send button while in this state surfaces the config card
  // (via `onRequestConfigConfirm`) instead of silently doing nothing.
  const isConfigBlocked = capabilityNeedsConfig && !capabilityConfigConfirmed;
  const hasIntent = hasContent || hasReferences;
  // A turn paused on a question is technically still streaming, but the only
  // thing that can move it forward is the user's answer. Locking the composer
  // there made the interactive card the ONLY way to answer — and left the
  // learner with no way out at all if the card failed to render.
  // Where the surface can hold messages for a running turn, a message typed
  // mid-turn is sent (queued) and Stop moves to a button of its own.
  const queuing = Boolean(queueWhileStreaming) && isStreaming && !awaitingUserReply;
  const streamingBlocksSend = isStreaming && !awaitingUserReply && !(queuing && hasIntent);
  const canSend =
    hasIntent && !streamingBlocksSend && !isConfigBlocked;

  useLayoutEffect(() => {
    latestManualSendStateRef.current = {
      isOpening,
      isStreaming,
      awaitingUserReply,
      capabilityNeedsConfig,
      capabilityConfigConfirmed,
      hasReferences,
      uploadsRunning,
      uploadsFailed,
      queueWhileStreaming,
    };
    requestConfigConfirmRef.current = onRequestConfigConfirm;
    doSendRef.current = doSend;
    sendWaitingRef.current = (options) => {
      doSend(inputHandleRef.current?.getValue() ?? "", options);
      // Nobody clicked now: a click is meant for the answer that has started.
      sentByHandAtRef.current = -Infinity;
    };
    if (sendAsMessageRef) {
      sendAsMessageRef.current = (text) => {
        const { uploadsRunning: running, uploadsFailed: broken } = latestManualSendStateRef.current;
        const isEmpty = !inputHandleRef.current?.getValue().trim();
        if (!running && !broken && isEmpty) {
          // Sent from the box, where it stays when it cannot go out.
          inputHandleRef.current?.setValue(text);
          if (waitForStop({ asMessage: true })) return true;
          inputHandleRef.current?.clear();
        }
        if (!running && !broken) {
          onSend(text, { asMessage: true });
          return true;
        }
        // Back into the box; it goes out by itself unless something else is being written there.
        const typed = inputHandleRef.current?.getValue().trim();
        inputHandleRef.current?.setValue([text, typed].filter(Boolean).join("\n"));
        if (typed || broken) return false;
        waitForUploads({ asMessage: true });
        return true;
      };
    }
    cancelStreamingRef.current = onCancelStreaming;
    sendAdmissionRef.current = (content: string) => {
      const latest = latestManualSendStateRef.current;
      const currentContent = content.trim();
      const currentHasIntent = Boolean(currentContent) || latest.hasReferences;
      const currentQueuing =
        Boolean(latest.queueWhileStreaming) &&
        latest.isStreaming &&
        !latest.awaitingUserReply;
      const currentStreamingBlocks =
        latest.isStreaming &&
        !latest.awaitingUserReply &&
        !(currentQueuing && currentHasIntent);
      const currentConfigBlocked =
        latest.capabilityNeedsConfig && !latest.capabilityConfigConfirmed;
      return {
        canSend:
          currentHasIntent &&
          !currentStreamingBlocks &&
          !currentConfigBlocked,
        isConfigBlocked: currentConfigBlocked,
        streamingBlocksSend: currentStreamingBlocks,
        hasReferences: latest.hasReferences,
      };
    };
  }, [
    awaitingUserReply,
    capabilityConfigConfirmed,
    capabilityNeedsConfig,
    doSend,
    isOpening,
    hasReferences,
    isStreaming,
    onCancelStreaming,
    onRequestConfigConfirm,
    onSend,
    queueWhileStreaming,
    sendAsMessageRef,
    uploadsFailed,
    uploadsRunning,
    waitForStop,
    waitForUploads,
  ]);
  useLayoutEffect(
    () => () => {
      if (sendAsMessageRef) sendAsMessageRef.current = null;
    },
    [sendAsMessageRef],
  );

  const uploadProblems = attachments.flatMap((file, index): UploadProblem[] => {
    const problem = pendingUpload(file);
    if (problem?.state !== "failed") return [];
    const { uploadKey } = file;
    return [{
      key: uploadKey ?? file.stored?.id ?? file.filename,
      filename: file.filename,
      problem,
      onRetry: problem.retryable && uploadKey ? () => retryUpload(uploadKey) : undefined,
      onRemove: () => onRemoveAttachment(index),
    }];
  });

  // `blocked` only exists once there is intent: without it the button stays
  // `idle` so an empty composer doesn't present a live send affordance. That
  // makes intent — not `canSend` — the thing that decides interactivity, so
  // the `blocked` state can stay clickable and surface the config card.
  const sendState: SendState = streamingBlocksSend || waitingFor
    ? "streaming"
    : !hasIntent
      ? "idle"
      : isConfigBlocked
        ? "blocked"
        : "ready";

  const spaceSelectionCounts: SpaceSelectionCounts = {
    attachments: attachments.length,
    knowledge: selectedKnowledgeBases.length,
    chatHistory: selectedHistorySessions.length,
    myAgents: selectedAgentSessions.length,
    questionBank: selectedQuestionEntries.length,
    persona: selectedPersona ? 1 : 0,
  };
  // One selection summary for files, references, and conversation resources.
  const contextTreeItems: ContextTreeItem[] = [
    // Quotes are drawn as passages above the input, not listed as files.
    ...attachments.flatMap((file, index): ContextTreeItem[] => isQuoteAttachment(file) ? [] : [{key:`file-${file.uploadKey ?? file.stored?.id ?? file.sent?.id ?? index}`, icon:Paperclip, kind:t("Attach files"),label:pendingFile(file).filename,upload:pendingUpload(file),thumbnailUrl:hasThumbnail(file) ? pendingPreviewUrl(file) : undefined,onClick:()=>onPreviewAttachment?.(index),onRemove:()=>onRemoveAttachment(index)}]),
    ...selectedKnowledgeBases.map((id): ContextTreeItem => ({key:`kb-${id}`,icon:Database,kind:t("Knowledge"),label:knowledgeBases.find(kb=>knowledgeBaseRef(kb)===id)?.name || libraryRefName(id),onRemove:()=>onToggleKB(id)})),
    ...selectedHistorySessions.map((session): ContextTreeItem => ({
      key: `hist-${session.sessionId}`,
      icon: MessageSquare,
      kind: t("Chat History"),
      label: session.title,
      onRemove: () => onRemoveHistory(session.sessionId),
    })),
    ...selectedAgentSessions.map((session): ContextTreeItem => ({
      key: `agent-${session.sessionId}`,
      icon: Bot,
      kind: t("My Agents"),
      label: session.title,
      onRemove: () => onRemoveAgent(session.sessionId),
    })),
    ...selectedQuestionEntries.map((entry): ContextTreeItem => ({
      key: `q-${entry.id}`,
      icon: ClipboardList,
      kind: t("Question Bank"),
      label: entry.question,
      onRemove: () => onRemoveQuestion(entry.id),
    })),
    ...(selectedPersona
      ? [
          {
            key: "persona",
            icon: UserRound,
            kind: t("Persona"),
            label: selectedPersona,
            onRemove: onClearPersona,
          } satisfies ContextTreeItem,
        ]
      : []),
  ];

  // The mode, skills and connectors from the tray open the message itself
  // instead of joining the attachments: they say how to answer, not what to
  // read. The mode goes first, the way a command would.
  const modeToken: LeadToken[] =
    modeInTray && activeCap.value
      ? [
          {
            key: `mode:${activeCap.value}`,
            icon: modeIcon(activeCap),
            kind: t("Mode"),
            label: capabilityLabel(activeCap),
            onRemove: () => handleSelectCapability(""),
          },
        ]
      : [];
  const trayMode: TrayMode | undefined = modeInTray
    ? { capabilities, value: activeCap.value, onChange: handleSelectCapability }
    : undefined;
  // Create mode's own chip reads "Create Skill" / "Create Persona" and comes
  // before even the mode token: picking a kind already forced the mode back
  // to plain chat (see `trayCreate.onChange`), so the two never coexist, but
  // this keeps the ordering right the instant a mode is chosen afterwards —
  // which itself clears create mode (`onSelectCapability` in the parent).
  const createKindDef = isCreationKind(createTarget) ? CREATE_KINDS[createTarget] : null;
  const createToken: LeadToken[] =
    onCreateTargetChange && createKindDef
      ? [
          {
            key: `create:${createKindDef.kind}`,
            icon: PencilRuler,
            kind: t("Create"),
            prefix: t("Create"),
            label: t(createKindDef.labelKey),
            onRemove: () => onCreateTargetChange(null),
          },
        ]
      : [];
  const trayCreate: TrayCreate | undefined = onCreateTargetChange
    ? {
        value: createTarget,
        onChange: (kind) => {
          onCreateTargetChange(kind);
          // Create mode only makes sense on the plain chat loop.
          if (kind) handleSelectCapability("");
        },
      }
    : undefined;
  const leadTokens: LeadToken[] = [
    ...createToken,
    ...modeToken,
    ...(resourceSelection && onResourceSelectionChange
      ? [
          ...resourceSelection.skills.map((id): LeadToken => ({
            key: `skill:${id}`,
            icon: Wand2,
            kind: t("Skills"),
            label: resourceCatalog?.skills.find((option) => option.id === id)?.name || id,
            onRemove: () =>
              onResourceSelectionChange({
                ...resourceSelection,
                skills: resourceSelection.skills.filter((value) => value !== id),
              }),
          })),
          ...resourceSelection.mcp.map((id): LeadToken => ({
            key: `mcp:${id}`,
            icon: Plug,
            kind: t("composer.tray.connectors"),
            label: resourceCatalog?.mcp.find((option) => option.id === id)?.name || id,
            onRemove: () =>
              onResourceSelectionChange({
                ...resourceSelection,
                mcp: resourceSelection.mcp.filter((value) => value !== id),
              }),
          })),
        ]
      : []),
  ];
  const answerMode: AnswerModeProps | undefined =
    onPersonaSelectionChange || onAnswerByChange
      ? {
          persona: onPersonaSelectionChange
            ? { value: personaSelection ?? "", onChange: onPersonaSelectionChange }
            : undefined,
          answerers: onAnswerByChange
            ? {
                value: answerBy,
                onChange: onAnswerByChange,
                agents: connectedAgents,
              }
            : undefined,
          // `/persona` opens this list; only when the parent can hear it close.
          open: onPersonaSelectorOpenChange ? Boolean(personaSelectorOpen) : undefined,
          onOpenChange: onPersonaSelectorOpenChange,
        }
      : undefined;
  // Working with connected agents: DeepTutor still answers, having asked them first.
  const agentLinks: AgentLinkProps | undefined =
    onSelectAgent && connectedAgents.length > 0
      ? {
          agents: {
            options: connectedAgents,
            selected: selectedAgent,
            onSelect: onSelectAgent,
            budget: subagentBudget,
            onBudgetChange: onSubagentBudgetChange,
          },
        }
      : undefined;

  const isSecondClick = useCallback(
    () => performance.now() - sentByHandAtRef.current < DOUBLE_CLICK_MS,
    [],
  );
  const handleManualSend = useCallback(() => {
    if (manualSendQueuedRef.current) return;
    manualSendQueuedRef.current = true;
    inputHandleRef.current?.runAfterComposition(() => {
      manualSendQueuedRef.current = false;
      const content = inputHandleRef.current?.getValue() || "";
      const admission = sendAdmissionRef.current(content);
      if (admission.streamingBlocksSend) {
        if (!isSecondClick()) cancelStreamingRef.current();
        return;
      }
      if (admission.isConfigBlocked) {
        // Don't silently fail — surface the config card so the user knows
        // they need to confirm settings first.
        requestConfigConfirmRef.current();
        return;
      }
      if (!admission.canSend) return;
      // A composition can be cancelled between the click and the flush.
      // Never turn that into an empty manual message.
      if (!content.trim() && !admission.hasReferences) return;
      doSendRef.current(content);
    });
  }, [isSecondClick]);

  // One button, so one handler: mid-turn the same control cancels — except
  // while the turn is waiting on the user, where sending IS how it continues.
  const handleSendButtonClick = useCallback(() => {
    if (!waitingFor) handleManualSend();
    else if (!isSecondClick()) stopWaiting();
  }, [handleManualSend, isSecondClick, stopWaiting, waitingFor]);

  const sendLabel = waitingFor
    ? t("Don't send yet")
    : sendState === "streaming"
      ? t("Stop generating")
      : awaitingUserReply
        ? t("Send answer")
        : queuing
          ? t("Queue message")
          : t("Send");
  const sendTitle =
    sendState === "blocked"
      ? t("Confirm settings on the right to send.")
      : sendLabel;

  // The panel holds materials only; skills, connectors and how to answer live
  // in the tray under the box. Omitted catalogs stay hidden.
  const resourceItems: ComposerResourceItem[] = [];
  if (taskSessionId || onDraftTaskIdsChange) {
    resourceItems.push({
      key: "tasks",
      group: "Reference materials",
      label: t("tasks.linked"),
      icon: ClipboardList,
      count: linkedTaskIds.length,
      summary: linkedTaskIds.length ? `${linkedTaskIds.length} ${t("selected")}` : undefined,
      node: (
        <TaskLinkSelector
          sessionId={taskSessionId}
          workspaceId={workspaceId ?? ""}
          draftTaskIds={draftTaskIds}
          onDraftChange={onDraftTaskIdsChange}
          onLinked={() => {
            taskPanelPending.current = true;
          }}
        />
      ),
    });
  }
  if (onToggleKB) {
    resourceItems.push({
      key: "knowledge",
      group: "Reference materials",
      summary: selectedKnowledgeBases.length
        ? `${selectedKnowledgeBases.length} ${t("selected")}`
        : knowledgeBases.length > 0
          ? t("Default")
          : t("No KB"),
      onClear: selectedKnowledgeBases.length
        ? () => [...selectedKnowledgeBases].forEach(onToggleKB)
        : undefined,
      label: t("Knowledge"),
      icon: Database,
      count: selectedKnowledgeBases.length,
      node: (
        <KnowledgeSelector
          knowledgeBases={knowledgeBases}
          selected={selectedKnowledgeBases}
          onToggle={onToggleKB}
          embedded
        />
      ),
    });
  }

  const bottomLayout = hasMessages || pinned;

  return (
    <div
      ref={composerRef}
      data-main-composer
      data-keep-page={recorder.state !== "idle" || uploadsRunning || undefined}
      className={`relative ${spaceMenuOpen || personaSelectorOpen ? "z-[61]" : "z-20"} mx-auto w-full shrink-0 ${
        // Docked in a pane: the pane is the frame, so the composer keeps a
        // narrow margin instead of the page's wide gutter.
        docked ? "px-3 pb-3 pt-1" : `px-6 pb-5 ${bottomLayout ? "pt-1 max-w-[960px]" : "max-w-[768px]"}`
      }`}
      style={
        pinned
          ? undefined
          : { transition: `max-width 650ms ${COMPOSER_SLIDE_EASING}` }
      }
    >
      {hasMessages && !docked && (
        <div className="pointer-events-none absolute inset-x-0 top-0 h-6 bg-linear-to-b/srgb from-transparent to-[var(--background)]/72" />
      )}

      <div className="relative">
        <div
          className={`${styles.surface} dt-composer-surface relative rounded-[26px] border bg-[var(--card)] shadow-[0_1px_2px_rgba(0,0,0,0.025),0_10px_28px_-10px_rgba(0,0,0,0.08)] transition-colors ${
            dragging
              ? "border-[var(--primary)] bg-[var(--primary)]/[0.03]"
              : "border-[var(--input)]"
          }`}
          onDragEnter={onDragEnter}
          onDragLeave={onDragLeave}
          onDragOver={onDragOver}
          onDrop={onDrop}
          data-drag-counter={dragCounter.current}
        >
          {dragging && (
            <div className="pointer-events-none absolute inset-0 z-10 flex items-center justify-center rounded-[26px] border-2 border-dashed border-[var(--primary)]/50 bg-[var(--primary)]/[0.04]">
              <div className="flex flex-col items-center gap-1 text-[var(--primary)]">
                <Paperclip size={22} strokeWidth={1.6} />
                <span className="text-[13px] font-medium">
                  {t("Drop files here")}
                </span>
                <span className="text-[11px] text-[var(--primary)]/70">
                  {t("Images, Office docs, code & text")}
                </span>
              </div>
            </div>
          )}

          <input
            ref={fileInputRef}
            type="file"
            multiple
            accept={ATTACHMENT_ACCEPT}
            onChange={handleFileInputChange}
            className="hidden"
            aria-hidden="true"
            tabIndex={-1}
          />

          {inputHeader}
          {attachments.map((file, index) =>
            isQuoteAttachment(file) ? (
              <QuotedPassage
                key={`quote-${index}`}
                quote={quoteText(file)}
                onRemove={() => onRemoveAttachment(index)}
              />
            ) : null,
          )}
          <SelectedResources items={contextTreeItems}/>
          <ComposerUploads
            problems={uploadProblems}
            waiting={waitingFor}
            onCancelWaiting={() => {
              if (isSecondClick()) return;
              stopWaiting();
              focusTextarea();
            }}
          />
          <AttachmentProcessingStatus items={attachmentProcessing} />
          {inputFooter}
          {/* What was written goes out as it is, unless the student stops it first. */}
          <div inert={waitingFor !== null} className={waitingFor ? "opacity-60" : undefined}>
          <ComposerInput
            ref={inputHandleRef}
            textareaRef={textareaRef}
            autoFocus={!hasMessages && !pinned}
            isStreaming={streamingBlocksSend}
            canSendEmpty={hasReferences}
            onSend={doSend}
            onInputChange={handleInputChange}
            onPaste={onPaste}
            connectedAgents={connectedAgents}
            selectedAgent={selectedAgent}
            onSelectAgent={onSelectAgent}
            selectedCounts={spaceSelectionCounts}
            knowledgeAvailable={false}
            personaAvailable={!onPersonaSelectionChange}
            onSelectAttach={handlePickFiles}
            agentsAvailable={agentsAvailable}
            onSelectHistoryPicker={onSelectHistoryPicker}
            onSelectAgentsPicker={onSelectAgentsPicker}
            onSelectQuestionBankPicker={onSelectQuestionBankPicker}
            onSelectPersonaPicker={onSelectPersonaPicker}
            onOpenPersonaSelector={
              // The persona list lives in the tray, which the Gradus composer does not show.
              !gradusBar && onPersonaSelectionChange && onPersonaSelectorOpenChange
                ? () => onPersonaSelectorOpenChange(true)
                : undefined
            }
            placeholder={inputPlaceholder ?? (createKindDef ? t(createKindDef.placeholderKey) : undefined)}
            minHeight={bottomLayout || docked ? 28 : 64}
            lead={leadTokens}
            draftSessionId={draftSessionId}
            draftConversation={draftConversation}
            composeTab={composeTab}
            composeOwner={composeOwner}
            composeTabHost={composeTabHost}
            onOpenComposeTab={onOpenComposeTab}
            onCloseComposeTab={onCloseComposeTab}
            onCloseComposePanel={onCloseComposePanel}
          />
          </div>

          {attachmentError && (
            <div className="px-4 pb-2 text-[11px] text-red-600">
              {attachmentError}
            </div>
          )}

          {recorder.error && (
            <div role="alert" className="px-4 pb-2 text-[11px] text-red-600">
              {t(recorder.error)}
            </div>
          )}

          {/* Claude-style chrome-free toolbar: no divider against the input
              area, no pill borders — quiet text/icon buttons that surface
              on hover. */}
          <div className="px-3 pb-2 pt-0.5">
            <div className={styles.toolbar}>
              <div className={styles.context}>
                {gradusBar ? (
                  <GradusControls
                    options={gradusBar}
                    disabled={isStreaming}
                    plus={{
                      onAttach: handlePickFiles,
                      onHistory: onSelectHistoryPicker,
                      onQuestionBank: onSelectQuestionBankPicker,
                      knowledge: {
                        bases: knowledgeBases,
                        selected: selectedKnowledgeBases,
                        onToggle: onToggleKB,
                      },
                    }}
                  />
                ) : (
                  <ComposerResources
                    selectedCount={contextTreeItems.length}
                    items={resourceItems}
                    open={spaceMenuOpen}
                    onOpenChange={onSetSpaceMenuOpen}
                    onBack={() => {}}
                    triggerRef={spaceBtnRef}
                    panelRef={spaceMenuRef}
                    materials={(query) => (
                      <ChatSpaceMenu
                        variant="resources"
                        query={query}
                        selectedCounts={spaceSelectionCounts}
                        knowledgeAvailable={false}
                        personaAvailable={!onPersonaSelectionChange}
                        agentsAvailable={agentsAvailable}
                        onSelectItem={(key) => {
                          onSetSpaceMenuOpen(false);
                          if (key === "attach") handlePickFiles();
                          else if (key === "chat_history")
                            onSelectHistoryPicker();
                          else if (key === "my_agents") onSelectAgentsPicker();
                          else if (key === "question_bank")
                            onSelectQuestionBankPicker();
                          else if (key === "persona") onSelectPersonaPicker();
                        }}
                      />
                    )}
                  />
                )}

                {showCapabilityChip && !modeInTray && !gradusBar && (
                  <div className="relative min-w-0 max-w-full">
                    <Tooltip label={capabilityLabel(activeCap)} suppressed={capMenuOpen} side="top">
                      <button
                        ref={capBtnRef}
                        aria-haspopup="menu"
                        aria-expanded={capMenuOpen}
                        onClick={() => onSetCapMenuOpen((v) => !v)}
                        aria-label={capabilityLabel(activeCap)}
                        className={`inline-flex h-8 max-w-full items-center rounded-lg px-2 text-[14px] font-medium transition-[background-color,color,transform] duration-150 active:scale-[0.97] ${
                          capMenuOpen
                            ? "bg-[var(--primary)]/10 text-[var(--primary)]"
                            : "text-[var(--foreground)] hover:bg-[var(--muted)]/55"
                        }`}
                      >
                        <CapIcon size={16} strokeWidth={1.7} className="shrink-0" />
                        <span className="ml-1.5 inline-flex min-w-0 items-center gap-1.5 whitespace-nowrap">
                          <span className="min-w-0 truncate">{capabilityLabel(activeCap)}</span>
                          <ChevronDown size={13} strokeWidth={2} className={`shrink-0 transition-transform duration-200 ${capMenuOpen ? "rotate-180" : ""}`} />
                        </span>
                      </button>
                    </Tooltip>

                    {capMenuOpen && (
                      <div
                        ref={capMenuRef}
                        className="dt-popup-up absolute bottom-full left-0 z-50 mb-1.5 w-[260px] overflow-visible rounded-xl border border-[var(--border)] bg-[var(--popover)] py-1 shadow-lg backdrop-blur-md"
                      >
                        {capabilities
                          .filter((cap) => !cap.secondary && !cap.legacy)
                          .map((cap) => (
                            <CapMenuItem
                              key={cap.value}
                              cap={cap}
                              selected={activeCap.value === cap.value}
                              onSelect={handleSelectCapability}
                            />
                          ))}
                        {(() => {
                          const loopCaps = capabilities.filter(
                            (cap) => cap.secondary && !cap.legacy,
                          );
                          if (loopCaps.length === 0) return null;
                          const loopSelected = loopCaps.some(
                            (cap) => cap.value === activeCap.value,
                          );
                          return (
                            <div
                              className="group/more relative"
                              onMouseEnter={() => setMoreCapsOpen(true)}
                              onMouseLeave={() => setMoreCapsOpen(false)}
                              onFocus={() => setMoreCapsOpen(true)}
                              onBlur={(event) => {
                                const next = event.relatedTarget;
                                if (
                                  !next ||
                                  !event.currentTarget.contains(next as Node)
                                ) {
                                  setMoreCapsOpen(false);
                                }
                              }}
                            >
                              <button
                                type="button"
                                aria-haspopup="menu"
                                aria-expanded={moreCapsOpen}
                                onClick={() => setMoreCapsOpen((open) => !open)}
                                className={`flex w-full items-center gap-2.5 px-3 py-1.5 text-left transition-colors ${
                                  moreCapsOpen
                                    ? "bg-[var(--muted)]/45"
                                    : "group-hover/more:bg-[var(--muted)]/45"
                                } ${
                                  loopSelected && !moreCapsOpen
                                    ? "bg-[var(--primary)]/[0.06]"
                                    : ""
                                }`}
                              >
                                <Sparkles
                                  size={15}
                                  strokeWidth={1.7}
                                  className={`shrink-0 ${loopSelected ? "text-[var(--primary)]" : "text-[var(--muted-foreground)]"}`}
                                />
                                <div className="min-w-0 flex-1">
                                  <div className="truncate text-[12.5px] font-medium leading-snug text-[var(--foreground)]">
                                    {t("More Capabilities")}
                                  </div>
                                  <div className="truncate text-[11px] leading-snug text-[var(--muted-foreground)]">
                                    {t("Agent-loop driven modes")}
                                  </div>
                                </div>
                                <ChevronRight
                                  size={14}
                                  strokeWidth={2}
                                  className="shrink-0 text-[var(--muted-foreground)]"
                                />
                              </button>
                              {/* Right flyout. ``pl-1.5`` is a pointer bridge so the
                                cursor can cross the gap without dropping hover;
                                click/focus also open it for touch and keyboard. */}
                              <div
                                className={`absolute bottom-0 left-full z-50 pl-1.5 transition-opacity duration-150 ${
                                  moreCapsOpen
                                    ? "visible opacity-100"
                                    : "invisible opacity-0"
                                }`}
                              >
                                <div className="w-[240px] overflow-hidden rounded-xl border border-[var(--border)] bg-[var(--popover)] py-1 shadow-lg backdrop-blur-md">
                                  {loopCaps.map((cap) => (
                                    <CapMenuItem
                                      key={cap.value}
                                      cap={cap}
                                      selected={activeCap.value === cap.value}
                                      onSelect={handleSelectCapability}
                                    />
                                  ))}
                                </div>
                              </div>
                            </div>
                          );
                        })()}
                      </div>
                    )}
                  </div>
                )}

              </div>

              <div className={styles.actions}>
                {gradusBar?.mode === "learning" ? (
                  <TeachingModel />
                ) : (
                  <ModelSelector
                    options={llmOptions}
                    activeDefault={activeLLMDefault}
                    value={llmSelection}
                    loading={llmOptionsLoading}
                    error={llmOptionsError}
                    onChange={onSelectLLM}
                    onRefresh={onRefreshLLMOptions}
                    // Gradus names the model where there is room.
                    pinned={Boolean(gradusBar)}
                  />
                )}

                {contextBudget && !gradusBar ? <ContextBudgetChip budget={contextBudget} /> : null}

                {!gradusBar && (controls?.voice !== false || recorder.state !== "idle") && <Tooltip
                  label={recorder.state === "recording" ? t("Stop recording") : t("Record voice")}
                  description={recorder.error ? t(recorder.error) : undefined}
                  side="top"
                >
                  <button
                    type="button"
                    onClick={recorder.toggle}
                    disabled={recorder.state === "transcribing" || isStreaming}
                    className={`group relative inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-[10px] transition-[background-color,color,transform] duration-150 active:scale-90 disabled:opacity-40 ${
                      recorder.state === "recording"
                        ? "bg-red-500/15 text-red-500"
                        : "text-[var(--muted-foreground)] hover:bg-[var(--muted)]/55 hover:text-[var(--foreground)]"
                    }`}
                    aria-label={recorder.state === "recording" ? t("Stop recording") : t("Record voice")}
                  >
                    {recorder.state === "recording" && (
                      <span className="pointer-events-none absolute inset-0 rounded-[10px] border border-red-500/40 animate-pulse" />
                    )}
                    {recorder.state === "transcribing" ? (
                      <Loader2
                        size={16}
                        strokeWidth={1.9}
                        className="animate-spin"
                      />
                    ) : (
                      <Mic size={16} strokeWidth={1.9} />
                    )}
                  </button>
                </Tooltip>}

                {/* The thing you press is the thing that's working is the
                    thing you press to stop — one element for the whole turn,
                    so the button never swaps out from under the cursor at the
                    moment of the click. The glyph crossfades arrow→square in
                    place (both stacked in the same grid cell) and the progress
                    ring moves to the perimeter, where it can spin without
                    fighting the square for the same space. */}
                {queuing && hasIntent ? (
                  <Tooltip label={t("Stop generating")} side="top">
                    <button
                      type="button"
                      onClick={onCancelStreaming}
                      aria-label={t("Stop generating")}
                      className="relative ml-1 inline-grid h-8 w-8 shrink-0 place-items-center rounded-full text-[var(--muted-foreground)] ring-1 ring-inset ring-[var(--border)] transition-colors hover:text-[var(--foreground)] active:scale-95"
                    >
                      <span className="pointer-events-none absolute -inset-[3px] rounded-full border-2 border-[color-mix(in_srgb,var(--primary)_15%,transparent)] border-t-[var(--primary)] animate-spin" />
                      <Square size={10} strokeWidth={2.6} className="fill-current" />
                    </button>
                  </Tooltip>
                ) : null}
                <Tooltip label={sendTitle} side="top">
                  <button
                    type="button"
                    data-send-message
                    onClick={handleSendButtonClick}
                    disabled={sendState === "idle"}
                    className={`group relative ml-1 inline-grid h-8 w-8 shrink-0 place-items-center rounded-full transition-[background-color,box-shadow,transform] duration-200 active:scale-95 ${SEND_STATE_CLASS[sendState]}`}
                    aria-label={sendLabel}
                  >
                    {sendState === "streaming" && (
                      // Outside the fill, so "still working" reads at a glance
                      // and dims on hover to hand the control back as "stop".
                      <span className="pointer-events-none absolute -inset-[3px] rounded-full border-2 border-[color-mix(in_srgb,var(--primary)_15%,transparent)] border-t-[var(--primary)] animate-spin transition-opacity group-hover:opacity-30" />
                    )}
                    <ArrowUp
                      size={16}
                      strokeWidth={2.5}
                      className={`col-start-1 row-start-1 transition-[opacity,transform] duration-200 ${
                        sendState === "streaming"
                          ? "scale-50 opacity-0"
                          : "scale-100 opacity-100"
                      }`}
                    />
                    <Square
                      size={10}
                      strokeWidth={2.6}
                      className={`col-start-1 row-start-1 fill-current transition-[opacity,transform] duration-200 ${
                        sendState === "streaming"
                          ? "scale-100 opacity-100"
                          : "scale-50 opacity-0"
                      }`}
                    />
                  </button>
                </Tooltip>
              </div>
            </div>
          </div>
        </div>
        {gradusBar ? null : trayMode || (resourceCatalog && resourceSelection && onResourceSelectionChange) || trayCreate || answerMode || agentLinks || trayEnd ? (
          <ComposerTray
            controls={controls}
            placement={bottomLayout || docked ? "up" : "down"}
            mode={trayMode}
            resources={
              resourceCatalog && resourceSelection && onResourceSelectionChange
                ? { catalog: resourceCatalog, selection: resourceSelection, onChange: onResourceSelectionChange }
                : undefined
            }
            create={trayCreate}
            agents={agentLinks}
            answer={answerMode}
            end={trayEnd}
          />
        ) : null}
      </div>
    </div>
  );
});

/** What one account has in the composer is never shown to the next one. */
export default function ChatComposer(props: ComponentProps<typeof AccountComposer>) {
  const account = useSyncExternalStore(onRecoveryPrincipalChange, pageAccountChanges, () => 0);
  return <AccountComposer key={account} {...props} />;
}
