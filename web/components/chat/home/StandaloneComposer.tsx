"use client";
// Modified by the Gradus project, 2026.

/**
 * StandaloneComposer — the main chat composer, wired up for a surface that
 * is not the main chat page.
 *
 * ``ChatComposer`` is deliberately stateless: the chat page owns every one
 * of its ~70 props. That is right for the page, but it means any *other*
 * surface that wants the same composer has to reproduce the whole state
 * pool — attachments, drag-and-drop, paste, the six reference pickers, the
 * KB and LLM lists, the menu click-outside handlers. This component owns
 * that pool once, mounts the pickers, and hands the caller a single
 * ``onSubmit`` carrying everything the user attached.
 *
 * The caller supplies only what is specific to its surface: which
 * capability is active, whether a turn is streaming, and where a send
 * should go.
 */

import { ResourceReuseContext, useResourceReusePolicy } from "./ResourceReuse";
import { retainedKnowledgeBases } from "@/lib/resource-reuse";
import { knowledgeBaseRef } from "@/lib/knowledge-helpers";
import { memo, useCallback, useEffect, useMemo, useRef, useState } from "react";
import dynamic from "next/dynamic";
import { MessageSquare } from "lucide-react";
import { useTranslation } from "react-i18next";
import { useCapabilityLabel } from "@/features/ui-layout/tokens";

import ChatComposer, { type PrefillInput } from "@/components/chat/home/ChatComposer";
import type { ComposeTabState } from "@/components/chat/home/ComposeTabContext";
import type { GradusComposerOptions } from "@/features/ui-layout/tm/composer/ComposerControls";
import { useUiLayout } from "@/hooks/useUiLayout";
import type { ContextBudget } from "@/components/chat/home/ContextBudgetChip";
import type { ResourceSelection } from "@/features/chat/ChatStateAdapter";
import type { CapabilityDef } from "@/features/capabilities/presentation";
import type { ComposerResourceCatalog } from "@/hooks/useComposerResources";
import type { SelectedHistorySession } from "@/components/chat/HistorySessionPicker";
import type { SelectedQuestionEntry } from "@/components/chat/QuestionBankPicker";
import { useAttachmentLimits } from "@/hooks/useAttachmentLimits";
import {
  ATTACHMENT_ERROR_MS,
  discardPending,
  fromMessageAttachment,
  hasAttachableFile,
  keptForNextMessage,
  type PendingAttachment,
  toOutgoingAttachment,
} from "@/features/chat/controllers/pending-attachments";
import type { MessageAttachment } from "@/features/chat/model/attachments";
import { useAttachmentIntake } from "@/features/chat/controllers/useAttachmentIntake";
import {
  listKnowledgeBases,
  type KnowledgeBaseSummary,
} from "@/features/knowledge/api/catalog";
import { listLLMOptions, type LLMOption } from "@/lib/llm-options";
import { getSubagentSettings } from "@/lib/subagents-api";
import type { LLMSelection } from "@/features/chat/model/protocol";
import {
  buildResearchWSConfig,
  createEmptyResearchConfig,
  validateResearchConfig,
  type DeepResearchFormConfig,
} from "@/lib/research-types";
import { workspaceActionNeedsConfiguration } from "@/lib/workspace-mode";

const HistorySessionPicker = dynamic(
  () => import("@/components/chat/HistorySessionPicker"),
  { ssr: false },
);
const QuestionBankPicker = dynamic(
  () => import("@/components/chat/QuestionBankPicker"),
  { ssr: false },
);
// Gradus layout: the ＋ menu's reference panels (see ChatWorkspace).
const HistoryReferencePanel = dynamic(
  () => import("@/features/ui-layout/tm/reference/ReferencePanels").then((module) => module.HistoryReferencePanel),
  { ssr: false },
);
const QuestionBankReferencePanel = dynamic(
  () => import("@/features/ui-layout/tm/reference/ReferencePanels").then((module) => module.QuestionBankReferencePanel),
  { ssr: false },
);
const PersonaPicker = dynamic(() => import("@/components/chat/PersonaPicker"), {
  ssr: false,
});
const CapabilityConfigCard = dynamic(
  () => import("@/components/chat/home/CapabilityConfigCard"),
  { ssr: false },
);
const ResearchConfigPanel = dynamic(
  () => import("@/components/research/ResearchConfigPanel"),
  { ssr: false },
);

/** Everything the user attached to this send; files are uploaded by then. */
export interface StandaloneComposerSubmission {
  content: string;
  /** Configuration for Quiz or Research. */
  config?: Record<string, unknown>;
  attachments: MessageAttachment[];
  knowledgeBases: string[];
  historyReferences: string[];
  questionNotebookReferences: number[];
  persona: string | null;
  llmSelection: LLMSelection | null;
  /**
   * How many times DeepTutor may consult the selected agent this turn, or
   * null when no agent is selected. Travels on the submission rather than in
   * `knowledgeBases` because it is a per-turn budget, and the caller is the
   * one that owns the request config it belongs in.
   */
  subagentBudget: number | null;
}

/** Single-entry capability list for surfaces locked to plain chat. */
const CHAT_ONLY_CAPABILITY = {
  value: "",
  label: "Chat",
  description: "Flexible conversation with any tool",
  icon: MessageSquare,
  allowedTools: [],
} satisfies CapabilityDef;

interface StandaloneComposerProps {
  /** Route a send. The composer clears its own transient selections after. */
  onSubmit: (submission: StandaloneComposerSubmission) => void;
  onCancelStreaming: () => void;
  isStreaming: boolean;
  /** Drives the composer's empty-state → conversation layout transition. */
  hasMessages: boolean;
  /** The live turn is paused on an ask_user card and needs an answer. */
  awaitingUserReply?: boolean;
  inputPlaceholder?: string;
  /** Context shown inside the box above the text. See ChatComposer. */
  inputHeader?: React.ReactNode;
  /**
   * Capability chip contents. Defaults to a locked "Chat" entry — pass a
   * one-entry list to relabel it, or several to make the chip a picker.
   */
  capabilities?: CapabilityDef[];
  activeCapValue?: string;
  onSelectCapability?: (value: string) => void;
  /** Drop the capability chip — for a surface that names its mode elsewhere. */
  showCapabilityChip?: boolean;
  /**
   * Knowledge-base scope and pinned model are session-level state on some
   * surfaces (mastery study) and composer-local on others (quiz follow-up).
   * Passing a value makes that control controlled; omitting it leaves the
   * composer owning it.
   */
  selectedKnowledgeBases?: string[];
  onKnowledgeBasesChange?: (names: string[]) => void;
  llmSelection?: LLMSelection | null;
  onLLMSelectionChange?: (selection: LLMSelection | null) => void;
  /**
   * The persona pinned for this conversation. Session-level like the KB scope
   * above: passing the pair mounts the toolbar's persona chip (and with it the
   * `/persona` slash command), omitting it leaves persona as the one-shot the
   * "+" menu offers. `ChatComposer` gates the chip on the setter's presence.
   */
  personaSelection?: string;
  onPersonaSelectionChange?: (persona: string) => void;
  /**
   * Which of the workspace's skills and MCP servers this conversation narrows
   * itself to, and what there is to narrow. Session-level like the persona
   * above: pass the trio and the "+" menu grows the Skills and MCP entries,
   * omit it and the conversation keeps inheriting its workspace untouched.
   * `ChatComposer` needs both halves — it hides an entry whose catalog is
   * empty — which is why a surface that passed neither showed no picker at all
   * while the chat page showed one for the same account (#1534).
   */
  resourceCatalog?: ComposerResourceCatalog;
  resourceSelection?: ResourceSelection;
  onResourceSelectionChange?: (selection: ResourceSelection) => void;
  /** Hide the My Agents reference entry. */
  agentsAvailable?: boolean;
  /** Receives a function that drops text into the textarea (ask_user chips). */
  prefillInputRef?: React.MutableRefObject<PrefillInput | null>;
  /** A message that could not be sent, to be put back; accepted once it is. */
  returnedMessage?: { content: string; attachments: MessageAttachment[] } | null;
  onReturnedMessageAccepted?: () => void;
  /** Attachments handed in from outside (a quoted selection), added once per
   *  ``id`` — the composer then owns them like any it picked itself. */
  seedAttachments?: { id: number; attachments: PendingAttachment[] } | null;
  /**
   * How full the model's context window was at the end of the last measured
   * turn. Omitted, the chip does not render — which is also what happens on a
   * transcript no backend has measured.
   */
  contextBudget?: ContextBudget | null;
  /** At the foot of a narrow pane — see ``ChatComposer``'s ``docked``. */
  docked?: boolean;
  /** A surface's own control at the far end of the tray (who answers). */
  trayEnd?: React.ReactNode;
  /**
   * Offer connected-agent consultation. Off where who answers is already the surface's own choice.
   */
  agentControls?: boolean;
  /** The Gradus composer's mode and switches; see ``ChatComposer``. */
  gradus?: GradusComposerOptions;
  /** The panel's Compose tab, for a composer that lives inside the panel. */
  composeTab?: ComposeTabState;
  composeOwner?: string;
  composeTabHost?: HTMLElement | null;
  onOpenComposeTab?: () => void;
  onCloseComposeTab?: () => void;
  onCloseComposePanel?: () => void;
}

function StandaloneComposerImpl({
  onSubmit,
  onCancelStreaming,
  isStreaming,
  hasMessages,
  awaitingUserReply = false,
  inputPlaceholder,
  inputHeader,
  capabilities,
  activeCapValue,
  onSelectCapability,
  showCapabilityChip = true,
  selectedKnowledgeBases: controlledKnowledgeBases,
  onKnowledgeBasesChange,
  llmSelection: controlledLLMSelection,
  onLLMSelectionChange,
  personaSelection,
  onPersonaSelectionChange,
  resourceCatalog,
  resourceSelection,
  onResourceSelectionChange,
  agentsAvailable = false,
  prefillInputRef: outerPrefillInputRef,
  returnedMessage = null,
  onReturnedMessageAccepted,
  seedAttachments = null,
  contextBudget = null,
  docked = false,
  trayEnd,
  agentControls = true,
  gradus,
  composeTab,
  composeOwner,
  composeTabHost = null,
  onOpenComposeTab,
  onCloseComposeTab,
  onCloseComposePanel,
}: StandaloneComposerProps) {
  const { t } = useTranslation();
  const isLearningMode = gradus?.mode === "learning";

  // ── Composer DOM refs ─────────────────────────────────────────
  const composerRef = useRef<HTMLDivElement>(null);
  const gradusPanels = useUiLayout() === "tm" && Boolean(gradus);
  const capMenuRef = useRef<HTMLDivElement>(null);
  const capBtnRef = useRef<HTMLButtonElement>(null);
  const spaceMenuRef = useRef<HTMLDivElement>(null);
  const spaceBtnRef = useRef<HTMLButtonElement>(null);
  const dragCounter = useRef(0);

  // ── Composer local state ──────────────────────────────────────
  const [attachments, setAttachments] = useState<PendingAttachment[]>([]);
  const focusInputRef = useRef<(() => void) | null>(null);
  const [seededId, setSeededId] = useState<number | null>(null);
  if (seedAttachments && seedAttachments.id !== seededId) {
    setSeededId(seedAttachments.id);
    setAttachments((prev) => [...prev, ...seedAttachments.attachments]);
  }
  useEffect(() => {
    if (seededId !== null) focusInputRef.current?.();
  }, [seededId]);
  const attachmentLimits = useAttachmentLimits();
  const [attachmentError, setAttachmentError] = useState<string | null>(null);
  const attachmentErrorTimer = useRef<ReturnType<typeof setTimeout> | null>(
    null,
  );
  const [dragging, setDragging] = useState(false);
  const [capMenuOpen, setCapMenuOpen] = useState(false);
  const resourceReuse = useResourceReusePolicy("standalone");
  const [spaceMenuOpen, setSpaceMenuOpen] = useState(false);
  const [researchConfig, setResearchConfig] = useState<DeepResearchFormConfig>(
    createEmptyResearchConfig(),
  );
  const [capabilityConfigConfirmed, setCapabilityConfigConfirmed] =
    useState(false);

  const [ownKnowledgeBases, setOwnKnowledgeBases] = useState<string[]>([]);
  const selectedKnowledgeBases = controlledKnowledgeBases ?? ownKnowledgeBases;
  const effectiveKnowledgeBases = isLearningMode ? [] : selectedKnowledgeBases;
  const [selectedHistorySessions, setSelectedHistorySessions] = useState<
    SelectedHistorySession[]
  >([]);
  const [selectedQuestionEntries, setSelectedQuestionEntries] = useState<
    SelectedQuestionEntry[]
  >([]);
  const [selectedPersona, setSelectedPersona] = useState<string | null>(null);

  // ── Picker dialog visibility ──────────────────────────────────
  const [showHistoryPicker, setShowHistoryPicker] = useState(false);
  const [showQuestionBankPicker, setShowQuestionBankPicker] = useState(false);
  const [showPersonaPicker, setShowPersonaPicker] = useState(false);
  // Chrome for the toolbar's persona chip. Local even when the value itself is
  // the caller's: whether a dropdown is open is nobody else's business.
  const [personaSelectorOpen, setPersonaSelectorOpen] = useState(false);

  // ── Shared data (KBs + LLMs) ──────────────────────────────────
  const [knowledgeBases, setKnowledgeBases] = useState<KnowledgeBaseSummary[]>(
    [],
  );
  const [llmOptions, setLLMOptions] = useState<LLMOption[]>([]);
  const [activeLLMDefault, setActiveLLMDefault] = useState<LLMSelection | null>(
    null,
  );
  const [ownLLMSelection, setOwnLLMSelection] = useState<LLMSelection | null>(
    null,
  );
  const llmSelection = controlledLLMSelection ?? ownLLMSelection;
  const [llmOptionsLoading, setLLMOptionsLoading] = useState(true);
  const [llmOptionsError, setLLMOptionsError] = useState(false);

  useEffect(() => {
    let cancelled = false;
    const run = async () => {
      try {
        const list = await listKnowledgeBases({ force: false });
        if (!cancelled) setKnowledgeBases(list);
      } catch {
        if (!cancelled) setKnowledgeBases([]);
      }
    };
    void run();
    return () => {
      cancelled = true;
    };
  }, []);

  // Connected subagents arrive as `type: subagent` knowledge bases and travel
  // the same request path, but they are a different question — "who else
  // should DeepTutor ask" rather than "what should it read" — so they get
  // their own chip and never appear in the knowledge picker.
  const agentNameSet = useMemo(
    () =>
      new Set(
        knowledgeBases
          .filter((kb) => kb.metadata?.type === "subagent" && kb.metadata?.agent_kind !== "partner")
          .map((kb) => kb.name),
      ),
    [knowledgeBases],
  );
  const kbOptions = useMemo(
    () => knowledgeBases.filter((kb) => kb.metadata?.type !== "subagent"),
    [knowledgeBases],
  );
  const effectiveKbOptions = isLearningMode ? [] : kbOptions;
  const agentOptions = useMemo(
    () =>
      knowledgeBases
        .filter((kb) => kb.metadata?.type === "subagent" && kb.metadata?.agent_kind !== "partner")
        .map((kb) => ({
          name: kb.name,
          kind: kb.metadata?.agent_kind as string | undefined,
        })),
    [knowledgeBases],
  );

  useEffect(() => {
    let cancelled = false;
    const run = async () => {
      setLLMOptionsLoading(true);
      try {
        const payload = await listLLMOptions();
        if (cancelled) return;
        setLLMOptions(payload.options);
        setActiveLLMDefault(payload.active);
        setLLMOptionsError(false);
      } catch {
        if (cancelled) return;
        setLLMOptionsError(true);
        setLLMOptions([]);
        setActiveLLMDefault(null);
      } finally {
        if (!cancelled) setLLMOptionsLoading(false);
      }
    };
    void run();
    return () => {
      cancelled = true;
    };
  }, []);

  // Default to the server-side active LLM until the user picks one. A
  // controlled surface owns that decision itself.
  useEffect(() => {
    if (controlledLLMSelection !== undefined) return;
    if (ownLLMSelection || !activeLLMDefault) return;
    setOwnLLMSelection(activeLLMDefault);
  }, [activeLLMDefault, controlledLLMSelection, ownLLMSelection]);

  const applyLLMSelection = useCallback(
    (selection: LLMSelection | null) => {
      if (controlledLLMSelection === undefined) setOwnLLMSelection(selection);
      onLLMSelectionChange?.(selection);
    },
    [controlledLLMSelection, onLLMSelectionChange],
  );

  const applyKnowledgeBases = useCallback(
    (names: string[]) => {
      if (controlledKnowledgeBases === undefined) setOwnKnowledgeBases(names);
      onKnowledgeBasesChange?.(names);
    },
    [controlledKnowledgeBases, onKnowledgeBasesChange],
  );

  // Click-outside handlers for menu chrome (cap / space).
  useEffect(() => {
    if (!capMenuOpen && !spaceMenuOpen) return;
    const handler = (event: MouseEvent) => {
      const target = event.target as Node | null;
      if (!target) return;
      if (
        capMenuOpen &&
        capMenuRef.current &&
        !capMenuRef.current.contains(target) &&
        capBtnRef.current &&
        !capBtnRef.current.contains(target)
      ) {
        setCapMenuOpen(false);
      }
      if (
        spaceMenuOpen &&
        spaceMenuRef.current &&
        !spaceMenuRef.current.contains(target) &&
        spaceBtnRef.current &&
        !spaceBtnRef.current.contains(target)
      ) {
        setSpaceMenuOpen(false);
      }
    };
    document.addEventListener("mousedown", handler);
    return () => document.removeEventListener("mousedown", handler);
  }, [capMenuOpen, spaceMenuOpen]);

  // ── Attachment helpers ────────────────────────────────────────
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
    limits: attachmentLimits,
    showError: showAttachmentError,
    t,
  });

  const removeAttachment = useCallback((index: number) => {
    const removed = attachments[index];
    if (!removed) return;
    discardPending(removed);
    setAttachments((prev) => prev.filter((item) => item !== removed));
  }, [attachments]);

  const ownPrefillInputRef = useRef<PrefillInput | null>(null);
  const prefillInputRef = outerPrefillInputRef ?? ownPrefillInputRef;
  useEffect(() => {
    if (!returnedMessage || !prefillInputRef.current) return;
    onReturnedMessageAccepted?.();
    prefillInputRef.current(returnedMessage.content, { keep: true });
    const back = returnedMessage.attachments
      .map(fromMessageAttachment)
      .filter((item) => item !== null);
    setAttachments((prev) => [...back, ...prev]);
  }, [onReturnedMessageAccepted, prefillInputRef, returnedMessage]);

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

  // ── Drag-and-drop on the composer surface ─────────────────────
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
    if (dragCounter.current <= 0) {
      dragCounter.current = 0;
      setDragging(false);
    }
  }, []);
  const handleDragOver = useCallback((e: React.DragEvent) => {
    e.preventDefault();
    e.stopPropagation();
  }, []);
  const handleDrop = useCallback(
    async (e: React.DragEvent) => {
      e.preventDefault();
      e.stopPropagation();
      dragCounter.current = 0;
      setDragging(false);
      await handleAddFiles(Array.from(e.dataTransfer.files));
    },
    [handleAddFiles],
  );

  // ── Picker handlers ───────────────────────────────────────────
  const handleToggleKB = useCallback(
    (name: string) => {
      if (selectedKnowledgeBases.includes(name)) {
        applyKnowledgeBases(selectedKnowledgeBases.filter((kb) => kb !== name));
        return;
      }
      applyKnowledgeBases([...selectedKnowledgeBases, name]);
    },
    [applyKnowledgeBases, selectedKnowledgeBases],
  );

  // The selected agent lives *in* `selectedKnowledgeBases` — one list reaches
  // the backend, and an agent is a member of it — so there is no second piece
  // of state to keep in step. What the pickers see is the split view of it.
  const selectedAgent = useMemo(
    () => selectedKnowledgeBases.find((name) => agentNameSet.has(name)) ?? null,
    [agentNameSet, selectedKnowledgeBases],
  );
  const selectedKbOnly = useMemo(
    () => selectedKnowledgeBases.filter((name) => !agentNameSet.has(name)),
    [agentNameSet, selectedKnowledgeBases],
  );
  const handleSelectAgent = useCallback(
    (name: string | null) => {
      // Single-select: drop whichever agent was there, then add the new one.
      const withoutAgents = selectedKnowledgeBases.filter(
        (item) => !agentNameSet.has(item),
      );
      applyKnowledgeBases(name ? [...withoutAgents, name] : withoutAgents);
    },
    [agentNameSet, applyKnowledgeBases, selectedKnowledgeBases],
  );

  // Seeded from the configured default; the chip's stepper overrides it for
  // the next turn. Null until the setting loads, which is also what "no agent
  // selected" looks like — neither case has a budget to send.
  const [subagentBudget, setSubagentBudget] = useState<number | null>(null);

  useEffect(() => {
    let cancelled = false;
    void getSubagentSettings()
      .then((settings) => {
        if (!cancelled) setSubagentBudget(settings.consult_budget);
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, []);

  const handleClearPersona = useCallback(() => setSelectedPersona(null), []);
  const handleRemoveHistory = useCallback((sessionId: string) => {
    setSelectedHistorySessions((prev) =>
      prev.filter((s) => s.sessionId !== sessionId),
    );
  }, []);
  const handleRemoveQuestion = useCallback((entryId: number) => {
    setSelectedQuestionEntries((prev) => prev.filter((e) => e.id !== entryId));
  }, []);

  // ── References payloads ───────────────────────────────────────


  const capabilityLabel = useCapabilityLabel();
  const resolvedCapabilities = useMemo(() => {
    const list = capabilities?.length ? capabilities : [CHAT_ONLY_CAPABILITY];
    return list.map((capability) => ({
      ...capability,
      label: capabilityLabel(capability),
      description: t(capability.description),
    }));
  }, [capabilities, capabilityLabel, t]);
  const activeCap =
    resolvedCapabilities.find(
      (capability) => capability.value === activeCapValue,
    ) ?? resolvedCapabilities[0];
  const isResearchMode = activeCap.value === "deep_research";
  const capabilityNeedsConfig = workspaceActionNeedsConfiguration(
    activeCap.value,
  );
  const researchValidation = useMemo(
    () => validateResearchConfig(researchConfig),
    [researchConfig],
  );
  const selectCapability = useCallback(
    (value: string) => {
      setCapabilityConfigConfirmed(false);
      setCapMenuOpen(false);
      onSelectCapability?.(value);
    },
    [onSelectCapability],
  );

  const handleSend = useCallback(
    async (content: string) => {
      if (isStreaming && !awaitingUserReply) return;
      const hasReferences =
        attachments.length > 0 ||
        selectedHistorySessions.length > 0 ||
        selectedQuestionEntries.length > 0 ||
        !!selectedPersona;
      if (!content.trim() && !hasReferences) return;

      let config: Record<string, unknown> | undefined;
      const outgoingAttachments = attachments.map(toOutgoingAttachment);
      if (isResearchMode) {
        if (!researchValidation.valid) return;
        config = buildResearchWSConfig(researchConfig);
      }

      config = { ...(config ?? {}), _resource_reuse: resourceReuse.policy,
        _persistent_knowledge_bases: retainedKnowledgeBases(effectiveKnowledgeBases, agentNameSet, resourceReuse.policy) };
      onSubmit({
        content,
        config,
        attachments: outgoingAttachments,
        knowledgeBases: effectiveKnowledgeBases,
        historyReferences: selectedHistorySessions.map((s) => s.sessionId),
        questionNotebookReferences: selectedQuestionEntries.map((e) => e.id),
        persona: selectedPersona,
        llmSelection,
        subagentBudget: selectedAgent ? subagentBudget : null,
      });
      // An answer to the tutor's question is words only; the rest is for the next message.
      if (awaitingUserReply) return;

      // One-shot references are consumed by the send; the knowledge-base
      // scope is sticky and deliberately survives it.
      setAttachments((prev) =>
        resourceReuse.policy.attachments ? keptForNextMessage(prev) : [],
      );
      if (!resourceReuse.policy.chat_history) setSelectedHistorySessions([]);
      if (!resourceReuse.policy.question_bank) setSelectedQuestionEntries([]);
      if (!resourceReuse.policy.persona) setSelectedPersona(null);
      applyKnowledgeBases(retainedKnowledgeBases(effectiveKnowledgeBases, agentNameSet, resourceReuse.policy));
      if (onResourceSelectionChange) {
        const current = resourceSelection ?? { skills: [], mcp: [] };
        onResourceSelectionChange({
          skills: resourceReuse.policy.skills ? current.skills : [],
          mcp: resourceReuse.policy.mcp ? current.mcp : [],
        });
      }
    },
    [
      resourceReuse, applyKnowledgeBases, agentNameSet, onResourceSelectionChange, resourceSelection,
      attachments,
      awaitingUserReply,
      isStreaming,
      isResearchMode,
      llmSelection,
      onSubmit,
      researchConfig,
      researchValidation.valid,
      selectedAgent,
      selectedHistorySessions,
      effectiveKnowledgeBases,
      selectedPersona,
      selectedQuestionEntries,
      subagentBudget,
    ],
  );

  const capabilityConfigSection = capabilityNeedsConfig ? (
    <div className="mx-auto mb-2 w-full max-w-[720px] px-3">
        <CapabilityConfigCard
          capability="deep_research"
          confirmed={capabilityConfigConfirmed}
          canConfirm={researchValidation.valid}
          validationErrors={Object.values(researchValidation.errors)}
          onConfirm={() => setCapabilityConfigConfirmed(true)}
        >
          <ResearchConfigPanel
            value={researchConfig}
            errors={researchValidation.errors}
            onChange={(next) => {
              setResearchConfig(next);
              setCapabilityConfigConfirmed(false);
            }}
          />
        </CapabilityConfigCard>
    </div>
  ) : null;

  return (
    <ResourceReuseContext.Provider value={resourceReuse}>
      {capabilityConfigSection}
      <ChatComposer
        isBesideConversation
        composerRef={composerRef}
        capMenuRef={capMenuRef}
        capBtnRef={capBtnRef}
        spaceMenuRef={spaceMenuRef}
        spaceBtnRef={spaceBtnRef}
        dragCounter={dragCounter}
        dragging={dragging}
        capMenuOpen={capMenuOpen}
        spaceMenuOpen={spaceMenuOpen}
        hasMessages={hasMessages}
        composeTab={composeTab}
        composeOwner={composeOwner}
        composeTabHost={composeTabHost}
        onOpenComposeTab={onOpenComposeTab}
        onCloseComposeTab={onCloseComposeTab}
        onCloseComposePanel={onCloseComposePanel}
        contextBudget={contextBudget ?? null}
        attachments={attachments}
        preparingAttachments={preparingAttachments}
        attachmentError={attachmentError}
        activeCap={activeCap}
        knowledgeBases={effectiveKbOptions}
        connectedAgents={agentOptions}
        selectedAgent={selectedAgent}
        onSelectAgent={agentControls ? handleSelectAgent : undefined}
        subagentBudget={subagentBudget}
        onSubagentBudgetChange={setSubagentBudget}
        personaSelection={personaSelection}
        onPersonaSelectionChange={onPersonaSelectionChange}
        resourceCatalog={resourceCatalog}
        resourceSelection={resourceSelection}
        onResourceSelectionChange={onResourceSelectionChange}
        personaSelectorOpen={personaSelectorOpen}
        onPersonaSelectorOpenChange={setPersonaSelectorOpen}
        llmOptions={llmOptions}
        activeLLMDefault={activeLLMDefault}
        llmSelection={llmSelection}
        llmOptionsLoading={llmOptionsLoading}
        llmOptionsError={llmOptionsError}
        selectedHistorySessions={selectedHistorySessions}
        selectedAgentSessions={[]}
        selectedQuestionEntries={selectedQuestionEntries}
        selectedPersona={selectedPersona}
        selectedKnowledgeBases={isLearningMode ? [] : selectedKbOnly}
        isStreaming={isStreaming}
        awaitingUserReply={awaitingUserReply}
        capabilityNeedsConfig={capabilityNeedsConfig}
        capabilityConfigConfirmed={capabilityConfigConfirmed}
        onRequestConfigConfirm={() => setCapabilityConfigConfirmed(false)}
        capabilities={resolvedCapabilities}
        onSetCapMenuOpen={setCapMenuOpen}
        onSetSpaceMenuOpen={setSpaceMenuOpen}
        onToggleKB={handleToggleKB}
        onSelectLLM={applyLLMSelection}
        onSelectHistoryPicker={() => setShowHistoryPicker(true)}
        agentsAvailable={agentsAvailable}
        onSelectAgentsPicker={() => {}}
        onSelectQuestionBankPicker={() => setShowQuestionBankPicker(true)}
        onSelectPersonaPicker={() => setShowPersonaPicker(true)}
        onClearPersona={handleClearPersona}
        onSend={handleSend}
        onRemoveAttachment={removeAttachment}
        onRemoveHistory={handleRemoveHistory}
        onRemoveAgent={() => {}}
        onRemoveQuestion={handleRemoveQuestion}
        onDragEnter={handleDragEnter}
        onDragLeave={handleDragLeave}
        onDragOver={handleDragOver}
        onDrop={handleDrop}
        onPaste={handlePaste}
        onAddFiles={handleAddFiles}
        onRestoreAttachments={handleRestoreAttachments}
        onSelectCapability={selectCapability}
        showCapabilityChip={showCapabilityChip}
        docked={docked}
        trayEnd={trayEnd}
        gradus={gradus}
        onCancelStreaming={onCancelStreaming}
        prefillInputRef={prefillInputRef}
        focusInputRef={focusInputRef}
        inputPlaceholder={inputPlaceholder}
        inputHeader={inputHeader}
      />

      {gradusPanels ? (
        <>
          <HistoryReferencePanel
            open={showHistoryPicker}
            onClose={() => setShowHistoryPicker(false)}
            onApply={(sessions: SelectedHistorySession[]) => setSelectedHistorySessions(sessions)}
            anchorRef={composerRef}
          />
          <QuestionBankReferencePanel
            open={showQuestionBankPicker}
            initialSelected={selectedQuestionEntries}
            onClose={() => setShowQuestionBankPicker(false)}
            onApply={(entries: SelectedQuestionEntry[]) => setSelectedQuestionEntries(entries)}
            anchorRef={composerRef}
          />
        </>
      ) : null}
      {gradusPanels ? null : (
        <>
          <HistorySessionPicker
            open={showHistoryPicker}
            onClose={() => {
              setShowHistoryPicker(false);
              setSpaceMenuOpen(true);
            }}
            onApply={(sessions: SelectedHistorySession[]) => {
              setSelectedHistorySessions(sessions);
              setShowHistoryPicker(false);
            }}
          />
          <QuestionBankPicker
            open={showQuestionBankPicker}
            initialSelected={selectedQuestionEntries}
            onClose={() => {
              setShowQuestionBankPicker(false);
              setSpaceMenuOpen(true);
            }}
            onApply={(entries: SelectedQuestionEntry[]) => {
              setSelectedQuestionEntries(entries);
              setShowQuestionBankPicker(false);
            }}
          />
        </>
      )}
      <PersonaPicker
        open={showPersonaPicker}
        initialPersona={selectedPersona}
        onClose={() => {
          setShowPersonaPicker(false);
          setSpaceMenuOpen(true);
        }}
        onApply={(persona: string | null) => {
          setSelectedPersona(persona);
          setShowPersonaPicker(false);
        }}
      />
    </ResourceReuseContext.Provider>
  );
}

const StandaloneComposer = memo(StandaloneComposerImpl);
export default StandaloneComposer;
export type { StandaloneComposerProps };
