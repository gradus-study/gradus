// MIT-licensed project file (not derived from DeepTutor sources).

"use client";

import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";

import { onRecoveryPrincipalChange, recoveryPrincipal } from "@/core/account/recovery-principal";
import { ComposerDraftStore, mergeDraftText, type ComposerDraft } from "./composerDraft";
import type { EditorSelection } from "./editorSelection";

export interface UseComposerDraftOptions {
  /** The conversation the draft belongs to; `null`/empty means "new chat". */
  sessionId: string | null | undefined;
  /** Stays the same when a new conversation gets its id; the text then goes along. */
  conversation?: number;
  /** False on surfaces without a conversation scope — no storage at all. */
  enabled?: boolean;
  value: string;
  selection: EditorSelection;
  /**
   * Called on every session change with the stored draft, or null when the
   * conversation has none. A switch therefore replaces the document instead
   * of carrying the previous conversation's text into the new one.
   */
  onRestore: (draft: ComposerDraft | null) => void;
}

const SAVE_DELAY_MS = 350;

/**
 * Persist and restore the composer document per conversation.
 *
 * Saving is debounced; a session switch flushes the outgoing draft first so
 * navigating between chats cannot lose the last keystrokes. `clearDraft()`
 * is called on send: it removes the entry and suppresses the empty write
 * that the clear itself would otherwise queue.
 *
 * A page learns its account a moment after it is shown. What was typed until
 * then is joined to the stored draft and saved. (For another account the
 * composer is mounted anew.)
 */
export function useComposerDraft({
  sessionId,
  conversation,
  enabled = true,
  value,
  selection,
  onRestore,
}: UseComposerDraftOptions) {
  const [store] = useState(() => new ComposerDraftStore());
  const account = useSyncExternalStore(onRecoveryPrincipalChange, recoveryPrincipal, () => null);
  useEffect(() => store.dropUnowned(), [store]);
  const latestRef = useRef<{ text: string; selection: EditorSelection }>({
    text: value,
    selection,
  });
  /** Whose draft of which conversation is in the box; no account until it is known. */
  const activeRef = useRef({ sessionId, conversation, account });
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  // The document differs from what this page stored or restored. Other tabs
  // share the draft: an idle page must not replace theirs with its own text.
  const dirtyRef = useRef(false);
  const suppressSaveRef = useRef(false);
  const onRestoreRef = useRef(onRestore);

  useEffect(() => {
    onRestoreRef.current = onRestore;
  }, [onRestore]);

  const cancelTimer = useCallback(() => {
    if (timerRef.current) {
      clearTimeout(timerRef.current);
      timerRef.current = null;
    }
  }, []);

  const flush = useCallback(() => {
    cancelTimer();
    const active = activeRef.current;
    if (!dirtyRef.current || !active.account) return;
    dirtyRef.current = false;
    store.write(active.sessionId, latestRef.current, active.account);
  }, [cancelTimer, store]);

  const releaseSuppression = useCallback(() => {
    // Effects for the state change caused by `clearDraft` run before this
    // timer, so the empty document is skipped while real typing still saves.
    setTimeout(() => {
      suppressSaveRef.current = false;
    }, 0);
  }, []);

  // Restore when the conversation changes. Read once, then let the editor own
  // the value; a later workspace-draft restore may append on top of it.
  const shownRef = useRef<string | null | undefined>(undefined);
  useEffect(() => {
    const before = activeRef.current;
    const sameConversation = before.sessionId === sessionId && shownRef.current === sessionId;
    if (sameConversation && !account) return; // Being asked again: the text stays its writer's.
    const isNamed =
      conversation !== undefined &&
      before.conversation === conversation &&
      shownRef.current === before.sessionId &&
      !before.sessionId &&
      Boolean(sessionId);
    activeRef.current = { sessionId, conversation, account };
    shownRef.current = sessionId;
    if (!enabled) return;
    if (isNamed) {
      if (!latestRef.current.text) return;
      store.clear(before.sessionId, before.account);
      dirtyRef.current = true; // Stored under the id by the effect below.
      return;
    }
    if (sameConversation && before.account === account) return;
    const draft = store.read(sessionId, account);
    const typed = sameConversation ? latestRef.current.text : "";
    if (typed) {
      const text = mergeDraftText(draft?.text, typed);
      dirtyRef.current = true;
      if (draft && text !== typed) onRestoreRef.current({ ...draft, text, selection: null });
      else timerRef.current = setTimeout(flush, SAVE_DELAY_MS);
      return;
    }
    suppressSaveRef.current = true;
    onRestoreRef.current(draft);
    releaseSuppression();
  }, [account, conversation, enabled, flush, releaseSuppression, sessionId, store]);

  // Debounced save. Selection is part of the draft so reopening a conversation
  // puts the caret back where the user left it.
  useEffect(() => {
    const wasEmpty = !latestRef.current.text;
    latestRef.current = { text: value, selection };
    if (!enabled) return;
    cancelTimer();
    if (suppressSaveRef.current) return;
    // Focusing an empty box moves its caret, which is no draft to store.
    if (!value && wasEmpty && !dirtyRef.current) return;
    dirtyRef.current = true;
    timerRef.current = setTimeout(flush, SAVE_DELAY_MS);
    return cancelTimer;
  }, [cancelTimer, enabled, flush, selection, sessionId, value]);

  // Flush on unmount and before switching conversations. The cleanup above has
  // cancelled the timer by then, so only the flag tells that a save is due.
  useEffect(() => {
    if (!enabled) return;
    return flush;
  }, [enabled, flush, sessionId]);

  // A reload or a closed tab runs no cleanup; the last keystrokes go here.
  useEffect(() => {
    if (!enabled) return;
    window.addEventListener("pagehide", flush);
    return () => window.removeEventListener("pagehide", flush);
  }, [enabled, flush]);

  const clearDraft = useCallback(() => {
    if (!enabled) return;
    cancelTimer();
    dirtyRef.current = false;
    suppressSaveRef.current = true;
    store.clear(activeRef.current.sessionId, activeRef.current.account);
    releaseSuppression();
  }, [cancelTimer, enabled, releaseSuppression, store]);

  return { clearDraft };
}

