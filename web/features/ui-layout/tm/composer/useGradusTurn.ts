// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useCallback, useEffect, useState } from "react";

import { useChatStateAdapter } from "@/features/chat/ChatStateAdapter";
import { applyWebSearchSwitch, WEB_SEARCH_TOOL } from "@/lib/web-search-tool";

/**
 * The Gradus web search switch, per conversation: on by default for a new
 * chat; a conversation opened from the server keeps what its last turn sent
 * (the session stores its tools), so turning it off stays off for that
 * conversation, including after its draft gets a server id. Null while the
 * switch does not apply (search unavailable, or the conversation still
 * loading — its stored tools are not known yet).
 */
export function useWebSearchChoice({ available, loading }: { available: boolean; loading: boolean }) {
  const { state } = useChatStateAdapter();
  // Only what the learner switched in this tab; everything else is derived.
  const [choices, setChoices] = useState<Record<string, boolean>>({});
  const key = state.sessionKey;
  const on: boolean | null =
    !available || !key || loading
      ? null
      : (choices[key] ??
        // A conversation on the server: what its turns have been sending.
        // A new one: on (the turn tools below then carry it into the
        // session, so it survives the draft getting its server id).
        (state.sessionId ? state.enabledTools.includes(WEB_SEARCH_TOOL) : true));
  const setOn = useCallback(
    (next: boolean) => {
      if (key) setChoices((previous) => ({ ...previous, [key]: next }));
    },
    [key],
  );
  return { on, setOn };
}

/**
 * The tools a chat turn sends: the user's Settings choice within what the
 * mode allows, with the Gradus web search switch applied on top (null leaves
 * Settings in charge). Kept in the conversation's state, which is what the
 * next turn is built from.
 */
export function useTurnTools({
  settingsTools,
  allowedTools,
  webSearchOn,
}: {
  /** The user's enabled optional tools; null until read. */
  settingsTools: readonly string[] | null;
  allowedTools: readonly string[];
  webSearchOn: boolean | null;
}) {
  const { state, setTools } = useChatStateAdapter();
  useEffect(() => {
    if (settingsTools === null) return;
    const allowed = new Set(allowedTools);
    const next = applyWebSearchSwitch(
      settingsTools.filter((tool) => allowed.has(tool)),
      webSearchOn,
      allowedTools,
    );
    const current = state.enabledTools;
    const same = current.length === next.length && current.every((tool, index) => tool === next[index]);
    if (!same) setTools(next);
  }, [allowedTools, setTools, settingsTools, state.enabledTools, webSearchOn]);
}

/**
 * Learning mode's model is the teaching pipeline's choice: the
 * conversation carries no model of its own, so its turns send no
 * `llm_selection`.
 */
export function useTeachingModelTurn(active: boolean) {
  const { state, setLLMSelection } = useChatStateAdapter();
  useEffect(() => {
    if (active && state.llmSelection) setLLMSelection(null);
  }, [active, setLLMSelection, state.llmSelection]);
}
