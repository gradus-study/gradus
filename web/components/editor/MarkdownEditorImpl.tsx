"use client";
// MIT-licensed project file (not derived from DeepTutor sources).

import "katex/dist/katex.min.css";

import { useCallback, useEffect, useLayoutEffect, useRef } from "react";
import { EditorState, type Extension } from "@codemirror/state";
import { EditorView } from "@codemirror/view";
import { setMouseSelecting } from "codemirror-live-markdown";
import {
  imeCompositionField,
  setImeComposition,
} from "@/lib/editor/imeComposition";
import { useImeComposing } from "@/lib/use-ime-composing";
import { TAP_FOCUS_EVENT, type TapFocusDetail } from "@/hooks/useTapToFocus";

import { clampEditorSelection, type EditorSelection } from "@/lib/editor/editorSelection";
import {
  markdownEditorExtensions,
  type MarkdownEditorVariant,
} from "@/lib/editor/markdownEditorExtensions";

export type { EditorSelection };

/** The parts of the editor a React parent may drive. */
export interface MarkdownEditorApi {
  focus: () => void;
  getValue: () => string;
  setValue: (value: string, selection?: EditorSelection) => void;
  getSelection: () => EditorSelection;
  setSelection: (selection: EditorSelection) => void;
  /** The element that receives focus (CodeMirror's content DOM). */
  getFocusElement: () => HTMLElement | null;
  isFocused: () => boolean;
}

export interface MarkdownEditorProps {
  /** Plain Markdown — what the editor reads and `onChange` writes back verbatim. */
  value: string;
  onChange: (value: string, selection: EditorSelection) => void;
  variant?: MarkdownEditorVariant;
  placeholder?: string;
  /** Composer only: called on Enter (never on Shift+Enter). */
  onSubmit?: () => void;
  /** Runs before CodeMirror's keymap; true means the key was used. */
  onKeyDown?: (event: KeyboardEvent, view: EditorView) => boolean;
  onSelectionChange?: (selection: EditorSelection) => void;
  /** Forwarded native paste; call `preventDefault()` to keep it out of the doc. */
  onPaste?: (event: ClipboardEvent) => void;
  /** Called with the API after mount and with null before teardown. */
  onReady?: (api: MarkdownEditorApi | null) => void;
  onCompositionStart?: () => void;
  onCompositionEnd?: () => void;
  onCompositionBlur?: () => void;
  onCompositionEvidence?: () => void;
  /** Caret (or range) for a freshly mounted editor. */
  initialSelection?: EditorSelection | null;
  /** Focus the editor after mount (the panel and post-collapse focus). */
  autoFocus?: boolean;
  /** Composer only: single-line floor, in pixels. */
  minHeight?: number;
  /** Composer only: grow up to this height, then scroll, in pixels. */
  maxHeight?: number;
  /** Defensive cap on document length (the old textarea's maxLength). */
  maxLength?: number;
  /** Left inset for the lead tokens drawn over the first line. */
  indent?: number;
  className?: string;
  ariaLabel?: string;
}

/** How long an onChange report can still come back from the parent as an echo. */
const ECHO_WINDOW_MS = 1000;

const VARIANT_CLASS: Record<MarkdownEditorVariant, string> = {
  composer: "min-h-0",
  panel: "h-full min-h-[240px]",
};

const FRAME_CLASS: Record<MarkdownEditorVariant, string> = {
  // The chat surface already draws the frame around the composer.
  composer: "bg-transparent",
  panel: "overflow-hidden rounded-xl border border-[var(--border)] bg-[var(--card)]",
};

/**
 * The CodeMirror instance. Importing this module is server-safe; CodeMirror
 * only touches the DOM when the layout effect creates its view.
 */
export default function MarkdownEditorImpl({
  value,
  onChange,
  variant = "panel",
  placeholder,
  onSubmit,
  onKeyDown,
  onSelectionChange,
  onPaste,
  onReady,
  onCompositionStart,
  onCompositionEnd,
  onCompositionBlur,
  onCompositionEvidence,
  initialSelection = null,
  autoFocus = false,
  minHeight,
  maxHeight,
  maxLength,
  indent = 0,
  className,
  ariaLabel,
}: MarkdownEditorProps) {
  const hostRef = useRef<HTMLDivElement | null>(null);
  const viewRef = useRef<EditorView | null>(null);
  const nativeCompositionRecoveredRef = useRef(false);
  const compositionCallbacksRef = useRef({
    onCompositionStart,
    onCompositionEnd,
    onCompositionBlur,
    onCompositionEvidence,
  });
  useLayoutEffect(() => {
    compositionCallbacksRef.current = {
      onCompositionStart,
      onCompositionEnd,
      onCompositionBlur,
      onCompositionEvidence,
    };
  }, [
    onCompositionBlur,
    onCompositionEnd,
    onCompositionEvidence,
    onCompositionStart,
  ]);
  const {
    isComposingRef,
    onCompositionStart: startComposition,
    onCompositionUpdate: updateComposition,
    onCompositionEnd: endComposition,
    onCompositionBlur: blurComposition,
    onCompositionEvidence: evidenceComposition,
    runAfterComposition,
  } = useImeComposing(
    () => {
      const view = viewRef.current;
      if (!view) return;
      const main = view.state.selection.main;
      report(view.state.doc.toString(), {
        anchor: main.anchor,
        head: main.head,
      });
      resizeRef.current?.();
    },
    () => Boolean(viewRef.current?.composing),
    {
      deferCompositionEnd: true,
      onRecovery: () => {
        nativeCompositionRecoveredRef.current = true;
        const view = viewRef.current;
        if (view?.state.field(imeCompositionField, false)) {
          view.dispatch({ effects: setImeComposition.of(false) });
        }
      },
    },
  );
  const runEditorAfterComposition = useCallback(
    (action: () => void) => {
      const view = viewRef.current;
      if (
        view?.composing &&
        !nativeCompositionRecoveredRef.current &&
        !isComposingRef.current
      ) {
        startComposition();
      }
      runAfterComposition(action);
    },
    [isComposingRef, runAfterComposition, startComposition],
  );

  // Callbacks and creation-time props are read through refs so the editor is
  // built once per mount: rebuilding it on every render would drop undo
  // history and the selection.
  const onChangeRef = useRef(onChange);
  const onSubmitRef = useRef(onSubmit);
  const onKeyDownRef = useRef(onKeyDown);
  const onSelectionChangeRef = useRef(onSelectionChange);
  const onPasteRef = useRef(onPaste);
  const valueRef = useRef(value);
  // Documents the editor reported through onChange that the parent has not
  // yet passed back as `value`, oldest first. A parent renders a report within
  // a frame or two; an entry older than ECHO_WINDOW_MS was folded into a later
  // report (React batched them) and must not mask a value the parent sets now.
  const reportedRef = useRef<{ doc: string; at: number }[]>([]);
  const report = useCallback((doc: string, selection: EditorSelection) => {
    const reported = reportedRef.current;
    reported.push({ doc, at: performance.now() });
    if (reported.length > 32) reported.shift();
    onChangeRef.current(doc, selection);
  }, []);
  const minHeightRef = useRef(minHeight);
  const maxHeightRef = useRef(maxHeight);
  const resizeRef = useRef<(() => void) | null>(null);
  // Intentionally initial only: `variant` decides the editor's size and the
  // Enter behaviour at construction time. Changing it needs a remount, so
  // there is nothing to sync.
  const creationRef = useRef({
    variant,
    placeholder,
    ariaLabel,
    initialSelection,
    autoFocus,
    maxLength,
  });

  useEffect(() => {
    onChangeRef.current = onChange;
    onSubmitRef.current = onSubmit;
    onKeyDownRef.current = onKeyDown;
    onSelectionChangeRef.current = onSelectionChange;
    onPasteRef.current = onPaste;
    valueRef.current = value;
  }, [onChange, onKeyDown, onPaste, onSelectionChange, onSubmit, value]);

  useEffect(() => {
    minHeightRef.current = minHeight;
    maxHeightRef.current = maxHeight;
    resizeRef.current?.();
  }, [minHeight, maxHeight]);

  useLayoutEffect(() => {
    const host = hostRef.current;
    if (!host) return;

    const {
      variant: initialVariant,
      placeholder: initialPlaceholder,
      ariaLabel: initialAriaLabel,
      initialSelection: initialCaret,
      autoFocus: shouldFocus,
      maxLength: initialMaxLength,
    } = creationRef.current;

    const doc = valueRef.current;
    const caret = clampEditorSelection(initialCaret, doc.length);
    let scheduleResize = () => {};

    const hostExtensions: Extension[] = [
      EditorState.transactionFilter.of((transaction) => {
        if (
          !initialMaxLength ||
          !transaction.docChanged ||
          transaction.newDoc.length <= initialMaxLength
        ) {
          return transaction;
        }
        return [];
      }),
      EditorView.contentAttributes.of({
        "aria-label": initialAriaLabel ?? "",
        dir: "auto",
        spellcheck: "true",
      }),
      /**
       * The live-preview plugin rebuilds while a drag selection is in
       * progress unless it knows one is happening; this flag is how the
       * library's own README wires it up.
       */
      EditorView.domEventHandlers({
        mousedown: (_event, currentView) => {
          if (
            (currentView.composing &&
              !nativeCompositionRecoveredRef.current) ||
            isComposingRef.current
          )
            return false;
          currentView.dispatch({ effects: setMouseSelecting.of(true) });
          return false;
        },
        paste(event) {
          if (!onPasteRef.current) return false;
          onPasteRef.current(event);
          // The chat composer prevents the default when a pasted file was
          // accepted; hand that decision back to CodeMirror.
          return event.defaultPrevented;
        },
      }),
      EditorView.updateListener.of((update) => {
        // CodeMirror knows the actual native composition state. The shared
        // ref covers the WebKit event-order window and lost DOM events.
        if (
          (update.view.composing && !nativeCompositionRecoveredRef.current) ||
          isComposingRef.current
        )
          return;
        if (update.docChanged) {
          const selection = update.state.selection.main;
          report(update.state.doc.toString(), {
            anchor: selection.anchor,
            head: selection.head,
          });
        } else if (update.selectionSet) {
          const selection = update.state.selection.main;
          onSelectionChangeRef.current?.({
            anchor: selection.anchor,
            head: selection.head,
          });
        }
        if (update.docChanged || update.geometryChanged) scheduleResize();
      }),
    ];

    const view = new EditorView({
      state: EditorState.create({
        doc,
        selection: { anchor: caret.anchor, head: caret.head },
        extensions: [
          ...markdownEditorExtensions({
            variant: initialVariant,
            placeholder: initialPlaceholder,
            onSubmit: () => onSubmitRef.current?.(),
            onKeyDown: (event, currentView) =>
              onKeyDownRef.current?.(event, currentView) ?? false,
          }),
          ...hostExtensions,
        ],
      }),
      parent: host,
    });

    viewRef.current = view;
    host.removeAttribute("aria-busy");
    // useTapToFocus focused us from a tap; put the caret where the finger was.
    const tapFocus = (event: Event) => {
      const { x, y, onText } = (event as CustomEvent<TapFocusDetail>).detail;
      if (!onText) return;
      const pos = view.posAtCoords({ x, y }, false);
      view.dispatch({ selection: { anchor: pos } });
    };
    view.contentDOM.addEventListener(TAP_FOCUS_EVENT, tapFocus);
    // Capture before CodeMirror's composition observer can flush a DOM
    // mutation and notify React. Marked text must not round-trip via props.
    const compositionStart = () => {
      nativeCompositionRecoveredRef.current = false;
      startComposition();
      compositionCallbacksRef.current.onCompositionStart?.();
    };
    const compositionEnd = () => {
      endComposition();
      compositionCallbacksRef.current.onCompositionEnd?.();
    };
    const compositionBlur = () => {
      blurComposition();
      compositionCallbacksRef.current.onCompositionBlur?.();
    };
    const compositionEvidence = (event: Event) => {
      if (
        (event as KeyboardEvent | InputEvent).isComposing !== false ||
        view.composing
      )
        return;
      evidenceComposition();
      compositionCallbacksRef.current.onCompositionEvidence?.();
    };
    view.contentDOM.addEventListener(
      "compositionstart",
      compositionStart,
      true,
    );
    view.contentDOM.addEventListener("compositionend", compositionEnd, true);
    view.contentDOM.addEventListener("compositionupdate", updateComposition, true);
    view.contentDOM.addEventListener("blur", compositionBlur, true);
    view.contentDOM.addEventListener("focusout", compositionBlur, true);
    view.contentDOM.addEventListener("keydown", compositionEvidence, true);
    view.contentDOM.addEventListener("beforeinput", compositionEvidence, true);
    view.contentDOM.addEventListener("input", compositionEvidence, true);

    const resize = () => {
      if (
        initialVariant !== "composer" ||
        (view.composing && !nativeCompositionRecoveredRef.current) ||
        isComposingRef.current ||
        viewRef.current !== view
      )
        return;
      const min = minHeightRef.current ?? 28;
      const max = maxHeightRef.current ?? 200;
      const natural = Math.max(view.contentHeight, min);
      host.style.height = `${Math.min(natural, max)}px`;
      host.style.maxHeight = `${max}px`;
    };
    resizeRef.current = resize;
    scheduleResize = () => {
      if (initialVariant !== "composer") return;
      requestAnimationFrame(resize);
    };
    resize();

    if (shouldFocus) {
      // Focus after the browser has painted the content, so the caret lands
      // in the same frame the panel slides in.
      runEditorAfterComposition(() => {
        if (viewRef.current === view) view.focus();
      });
    }

    const endDrag = () => {
      requestAnimationFrame(() => {
        if (
          (!view.composing || nativeCompositionRecoveredRef.current) &&
          !isComposingRef.current &&
          viewRef.current === view
        ) {
          view.dispatch({ effects: setMouseSelecting.of(false) });
        }
      });
    };
    document.addEventListener("mouseup", endDrag);

    let widthObserver: ResizeObserver | null = null;
    if (initialVariant === "composer" && typeof ResizeObserver !== "undefined") {
      let previousWidth: number | undefined;
      widthObserver = new ResizeObserver(([entry]) => {
        if (!entry) return;
        const width = entry.contentRect.width;
        if (width === previousWidth) return;
        previousWidth = width;
        scheduleResize();
      });
      widthObserver.observe(host);
    }

    return () => {
      resizeRef.current = null;
      widthObserver?.disconnect();
      document.removeEventListener("mouseup", endDrag);
      view.contentDOM.removeEventListener(
        "compositionstart",
        compositionStart,
        true,
      );
      view.contentDOM.removeEventListener(
        "compositionend",
        compositionEnd,
        true,
      );
      view.contentDOM.removeEventListener("compositionupdate", updateComposition, true);
      view.contentDOM.removeEventListener("blur", compositionBlur, true);
      view.contentDOM.removeEventListener("focusout", compositionBlur, true);
      view.contentDOM.removeEventListener("keydown", compositionEvidence, true);
      view.contentDOM.removeEventListener(
        "beforeinput",
        compositionEvidence,
        true,
      );
      view.contentDOM.removeEventListener("input", compositionEvidence, true);
      view.contentDOM.removeEventListener(TAP_FOCUS_EVENT, tapFocus);
      onReady?.(null);
      view.destroy();
      viewRef.current = null;
    };
    // Built once per mount; callbacks are read through refs.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const apiRef = useRef<MarkdownEditorApi | null>(null);
  if (!apiRef.current) {
    apiRef.current = {
      focus: () => runEditorAfterComposition(() => viewRef.current?.focus()),
      getValue: () => viewRef.current?.state.doc.toString() ?? "",
      setValue: (next, selection) => {
        runEditorAfterComposition(() => {
          const view = viewRef.current;
          if (!view) return;
          const text = typeof next === "string" ? next : "";
          const current = view.state.doc.toString();
          if (current === text) {
            if (selection) {
              const clamped = clampEditorSelection(selection, text.length);
              view.dispatch({
                selection: { anchor: clamped.anchor, head: clamped.head },
              });
            }
            return;
          }
          const clamped = clampEditorSelection(selection, text.length);
          view.dispatch({
            changes: { from: 0, to: current.length, insert: text },
            selection: { anchor: clamped.anchor, head: clamped.head },
          });
        });
      },
      getSelection: () => {
        const selection = viewRef.current?.state.selection.main;
        return selection
          ? { anchor: selection.anchor, head: selection.head }
          : { anchor: 0, head: 0 };
      },
      setSelection: (selection) => {
        runEditorAfterComposition(() => {
          const view = viewRef.current;
          if (!view) return;
          const clamped = clampEditorSelection(
            selection,
            view.state.doc.length,
          );
          view.dispatch({
            selection: { anchor: clamped.anchor, head: clamped.head },
          });
        });
      },
      getFocusElement: () => viewRef.current?.contentDOM ?? null,
      isFocused: () => Boolean(viewRef.current?.hasFocus),
    };
  }

  const handleApiRef = useCallback(
    (element: HTMLDivElement | null) => {
      hostRef.current = element;
    },
    [],
  );

  useLayoutEffect(() => {
    onReady?.(apiRef.current);
  }, [onReady]);

  // Keep the document in sync when the parent replaces `value` (a prefilled
  // draft, "clear", a restored history entry…) without echoing our own edits
  // back into the editor.
  //
  // A `value` the editor itself reported is an echo, even when it is no longer
  // the current document: the parent can render an older report after the
  // editor has moved on. On iOS the committed IME text is reported from a
  // timer just before Backspace edits the document, and the effect of that
  // render used to write the deleted character back.
  useEffect(() => {
    const now = performance.now();
    const reported = reportedRef.current.filter(
      (entry) => now - entry.at <= ECHO_WINDOW_MS,
    );
    const echo = reported.findIndex((entry) => entry.doc === value);
    reportedRef.current = echo >= 0 ? reported.slice(echo + 1) : [];
    if (echo >= 0) return;
    runEditorAfterComposition(() => {
      const view = viewRef.current;
      if (!view) return;
      const current = view.state.doc.toString();
      if (current === value) return;

      view.dispatch({
        changes: { from: 0, to: current.length, insert: value },
        selection: {
          anchor: Math.min(view.state.selection.main.anchor, value.length),
        },
      });
    });
  }, [runEditorAfterComposition, value]);

  return (
    <div
      ref={handleApiRef}
      aria-busy="true"
      className={[
        FRAME_CLASS[variant],
        VARIANT_CLASS[variant],
        className ?? "",
      ]
        .filter(Boolean)
        .join(" ")}
      style={
        variant === "composer"
          ? {
              minHeight: `${minHeight ?? 28}px`,
              ["--composer-indent" as string]: `${indent}px`,
            }
          : undefined
      }
    />
  );
}
