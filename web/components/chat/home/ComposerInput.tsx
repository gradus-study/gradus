// Modified by the Gradus project, 2026.
"use client";

import {
  forwardRef,
  memo,
  useCallback,
  useEffect,
  useId,
  useImperativeHandle,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type RefObject,
} from "react";
import { createPortal } from "react-dom";
import { useTranslation } from "react-i18next";
import { Bot, Check, PanelRightOpen, UserRound } from "lucide-react";
import ChatSpaceMenu, {
  type ChatSpaceSelectionCounts,
} from "@/components/chat/space/ChatSpaceMenu";
import { agentGlyph } from "@/components/agents/agent-icons";
import { MarkdownEditor } from "@/components/editor/MarkdownEditor";
import type { MarkdownEditorApi } from "@/components/editor/MarkdownEditorImpl";
import { useLazyMarkdownEditor } from "@/components/editor/useLazyMarkdownEditor";
import { useDevice } from "@/hooks/useDevice";

import { isImeComposing, shouldSubmitOnEnter } from "@/lib/composer-keyboard";
import {
  clampEditorSelection,
  selectionAtEnd,
  type EditorSelection,
} from "@/lib/editor/editorSelection";
import { useComposerDraft } from "@/lib/editor/useComposerDraft";
import { imeCompositionField } from "@/lib/editor/imeComposition";
import { SHORTCUTS } from "@/lib/shortcuts";
import { useAutoSizedTextarea } from "@/lib/use-auto-sized-textarea";
import { useImeComposing } from "@/lib/use-ime-composing";
import { IconButton } from "@/shared/ui/IconButton";
import { ComposerLead, type LeadToken } from "./ComposerLead";
import {
  composeTabOwnedBy,
  composeTabShowing as composeTabShowingFor,
  mainComposeOwner,
  noComposeTab,
  type ComposeTabState,
} from "./ComposeTabContext";
import type { EditorView } from "@codemirror/view";

/** The lead strip overhangs by its tokens' own padding; text starts a gap after it. */
const LEAD_BLEED = 6;
const LEAD_GAP = 4;
const COMPOSER_MAX_HEIGHT = 200;
const COMPOSER_MAX_LENGTH = 32000;

interface ComposerInputProps {
  textareaRef: RefObject<HTMLElement | null>;
  isStreaming?: boolean;
  // When true, parent has attachments/references queued and will accept a
  // send even if the text body is empty. Without this, Enter would silently
  // do nothing for an attachment-only message.
  canSendEmpty: boolean;
  onSend: (content: string) => boolean | void;
  onInputChange: (content: string) => void;
  onPaste: (e: React.ClipboardEvent) => void;
  selectedCounts: ChatSpaceSelectionCounts;
  /**
   * Hide the Knowledge entry in the @ menu. Knowledge now lives in the
   * toolbar KnowledgeSelector chip, so this is currently always false —
   * kept as a prop in case a surface wants the @ entry back.
   */
  knowledgeAvailable: boolean;
  /** Hide the Persona entry (main chat: persona has its own selector). */
  personaAvailable: boolean;
  /**
   * Connected subagents selectable via the ``@`` mention. When provided, ``@``
   * opens an agent picker (the main-chat behavior) instead of the Space menu;
   * surfaces that omit this (e.g. the quiz follow-up) keep the Space menu on @.
   */
  connectedAgents?: { name: string; kind?: string }[];
  selectedAgent?: string | null;
  onSelectAgent?: (name: string | null) => void;
  onSelectAttach: () => void;
  onSelectKnowledge?: () => void;
  onSelectHistoryPicker: () => void;
  onSelectAgentsPicker?: () => void;
  /** Hide the My Agents entry (e.g. the quiz follow-up surface). */
  agentsAvailable?: boolean;
  onSelectQuestionBankPicker: () => void;
  onSelectPersonaPicker: () => void;
  /**
   * Opens the session persona selector from `/persona`. Surfaces without
   * session personas (e.g. quiz follow-up) omit this command.
   */
  onOpenPersonaSelector?: () => void;
  /**
   * Override the default placeholder. When unset, falls back to the
   * main chat ("How can I help you today?") defaults.
   */
  placeholder?: string;
  /**
   * Minimum editor height in pixels. The editor grows past this as the user
   * types. Bumped on the empty-state composer so the resting box looks
   * inviting rather than crammed.
   */
  minHeight?: number;
  /**
   * What this message uses — skills and connectors from the tray — written
   * at the start of the text. Backspace at the very start marks the last
   * one, and a second Backspace removes it.
   */
  lead?: LeadToken[];
  /**
   * Conversation whose `localStorage` draft this composer owns. Omitted/null
   * disables draft persistence (surfaces without a session).
   */
  draftSessionId?: string | null;
  /** See `ChatComposer`. */
  draftConversation?: number;
  /**
   * Put the caret in the composer on mount, and again when the lazy editor
   * replaces the fallback textarea. A new conversation uses this; one that
   * already has messages does not.
   */
  autoFocus?: boolean;
  /**
   * The right sidebar's Compose tab — whether it exists, which composer owns
   * its draft, and whether it is the visible tab. ``owner`` is compared with
   * ``composeOwner``; the panel owns only tab state, never the text.
   *
   * Owner and visibility are separate on purpose. A tab claimed by another
   * composer (a follow-up expanded while this one was expanded) or hidden
   * behind another sidebar tab has not closed, so this composer hands its
   * draft back to the inline editor without moving the caret.
   */
  composeTab?: ComposeTabState;
  /** This composer's identity in the tab's owner field. */
  composeOwner?: string;
  /** The Compose tab's body, rendered by the sidebar. */
  composeTabHost?: HTMLElement | null;
  /**
   * Open the sidebar and focus its Compose tab. Absent on surfaces with no
   * sidebar (a side chat), where the expand control and shortcut stay off.
   */
  onOpenComposeTab?: () => void;
  /** Close the Compose tab, returning the draft to the inline composer. */
  onCloseComposeTab?: () => void;
  /**
   * Close the whole panel, not just the Compose tab. Phones show the sidebar
   * full-screen, so collapsing or sending from the tab must also dismiss the
   * sheet that would otherwise sit on Activity with the inline composer
   * hidden behind it.
   */
  onCloseComposePanel?: () => void;
}

export interface ComposerInputHandle {
  clear: () => void;
  getValue: () => string;
  /**
   * Programmatically replace the editor contents (used by the
   * ``AskUserOptions`` chip click handler — picks an option, prefills
   * the composer, leaves it to the user to edit/send rather than
   * auto-firing the message).
   */
  setValue: (value: string) => void;
  /** Put the caret in whichever editing surface is currently active. */
  focus: () => void;
  /** Whether the composer or the side panel currently owns focus. */
  isFocused: () => boolean;
  /** Run UI actions after a pending IME commit has reached the composer state. */
  runAfterComposition: (action: () => void) => void;
}

interface ComposerKeyEvent {
  key: string;
  shiftKey?: boolean;
  metaKey?: boolean;
  ctrlKey?: boolean;
  altKey?: boolean;
  code?: string;
  repeat?: boolean;
  isComposing?: boolean;
  keyCode?: number;
  which?: number;
  nativeEvent?: {
    isComposing?: boolean;
    keyCode?: number;
    which?: number;
  };
}

export function shouldOpenAtPopup(value: string, cursorPos: number): boolean {
  const prefix = value.slice(0, cursorPos);
  return /(^|\s)@[^\s]*$/.test(prefix);
}

export function stripTrailingAtMention(value: string): string {
  return value.replace(/(^|\s)@[^\s]*$/, "$1").replace(/\s+$/, "");
}

/** The text typed after a trailing ``@`` (the agent-mention query), or "". */
export function atMentionQuery(value: string, cursorPos: number): string {
  const match = /(^|\s)@([^\s]*)$/.exec(value.slice(0, cursorPos));
  return match ? match[2] : "";
}

type SlashCommand = "persona";

/** Slash commands only match at the start of the composer. */
export function matchingSlashCommands(
  value: string,
  cursorPos: number,
  enabled: readonly SlashCommand[] = ["persona"],
): SlashCommand[] {
  const match = /^\/([a-z]*)$/i.exec(value.slice(0, cursorPos));
  if (!match) return [];
  const query = match[1].toLowerCase();
  return enabled.filter((command) => command.startsWith(query));
}

export function shouldOpenSlashPopup(
  value: string,
  cursorPos: number,
): boolean {
  return matchingSlashCommands(value, cursorPos).length > 0;
}

function isExpandEditorShortcut(event: ComposerKeyEvent): boolean {
  if (!event.shiftKey || !(event.metaKey || event.ctrlKey)) return false;
  return event.code === "KeyE" || event.key?.toLowerCase() === "e";
}

export const ComposerInput = memo(
  forwardRef<ComposerInputHandle, ComposerInputProps>(function ComposerInput(
    {
      textareaRef,
      isStreaming = false,
      canSendEmpty,
      onSend,
      onInputChange,
      onPaste,
      selectedCounts,
      knowledgeAvailable,
      personaAvailable,
      connectedAgents = [],
      selectedAgent = null,
      onSelectAgent,
      onSelectAttach,
      onSelectKnowledge,
      onSelectHistoryPicker,
      onSelectAgentsPicker,
      agentsAvailable = true,
      onSelectQuestionBankPicker,
      onSelectPersonaPicker,
      onOpenPersonaSelector,
      placeholder,
      minHeight = 28,
      lead = [],
      draftSessionId,
      draftConversation,
      autoFocus = false,
      composeTab = noComposeTab,
      composeOwner = mainComposeOwner,
      composeTabHost = null,
      onOpenComposeTab,
      onCloseComposeTab,
      onCloseComposePanel,
    },
    ref,
  ) {
    const { t } = useTranslation();
    const { isMobile } = useDevice();
    /** This composer's draft lives in the sidebar tab. */
    const ownsComposeTab = composeTabOwnedBy(composeTab, composeOwner);
    /** …and the panel is showing it right now. */
    const composeTabShowing = composeTabShowingFor(composeTab, composeOwner);
    const [input, setInput] = useState("");
    const [leadWidth, setLeadWidth] = useState(0);
    const [armed, setArmed] = useState(false);
    const [scrolled, setScrolled] = useState(false);
    const indent = lead.length && leadWidth ? leadWidth - LEAD_BLEED + LEAD_GAP : 0;
    const [showAtPopup, setShowAtPopup] = useState(false);
    const [showSlashPopup, setShowSlashPopup] = useState(false);
    const [slashCommands, setSlashCommands] = useState<SlashCommand[]>([]);
    const [activeSlashIndex, setActiveSlashIndex] = useState(0);
    const [atQuery, setAtQuery] = useState("");
    const [selection, setSelection] = useState<EditorSelection>({ anchor: 0, head: 0 });
    // The Compose tab editor's creation-time caret. State rather than a ref:
    // it is read as a prop during render, and CodeMirror only reads it once,
    // when the editor instance is constructed.
    const [panelInitialSelection, setPanelInitialSelection] =
      useState<EditorSelection | null>(null);
    const slashListId = useId();
    const availableSlashCommands = useMemo<SlashCommand[]>(
      () => (onOpenPersonaSelector ? ["persona"] : []),
      [onOpenPersonaSelector],
    );
    // Main chat passes ``onSelectAgent`` → ``@`` picks a connected agent. Other
    // surfaces (quiz follow-up) omit it and keep the @ Space menu.
    const agentMentionMode = Boolean(onSelectAgent);
    const filteredAgents = useMemo(
      () =>
        agentMentionMode
          ? connectedAgents.filter((agent) =>
              agent.name.toLowerCase().includes(atQuery.toLowerCase()),
            )
          : [],
      [agentMentionMode, atQuery, connectedAgents],
    );

    // Latest text mirrored into a ref by the change handlers (never updated
    // during render). The @space handlers, draft persistence and the
    // imperative handle read from this ref so their identities stay stable
    // across keystrokes, letting `memo` on ChatSpaceMenu actually skip
    // re-renders when `showAtPopup` doesn't change.
    const inputRef = useRef("");
    const selectionRef = useRef<EditorSelection>({ anchor: 0, head: 0 });
    const composerApiRef = useRef<MarkdownEditorApi | null>(null);
    const panelApiRef = useRef<MarkdownEditorApi | null>(null);
    // The sidebar owns the tab, so this mirrors its report. The open/close
    // callbacks below also write it optimistically, before the report lands.
    // It means "this composer owns the draft", not "the tab is visible".
    const composeOpenRef = useRef(ownsComposeTab);
    useEffect(() => {
      composeOpenRef.current = ownsComposeTab;
    }, [ownsComposeTab]);
    const pendingComposerFocusRef = useRef(false);
    const restoreComposerSelectionRef = useRef<EditorSelection | null>(null);
    const composerRootRef = useRef<HTMLDivElement | null>(null);
    const fallbackRef = useRef<HTMLTextAreaElement | null>(null);
    const fallbackResizeRef = useRef<(() => void) | null>(null);
    const fallbackWasFocusedRef = useRef(false);
    const [fallbackComposing, setFallbackComposing] = useState(false);
    const commitFallbackRef = useRef<(() => void) | null>(null);
    const {
      isComposingRef,
      onCompositionStart,
      onCompositionUpdate,
      onCompositionEnd,
      onCompositionBlur,
      onCompositionEvidence,
      runAfterComposition,
    } = useImeComposing(
      () => {
        commitFallbackRef.current?.();
        fallbackResizeRef.current?.();
        setFallbackComposing(false);
      },
      undefined,
      { deferCompositionEnd: true },
    );
    const { Editor: LazyEditor, status: editorStatus } = useLazyMarkdownEditor();

    // Helper that always updates state and ref together so they can't drift.
    const setInputBoth = useCallback((value: string) => {
      inputRef.current = value;
      setInput(value);
    }, []);

    const activeEditorApi = useCallback(
      () =>
        (composeOpenRef.current ? panelApiRef.current : null) ??
        composerApiRef.current,
      [],
    );

    const setFallbackRef = useCallback(
      (node: HTMLTextAreaElement | null) => {
        fallbackRef.current = node;
        if (node && textareaRef) textareaRef.current = node;
      },
      [textareaRef],
    );

    // Uncontrolled while typing: React must never restore an old controlled
    // value over WebKit's marked text. Only external/committed changes sync.
    useLayoutEffect(() => {
      const node = fallbackRef.current;
      if (!node || isComposingRef.current || node.value === input) return;
      node.value = input;
    }, [input, isComposingRef]);

    const resizeFallback = useAutoSizedTextarea(fallbackRef, input, {
      min: minHeight,
      max: COMPOSER_MAX_HEIGHT,
      isComposingRef,
    });
    useLayoutEffect(() => {
      fallbackResizeRef.current = resizeFallback;
    }, [resizeFallback]);

    const closeAllPopups = useCallback(() => {
      setShowAtPopup(false);
      setShowSlashPopup(false);
    }, []);

    const updateSlashPopup = useCallback((value: string, cursorPos: number) => {
      const matches = matchingSlashCommands(value, cursorPos, availableSlashCommands);
      setSlashCommands(matches);
      setActiveSlashIndex(0);
      setShowSlashPopup(matches.length > 0);
    }, [availableSlashCommands]);

    const syncPopups = useCallback((value: string, cursorPos: number) => {
      const atOpen = shouldOpenAtPopup(value, cursorPos);
      setShowAtPopup(atOpen);
      setAtQuery(atOpen ? atMentionQuery(value, cursorPos) : "");
      updateSlashPopup(value, cursorPos);
    }, [updateSlashPopup]);

    const focusActiveEditor = useCallback(() => {
      runAfterComposition(() => {
        const api = activeEditorApi();
        if (api) {
          api.focus();
          return;
        }
        // The draft lives in a Compose tab that is not on screen (closed, or
        // another tab is focused); bring that tab back first.
        if (composeOpenRef.current) onOpenComposeTab?.();
        textareaRef.current?.focus();
      });
    }, [activeEditorApi, onOpenComposeTab, runAfterComposition, textareaRef]);
    const autoFocusRef = useRef(autoFocus);
    useEffect(() => {
      autoFocusRef.current = autoFocus;
    }, [autoFocus]);
    useEffect(() => {
      if (!autoFocus) return;
      const frame = requestAnimationFrame(focusActiveEditor);
      return () => cancelAnimationFrame(frame);
    }, [autoFocus, focusActiveEditor]);

    const replaceDocument = useCallback(
      (value: string, nextSelection?: EditorSelection) => {
        runAfterComposition(() => {
          const text = value ?? "";
          const next = clampEditorSelection(
            nextSelection ?? selectionAtEnd(text),
            text.length,
          );
          setArmed(false);
          setInputBoth(text);
          onInputChange(text);
          selectionRef.current = next;
          setSelection(next);
          composerApiRef.current?.setValue(text, next);
          panelApiRef.current?.setValue(text, next);
          closeAllPopups();
        });
      },
      [closeAllPopups, onInputChange, runAfterComposition, setInputBoth],
    );

    const handleRestoreDraft = useCallback(
      (draft: { text: string; selection: EditorSelection | null } | null) => {
        const text = draft?.text ?? "";
        if (!draft) {
          // A conversation change with no stored draft starts empty. On the
          // first mount there is nothing to clear, and calling onInputChange
          // with "" would look like user interaction to the workspace draft.
          if (!inputRef.current) return;
          replaceDocument("");
          return;
        }
        const next = clampEditorSelection(
          draft.selection ?? selectionAtEnd(text),
          text.length,
        );
        replaceDocument(text, next);
      },
      [replaceDocument],
    );

    const { clearDraft } = useComposerDraft({
      sessionId: draftSessionId ?? null,
      conversation: draftConversation,
      enabled: draftSessionId !== undefined && draftSessionId !== null,
      value: input,
      selection,
      onRestore: handleRestoreDraft,
    });

    useImperativeHandle(
      ref,
      () => ({
        clear: () => {
          replaceDocument("");
        },
        getValue: () => inputRef.current,
        setValue: (value: string) => {
          const text = value ?? "";
          const next = selectionAtEnd(text);
          replaceDocument(text, next);
          // Focus + move caret to the end so the user can immediately
          // edit or press Enter to send.
          requestAnimationFrame(() => {
            runAfterComposition(() => {
              const api = activeEditorApi();
              if (api) {
                api.focus();
                api.setSelection(next);
              } else {
                const el = fallbackRef.current;
                if (el) {
                  el.focus();
                  el.setSelectionRange(text.length, text.length);
                }
              }
            });
          });
        },
        focus: focusActiveEditor,
        runAfterComposition,
        isFocused: () => {
          const api = activeEditorApi();
          const element = api?.getFocusElement() ?? textareaRef.current;
          return Boolean(element && document.activeElement === element);
        },
      }),
      [
        activeEditorApi,
        focusActiveEditor,
        replaceDocument,
        runAfterComposition,
        textareaRef,
      ],
    );

    const handleDocChange = useCallback(
      (value: string, nextSelection: EditorSelection) => {
        selectionRef.current = nextSelection;
        setSelection(nextSelection);
        setArmed(false);
        setInputBoth(value);
        onInputChange(value);
        if (composeOpenRef.current) {
          closeAllPopups();
          return;
        }
        syncPopups(value, nextSelection.head);
      },
      [closeAllPopups, onInputChange, setInputBoth, syncPopups],
    );

    useEffect(() => {
      commitFallbackRef.current = () => {
        const node = fallbackRef.current;
        if (!node) return;
        handleDocChange(node.value, {
          anchor: node.selectionStart,
          head: node.selectionEnd,
        });
      };
    }, [handleDocChange]);

    const handleSelectionChange = useCallback(
      (nextSelection: EditorSelection) => {
        if (isComposingRef.current) return;
        selectionRef.current = nextSelection;
        setSelection(nextSelection);
        if (composeOpenRef.current) return;
        if (nextSelection.anchor !== nextSelection.head) {
          closeAllPopups();
          setAtQuery("");
          return;
        }
        syncPopups(inputRef.current, nextSelection.head);
      },
      [closeAllPopups, isComposingRef, syncPopups],
    );

    const handleFallbackChange = useCallback(
      (e: React.ChangeEvent<HTMLTextAreaElement>) => {
        if (isComposingRef.current) return;
        const value = e.target.value;
        const cursorPos = e.target.selectionStart ?? value.length;
        selectionRef.current = { anchor: cursorPos, head: cursorPos };
        setSelection(selectionRef.current);
        setArmed(false);
        setInputBoth(value);
        onInputChange(value);
        syncPopups(value, cursorPos);
      },
      [isComposingRef, onInputChange, setInputBoth, syncPopups],
    );
    const handleFallbackCompositionStart = useCallback(() => {
      fallbackWasFocusedRef.current =
        document.activeElement === fallbackRef.current;
      setFallbackComposing(true);
      onCompositionStart();
    }, [onCompositionStart]);
    const handleFallbackCompositionEvidence = useCallback(
      (event: React.SyntheticEvent<HTMLTextAreaElement>) => {
        const nativeEvent = event.nativeEvent as KeyboardEvent | InputEvent;
        if (
          nativeEvent.isComposing === false &&
          !("key" in nativeEvent && isImeComposing(nativeEvent))
        ) {
          onCompositionEvidence();
        }
      },
      [onCompositionEvidence],
    );

    const handleFallbackClick = useCallback(
      (e: React.MouseEvent<HTMLTextAreaElement>) => {
        if (isComposingRef.current) return;
        const target = e.currentTarget;
        const cursorPos = target.selectionStart ?? target.value.length;
        const next = { anchor: cursorPos, head: cursorPos };
        selectionRef.current = next;
        setSelection(next);
        syncPopups(target.value, cursorPos);
      },
      [isComposingRef, syncPopups],
    );

    const handleSelectSlashCommand = useCallback(() => {
      // Command text is never part of the message sent to the model.
      replaceDocument("");
      setShowSlashPopup(false);
      setSlashCommands([]);
      onOpenPersonaSelector?.();
    }, [replaceDocument, onOpenPersonaSelector]);

    const doSend = useCallback((): boolean => {
      let sent = false;
      runAfterComposition(() => {
        const content = inputRef.current.trim();
        // Allow sending when text is empty but the parent has attachments or
        // references queued (canSendEmpty). This matches the send-button's
        // own enablement logic in ChatComposer (`canSend`).
        if (!content && !canSendEmpty) return;
        if (onSend(content) === false) return;
        replaceDocument("");
        clearDraft();
        sent = true;
      });
      return sent;
    }, [canSendEmpty, clearDraft, onSend, replaceDocument, runAfterComposition]);
    const latestDoSendRef = useRef(doSend);
    const isStreamingRef = useRef(isStreaming);
    useLayoutEffect(() => {
      latestDoSendRef.current = doSend;
      isStreamingRef.current = isStreaming;
    }, [doSend, isStreaming]);

    const clearTrailingMention = useCallback(() => {
      const next = stripTrailingAtMention(inputRef.current);
      replaceDocument(next, selectionAtEnd(next));
    }, [replaceDocument]);

    const handleSelectAgentMention = useCallback(
      (name: string) => {
        clearTrailingMention();
        setShowAtPopup(false);
        setAtQuery("");
        onSelectAgent?.(name);
      },
      [clearTrailingMention, onSelectAgent],
    );

    const openPanel = useCallback(() => {
      runAfterComposition(() => {
        if (!onOpenComposeTab) return;
        if (composeOpenRef.current) {
          // Already here: make sure the sidebar is showing it again (it may
          // have been closed while the tab stayed in this conversation).
          onOpenComposeTab();
          return;
        }
        const current =
          composerApiRef.current?.getSelection() ?? selectionRef.current;
        setPanelInitialSelection(current);
        selectionRef.current = current;
        setSelection(current);
        // Optimistic for the handlers that run before the sidebar reports the
        // new tab back; the prop remains the source of truth.
        composeOpenRef.current = true;
        closeAllPopups();
        setAtQuery("");
        onOpenComposeTab();
      });
    }, [closeAllPopups, onOpenComposeTab, runAfterComposition]);

    const closePanel = useCallback(() => {
      runAfterComposition(() => {
        if (!composeOpenRef.current) return;
        const current =
          panelApiRef.current?.getSelection() ?? selectionRef.current;
        selectionRef.current = current;
        setSelection(current);
        composeOpenRef.current = false;
        pendingComposerFocusRef.current = true;
        if (isMobile && onCloseComposePanel) onCloseComposePanel();
        else onCloseComposeTab?.();
      });
    }, [
      isMobile,
      onCloseComposePanel,
      onCloseComposeTab,
      runAfterComposition,
    ]);

    const focusPanel = useCallback(() => {
      // The sidebar may be closed, or another tab may have the focus; asking
      // for Compose again reopens/refocuses it, then the editor takes focus.
      onOpenComposeTab?.();
      requestAnimationFrame(() => panelApiRef.current?.focus());
    }, [onOpenComposeTab]);

    const handleComposerKey = useCallback(
      (
        event: ComposerKeyEvent,
        value: string,
        currentSelection: EditorSelection,
        composing: boolean,
      ): boolean => {
        // While an IME owns the keyboard, every key belongs to the candidate
        // window: Enter confirms, arrows move the list, Backspace edits the
        // composition. Touch nothing.
        if (isImeComposing(event, composing)) return false;

        if (isExpandEditorShortcut(event)) {
          if (composeOpenRef.current) closePanel();
          else openPanel();
          return true;
        }

        // Backspace before the first character reaches back into the lead:
        // once to mark the last token, again to remove it, so holding the
        // key down to clear a draft never takes the skills with it.
        if (lead.length) {
          const collapsedAtStart =
            currentSelection.anchor === 0 && currentSelection.head === 0;
          if (event.key === "Backspace" && collapsedAtStart) {
            if (!event.repeat && armed) {
              lead[lead.length - 1].onRemove();
              setArmed(false);
            } else if (!event.repeat) setArmed(true);
            return true;
          }
          if (armed && event.key !== "Shift") setArmed(false);
        }
        if (showSlashPopup) {
          if (event.key === "ArrowDown" || event.key === "ArrowUp") {
            setActiveSlashIndex((index) =>
              (index + (event.key === "ArrowDown" ? 1 : -1) + slashCommands.length) % slashCommands.length,
            );
            return true;
          }
          if (event.key === "Enter" || event.key === "Tab") {
            const command = slashCommands[activeSlashIndex];
            if (command) handleSelectSlashCommand();
            return true;
          }
          if (event.key === "Escape") {
            setShowSlashPopup(false);
            return true;
          }
        }
        // With the agent-mention popup open, Enter/Tab confirm the first match.
        if (
          showAtPopup &&
          agentMentionMode &&
          filteredAgents.length > 0 &&
          (event.key === "Enter" || event.key === "Tab")
        ) {
          handleSelectAgentMention(filteredAgents[0].name);
          return true;
        }
        if (shouldSubmitOnEnter(event, composing)) {
          if (!isStreaming) doSend();
          return true;
        }
        if (event.key === "Escape") {
          if (showAtPopup || showSlashPopup) {
            closeAllPopups();
            setAtQuery("");
            return true;
          }
        }
        return false;
      },
      [
        armed,
        agentMentionMode,
        activeSlashIndex,
        closeAllPopups,
        doSend,
        filteredAgents,
        handleSelectAgentMention,
        handleSelectSlashCommand,
        isStreaming,
        lead,
        closePanel,
        openPanel,
        showAtPopup,
        showSlashPopup,
        slashCommands,
      ],
    );

    const handleFallbackKeyDown = useCallback(
      (event: React.KeyboardEvent<HTMLTextAreaElement>) => {
        handleFallbackCompositionEvidence(event);
        const start = event.currentTarget.selectionStart ?? 0;
        const end = event.currentTarget.selectionEnd ?? start;
        const consumed = handleComposerKey(
          event.nativeEvent,
          inputRef.current,
          { anchor: start, head: end },
          isComposingRef.current,
        );
        if (consumed) event.preventDefault();
      },
      [handleComposerKey, handleFallbackCompositionEvidence, isComposingRef],
    );

    const handleEditorKeyDown = useCallback(
      (event: KeyboardEvent, view: EditorView) => {
        const main = view.state.selection.main;
        return handleComposerKey(
          event,
          view.state.doc.toString(),
          { anchor: main.anchor, head: main.head },
          view.composing ||
            isComposingRef.current ||
            Boolean(view.state.field(imeCompositionField, false)),
        );
      },
      [handleComposerKey, isComposingRef],
    );

    const handleEditorPaste = useCallback(
      (event: ClipboardEvent) => {
        onPaste(event as unknown as React.ClipboardEvent);
      },
      [onPaste],
    );

    const handleComposerEditorReady = useCallback(
      (api: MarkdownEditorApi | null) => {
        composerApiRef.current = api;
        if (api) {
          const restoreFallbackFocus = fallbackWasFocusedRef.current;
          fallbackWasFocusedRef.current = false;
          const restored = restoreComposerSelectionRef.current;
          if (restored) {
            restoreComposerSelectionRef.current = null;
            api.setSelection(restored);
          }
          if (!composeOpenRef.current) textareaRef.current = api.getFocusElement();
          // The lazy editor just replaced the fallback textarea; a new
          // conversation keeps its caret in the box across that swap. A
          // Compose tab elsewhere owns the writing surface, so mounting this
          // inline editor must not take the caret from it.
          const active = document.activeElement;
          const focusInsideComposer =
            active instanceof Node && composerRootRef.current?.contains(active);
          if (
            (autoFocusRef.current ||
              restoreFallbackFocus ||
              focusInsideComposer) &&
            !composeTab.open &&
            (!active ||
              active === document.body ||
              Boolean(focusInsideComposer))
          ) {
            api.focus();
          }
        } else if (!composeOpenRef.current && textareaRef) {
          textareaRef.current = fallbackRef.current;
        }
      },
      [composeTab.open, textareaRef],
    );

    const handlePanelEditorReady = useCallback(
      (api: MarkdownEditorApi | null) => {
        panelApiRef.current = api;
        if (api && composeOpenRef.current) {
          textareaRef.current = api.getFocusElement();
          // The new editor has taken panelInitialSelection as its
          // creation-time caret. Drop it now so a Compose tab restored after
          // a conversation switch starts from the stashed selection instead.
          setPanelInitialSelection(null);
        }
      },
      [textareaRef],
    );

    const handlePanelKeyDown = useCallback(
      (event: KeyboardEvent) => {
        if (!isExpandEditorShortcut(event)) return false;
        event.preventDefault();
        closePanel();
        return true;
      },
      [closePanel],
    );

    const latestClosePanelRef = useRef(closePanel);
    useLayoutEffect(() => {
      latestClosePanelRef.current = closePanel;
    }, [closePanel]);
    const panelSendQueuedRef = useRef(false);
    const sendFromPanel = useCallback(() => {
      if (panelSendQueuedRef.current) return;
      panelSendQueuedRef.current = true;
      runAfterComposition(() => {
        panelSendQueuedRef.current = false;
        if (isStreamingRef.current) return;
        if (latestDoSendRef.current()) latestClosePanelRef.current();
      });
    }, [runAfterComposition]);

    // The tab can also close from its own × (the sidebar closes it without
    // going through closePanel). Remember where the caret was and hand the
    // draft back in either case.
    //
    // Only an actual close hands focus back. When the tab merely changed
    // hands — the user expanded a follow-up composer while this one was
    // expanded — the draft returns to this inline editor but the caret stays
    // in the editor that is still on screen.
    const previousComposeTabRef = useRef(composeTab);
    useEffect(() => {
      const previous = previousComposeTabRef.current;
      previousComposeTabRef.current = composeTab;
      const wasMine = composeTabOwnedBy(previous, composeOwner);
      const isMine = composeTabOwnedBy(composeTab, composeOwner);
      if (!wasMine || isMine) return;
      const current = selectionRef.current;
      // The inline editor mounts in this same commit with the previous
      // creation-time caret; apply the one the user left in the tab.
      restoreComposerSelectionRef.current = current;
      if (composerApiRef.current) {
        composerApiRef.current.setSelection(current);
        restoreComposerSelectionRef.current = null;
      }
      if (!composeTab.open) pendingComposerFocusRef.current = true;
    }, [composeOwner, composeTab]);

    useEffect(() => {
      if (!pendingComposerFocusRef.current) return;
      if (composeTabOwnedBy(composeTab, composeOwner)) {
        // Reopened before the hand-back ran: the tab keeps the caret.
        pendingComposerFocusRef.current = false;
        return;
      }
      pendingComposerFocusRef.current = false;
      // Match useKeyboardViewport's 120px keyboard threshold. Focusing a new
      // caret on iOS can pan the viewport even with preventScroll.
      const viewport = window.visualViewport;
      if (
        isMobile &&
        viewport &&
        viewport.scale === 1 &&
        window.innerHeight - viewport.height > 120
      ) {
        return;
      }
      requestAnimationFrame(() => {
        runAfterComposition(() => {
          const element =
            composerApiRef.current?.getFocusElement() ?? fallbackRef.current;
          element?.focus();
        });
      });
    }, [composeOwner, composeTab, isMobile, runAfterComposition]);

    // The lead strip hides once the first line scrolls out of view. The
    // textarea reported that itself; CodeMirror's scroller owns it now.
    useEffect(() => {
      if (ownsComposeTab || editorStatus !== "ready") return;
      const scroller = composerApiRef.current
        ?.getFocusElement()
        ?.closest(".cm-scroller");
      if (!scroller) return;
      const onScroll = () => setScrolled(scroller.scrollTop > 0);
      scroller.addEventListener("scroll", onScroll);
      return () => scroller.removeEventListener("scroll", onScroll);
    }, [editorStatus, ownsComposeTab]);

    const handleSelectSpaceItem = useCallback(
      (
        key:
          | "attach"
          | "knowledge"
          | "chat_history"
          | "my_agents"
          | "question_bank"
          | "persona",
      ) => {
        clearTrailingMention();
        setShowAtPopup(false);
        if (key === "attach") onSelectAttach();
        else if (key === "knowledge") onSelectKnowledge?.();
        else if (key === "chat_history") onSelectHistoryPicker();
        else if (key === "my_agents") onSelectAgentsPicker?.();
        else if (key === "question_bank") onSelectQuestionBankPicker();
        else if (key === "persona") onSelectPersonaPicker();
      },
      [
        clearTrailingMention,
        onSelectAttach,
        onSelectKnowledge,
        onSelectHistoryPicker,
        onSelectAgentsPicker,
        onSelectQuestionBankPicker,
        onSelectPersonaPicker,
      ],
    );

    // Close the @/slash popups on outside click. Without this, clicking
    // anywhere outside the popup or editor left the menu hovering
    // indefinitely. We bind on mousedown so the close fires before a
    // synthetic click on a sibling button (e.g. the Tools menu) can
    // re-open something else.
    const popupRef = useRef<HTMLDivElement>(null);
    const slashPopupRef = useRef<HTMLDivElement>(null);
    const editorHostRef = useRef<HTMLDivElement>(null);
    useEffect(() => {
      if (!showAtPopup && !showSlashPopup) return;
      const handler = (e: MouseEvent) => {
        const target = e.target as Node | null;
        if (!target) return;
        if (popupRef.current?.contains(target)) return;
        if (slashPopupRef.current?.contains(target)) return;
        if (editorHostRef.current?.contains(target)) return;
        setShowAtPopup(false);
        setShowSlashPopup(false);
      };
      document.addEventListener("mousedown", handler);
      return () => document.removeEventListener("mousedown", handler);
    }, [showAtPopup, showSlashPopup]);

    const basePlaceholder =
      placeholder ?? t("How can I help you today?");
    const summaryLine = input.split("\n")[0] ?? "";

    /**
     * The draft while it lives in the sidebar. The composer owns the state and
     * the editor instance is mounted here, so the raw Markdown and the caret
     * move between the surfaces without any conversion.
     *
     * On a phone the sidebar (`SessionViewerPanel`) is a full-screen sheet
     * inside `AppShell` whose height tracks `--app-vvh`. Filling `composeTabHost`
     * keeps the header and action bar locked to the visible area without
     * animating `top` (`useKeyboardViewport`).
     */
    const composeTabBody =
      ownsComposeTab && composeTabHost
        ? createPortal(
            <div
              data-compose-tab
              className="flex h-full min-h-0 flex-col bg-[var(--card)]"
            >
              <div className="min-h-0 flex-1 px-3 py-3">
                <MarkdownEditor
                  variant="panel"
                  value={input}
                  onChange={handleDocChange}
                  onSelectionChange={handleSelectionChange}
                  onKeyDown={handlePanelKeyDown}
                  onPaste={handleEditorPaste}
                  onReady={handlePanelEditorReady}
                  onCompositionStart={onCompositionStart}
                  onCompositionEnd={onCompositionEnd}
                  onCompositionBlur={onCompositionBlur}
                  onCompositionEvidence={onCompositionEvidence}
                  // `openPanel` seeds the caret for a tab it opens; a tab
                  // restored after a conversation switch has no seed and
                  // takes the composer's stashed selection.
                  initialSelection={panelInitialSelection ?? selection}
                  autoFocus
                  placeholder={basePlaceholder}
                  ariaLabel={t("Compose")}
                  maxLength={COMPOSER_MAX_LENGTH}
                />
              </div>
              <footer
                data-compose-action-bar
                className="flex shrink-0 items-center justify-end gap-2 border-t border-[var(--border)] bg-[var(--card)] px-3 py-2"
                style={
                  isMobile
                    ? {
                        paddingBottom:
                          "var(--app-safe-bottom, max(0.5rem, env(safe-area-inset-bottom)))",
                      }
                    : undefined
                }
              >
                {isMobile ? (
                  <button
                    type="button"
                    onClick={closePanel}
                    className="h-10 flex-1 rounded-xl border border-[var(--border)] text-[13px] font-medium text-[var(--foreground)] transition-colors hover:bg-[var(--muted)]"
                  >
                    {t("Collapse")}
                  </button>
                ) : null}
                <button
                  type="button"
                  onClick={sendFromPanel}
                  disabled={isStreaming || (!input.trim() && !canSendEmpty)}
                  className={`btn-primary inline-flex h-10 items-center justify-center gap-1.5 rounded-xl bg-[var(--primary)] px-4 text-[13px] font-medium text-[var(--primary-foreground)] transition-colors hover:bg-[var(--primary-hover)] disabled:cursor-not-allowed disabled:opacity-40 ${
                    isMobile ? "flex-1" : "shrink-0"
                  }`}
                >
                  {t("Send")}
                </button>
              </footer>
            </div>,
            composeTabHost,
          )
        : null;

    const editor =
      editorStatus === "ready" && LazyEditor && !fallbackComposing ? (
        <LazyEditor
          value={input}
          onChange={handleDocChange}
          onSelectionChange={handleSelectionChange}
          variant="composer"
          placeholder={basePlaceholder}
          onSubmit={() => {
            if (!isStreaming) doSend();
          }}
          onKeyDown={handleEditorKeyDown}
          onPaste={handleEditorPaste}
          onReady={handleComposerEditorReady}
          onCompositionStart={onCompositionStart}
          onCompositionEnd={onCompositionEnd}
          onCompositionBlur={onCompositionBlur}
          onCompositionEvidence={onCompositionEvidence}
          initialSelection={selection}
          minHeight={minHeight}
          maxHeight={COMPOSER_MAX_HEIGHT}
          maxLength={COMPOSER_MAX_LENGTH}
          indent={indent || undefined}
          ariaLabel={basePlaceholder}
          className="w-full"
        />
      ) : (
        <textarea
          ref={setFallbackRef}
          // Each message takes the direction of what is typed, so Arabic and
          // Hebrew lines start on the right without a setting.
          dir="auto"
          defaultValue=""
          onChange={handleFallbackChange}
          onKeyDown={handleFallbackKeyDown}
          onBeforeInput={handleFallbackCompositionEvidence}
          onCompositionStart={handleFallbackCompositionStart}
          onCompositionUpdate={onCompositionUpdate}
          onInput={(event) => {
            if ((event.nativeEvent as InputEvent).isComposing) {
              onCompositionUpdate();
            } else {
              handleFallbackCompositionEvidence(event);
            }
          }}
          onCompositionEnd={onCompositionEnd}
          onClick={handleFallbackClick}
          onBlur={() => {
            setArmed(false);
            fallbackWasFocusedRef.current = false;
            onCompositionBlur();
          }}
          onPaste={onPaste}
          rows={1}
          // Cap input at 32k chars. A bigger paste (e.g. an entire textbook
          // dumped via Cmd+V) would force a layout reflow on every keystroke
          // and lock the page; the cap is a defensive guard, not a real
          // product limit. Users hit by this cap should be using the
          // attachment path, not the composer body.
          maxLength={COMPOSER_MAX_LENGTH}
          suppressHydrationWarning
          placeholder={basePlaceholder}
          aria-label={basePlaceholder}
          className="w-full resize-none overflow-hidden bg-transparent text-[16px] leading-relaxed text-[var(--foreground)] outline-hidden placeholder:text-[var(--muted-foreground)]"
          style={{
            textIndent: indent || undefined,
            transition: "height 0.15s ease-out, text-indent 0.18s cubic-bezier(0.16, 1, 0.3, 1)",
          }}
        />
      );

    return (
      <div ref={composerRootRef} data-tap-focus className="px-4 pt-3.5 pb-2">
        {showAtPopup && agentMentionMode && (
          <div
            ref={popupRef}
            className="absolute bottom-full left-0 z-[70] mb-2"
          >
            <div
              role="listbox"
              aria-label={t("Talk to an agent")}
              className="w-[300px] overflow-hidden rounded-xl border border-[var(--border)] bg-[var(--popover)] py-1 shadow-lg backdrop-blur-md"
            >
              <div className="px-3 pb-1 pt-1.5 text-[11px] font-medium uppercase tracking-[0.05em] text-[var(--muted-foreground)]">
                {t("Talk to an agent")}
              </div>
              {filteredAgents.length === 0 ? (
                <div className="px-3 py-2 text-[12px] text-[var(--muted-foreground)]">
                  {connectedAgents.length === 0
                    ? t("No connected agents — connect one in My Agents.")
                    : t("No matching agent")}
                </div>
              ) : (
                <div className="max-h-[260px] overflow-y-auto">
                  {filteredAgents.map((agent) => {
                    const Glyph = agentGlyph(agent.kind) ?? Bot;
                    const active = selectedAgent === agent.name;
                    return (
                      <button
                        key={agent.name}
                        type="button"
                        role="option"
                        aria-selected={active}
                        onClick={() => handleSelectAgentMention(agent.name)}
                        className={`flex w-full items-center gap-2.5 px-3 py-1.5 text-left transition-colors active:bg-[var(--muted)]/70 ${
                          active
                            ? "bg-[var(--primary)]/[0.06]"
                            : "hover:bg-[var(--muted)]/45"
                        }`}
                      >
                        <Glyph size={15} className="shrink-0" />
                        <span className="min-w-0 flex-1 truncate text-[12.5px] font-medium text-[var(--foreground)]">
                          {agent.name}
                        </span>
                        {active && (
                          <Check
                            size={14}
                            strokeWidth={2}
                            className="shrink-0 text-[var(--primary)]"
                          />
                        )}
                      </button>
                    );
                  })}
                </div>
              )}
            </div>
          </div>
        )}
        {showAtPopup && !agentMentionMode && (
          <div
            ref={popupRef}
            className="absolute bottom-full left-0 z-[70] mb-2"
          >
            <ChatSpaceMenu
              variant="mention"
              selectedCounts={selectedCounts}
              knowledgeAvailable={knowledgeAvailable}
              personaAvailable={personaAvailable}
              agentsAvailable={agentsAvailable}
              onSelectItem={handleSelectSpaceItem}
            />
          </div>
        )}
        {showSlashPopup && (
          <div
            ref={slashPopupRef}
            className="absolute bottom-full left-0 z-[70] mb-2"
          >
            <div
              id={slashListId}
              role="listbox"
              aria-label={t("Commands")}
              className="w-[300px] rounded-xl border border-[var(--border)] bg-[var(--popover)] py-1.5 shadow-lg backdrop-blur-md"
            >
              {slashCommands.map((command, index) => {
                return (
                  <button
                    key={command}
                    id={`${slashListId}-option-${index}`}
                    type="button"
                    role="option"
                    aria-selected={index === activeSlashIndex}
                    onMouseEnter={() => setActiveSlashIndex(index)}
                    onClick={handleSelectSlashCommand}
                    className={`flex w-full items-center gap-2.5 px-3 py-2 text-left text-[12.5px] transition-colors ${
                      index === activeSlashIndex
                        ? "bg-[var(--muted)]/60"
                        : "hover:bg-[var(--muted)]/45"
                    }`}
                  >
                    <UserRound
                      size={14}
                      strokeWidth={1.7}
                      className="shrink-0 text-[var(--muted-foreground)]"
                    />
                    {/* Command syntax tokens must not be localized. */}
                    <span className="font-medium text-[var(--foreground)]">
                      {`/${command}`}
                    </span>
                    <span className="min-w-0 truncate text-[var(--muted-foreground)]">
                      {t("Switch the persona for this chat session")}
                    </span>
                  </button>
                );
              })}
            </div>
          </div>
        )}
        <div className="relative" ref={editorHostRef}>
          <div className="flex items-start gap-2">
            <div className="relative min-w-0 flex-1">
              {ownsComposeTab ? (
                <button
                  type="button"
                  onClick={focusPanel}
                  className="block w-full rounded-lg text-left outline-hidden transition-colors hover:bg-[var(--muted)]/30 focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
                  style={{ minHeight: `${minHeight}px` }}
                >
                  <span className="block truncate text-[16px] leading-relaxed text-[var(--foreground)]">
                    {summaryLine || t("Empty draft")}
                  </span>
                  <span className="mt-0.5 block text-[12px] text-[var(--muted-foreground)]">
                    {t("Editing in the side panel")}
                  </span>
                </button>
              ) : (
                editor
              )}
              {!ownsComposeTab && lead.length > 0 && (
                <ComposerLead tokens={lead} armed={armed} hidden={scrolled} onWidth={setLeadWidth} />
              )}
            </div>
            {ownsComposeTab || !onOpenComposeTab ? null : (
              <IconButton
                size="sm"
                label={t("Expand editor")}
                shortcut={SHORTCUTS.expandEditor}
                icon={<PanelRightOpen size={15} strokeWidth={1.8} />}
                onClick={openPanel}
                className="mt-0.5"
              />
            )}
          </div>
        </div>

        {composeTabBody}
      </div>
    );
  }),
);
