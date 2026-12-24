// Modified by the Gradus project, 2026.

/**
 * Shared IME composition guard for chat textareas. While the user is
 * composing (e.g. picking CJK candidates), Enter confirms a candidate
 * rather than submitting — keydown handlers read ``isComposingRef.current``
 * (typically via ``shouldSubmitOnEnter``) to tell the two apart. Sharing
 * one hook keeps the deferred reset below from being "simplified" away
 * at individual call sites, which would break CJK input.
 */

import { useCallback, useEffect, useRef } from "react";

type CompositionRecovery = "blur" | "event";

interface UseImeComposingOptions {
  onRecovery?: (reason: CompositionRecovery) => void;
  /** WebKit may send compositionend before the committed input event. */
  deferCompositionEnd?: boolean;
}

export function useImeComposing(
  onCommit?: () => void,
  isNativeComposing?: () => boolean,
  { onRecovery, deferCompositionEnd = false }: UseImeComposingOptions = {},
) {
  const isComposingRef = useRef(false);
  const releaseTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const pendingRef = useRef<(() => void)[]>([]);
  const onCommitRef = useRef(onCommit);
  const onRecoveryRef = useRef(onRecovery);
  const nativeComposingRef = useRef(isNativeComposing);
  const deferCompositionEndRef = useRef(deferCompositionEnd);

  useEffect(() => {
    onCommitRef.current = onCommit;
    onRecoveryRef.current = onRecovery;
    nativeComposingRef.current = isNativeComposing;
    deferCompositionEndRef.current = deferCompositionEnd;
  }, [deferCompositionEnd, isNativeComposing, onCommit, onRecovery]);

  const clearTimers = useCallback(() => {
    if (releaseTimerRef.current !== null) {
      clearTimeout(releaseTimerRef.current);
      releaseTimerRef.current = null;
    }
  }, []);

  const commitComposition = useCallback(
    (recovery?: CompositionRecovery): void => {
      if (!isComposingRef.current) return;
      clearTimers();
      // A compositionend event can precede WebKit's final input. The
      // non-composing event path explicitly proves that the native editor has
      // left composition; a plain compositionend must still respect the
      // editor's own composing state.
      if (!recovery && nativeComposingRef.current?.()) {
        return;
      }
      isComposingRef.current = false;
      if (recovery) onRecoveryRef.current?.(recovery);
      onCommitRef.current?.();
      const pending = pendingRef.current.splice(0);
      for (const action of pending) action();
    },
    [clearTimers],
  );
  const scheduleCompositionCommit = useCallback(
    (recovery?: CompositionRecovery) => {
      if (!isComposingRef.current) return;
      if (releaseTimerRef.current !== null) {
        clearTimeout(releaseTimerRef.current);
      }
      // WebKit ends composition before its final input (and sometimes the
      // confirming Enter). Read committed text only after that event turn.
      releaseTimerRef.current = setTimeout(() => {
        commitComposition(recovery);
      }, 0);
    },
    [commitComposition],
  );

  const onCompositionStart = useCallback(() => {
    clearTimers();
    isComposingRef.current = true;
  }, [clearTimers]);

  const onCompositionUpdate = useCallback(() => {
    if (releaseTimerRef.current !== null) {
      clearTimeout(releaseTimerRef.current);
      releaseTimerRef.current = null;
    }
    isComposingRef.current = true;
  }, []);

  const onCompositionEnd = useCallback(() => {
    // WebKit dispatches compositionend before the committed input. Keep the
    // guard until that input (or another non-composing event) is observed.
    if (releaseTimerRef.current !== null) {
      clearTimeout(releaseTimerRef.current);
      releaseTimerRef.current = null;
    }
    if (!deferCompositionEndRef.current) scheduleCompositionCommit();
  }, [scheduleCompositionCommit]);
  const onCompositionBlur = useCallback(
    () => scheduleCompositionCommit("blur"),
    [scheduleCompositionCommit],
  );
  const onCompositionEvidence = useCallback(() => {
    if (nativeComposingRef.current?.()) return;
    scheduleCompositionCommit("event");
  }, [scheduleCompositionCommit]);

  useEffect(() => {
    return () => {
      clearTimers();
      pendingRef.current = [];
    };
  }, [clearTimers]);

  const runAfterComposition = useCallback((action: () => void) => {
    if (isComposingRef.current) pendingRef.current.push(action);
    else action();
  }, []);

  return {
    isComposingRef,
    onCompositionStart,
    onCompositionUpdate,
    onCompositionEnd,
    onCompositionBlur,
    onCompositionEvidence,
    runAfterComposition,
  };
}
