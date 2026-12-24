"use client";
// MIT-licensed project file (not derived from DeepTutor sources).

import { ChevronDown, ChevronUp, X } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import type { MessageItem } from "@/features/chat/ChatStateAdapter";
import {
  buildChatSearchCues,
  stepTranscriptMatch,
  transcriptMatchIndexes,
} from "@/lib/transcript-search";

const SEARCH_INPUT_THROTTLE_MS = 200;

/**
 * Use the initial value immediately, then publish the latest value at most
 * once per interval. A streaming reply changes the message list on every
 * token, and flattening the whole visible branch for each one turns find into
 * a second copy of the transcript's render cost on the exact long chats this
 * bar exists for.
 */
function useThrottledValue<T>(value: T, intervalMs: number): T {
  const [throttled, setThrottled] = useState(value);
  const latestRef = useRef(value);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const lastUpdateRef = useRef(0);

  useEffect(() => {
    latestRef.current = value;
    if (timerRef.current) return;
    const wait = Math.max(0, intervalMs - (Date.now() - lastUpdateRef.current));
    timerRef.current = setTimeout(() => {
      timerRef.current = null;
      lastUpdateRef.current = Date.now();
      setThrottled(latestRef.current);
    }, wait);
  }, [intervalMs, value]);

  useEffect(
    () => () => {
      if (timerRef.current) clearTimeout(timerRef.current);
    },
    [],
  );

  return throttled;
}

/**
 * Find inside the visible branch of this conversation.
 *
 * A compact, transient bar rather than a panel: type, see "n/m", step with
 * Enter or the chevrons, leave with Escape. Matching is message-level because
 * the transcript's unit of navigation is a message; jumping flashes that row
 * with the same arrival class the turn navigator uses.
 */
export function ChatFindBar({
  messages,
  selectedBranches,
  onJump,
  onClose,
  focusRequest = 0,
}: {
  messages: MessageItem[];
  selectedBranches?: Record<string, number>;
  onJump: (key: string) => void;
  onClose: () => void;
  /** Changes whenever the shortcut asks for the input again, even if open. */
  focusRequest?: number;
}) {
  const { t } = useTranslation();
  const inputRef = useRef<HTMLInputElement>(null);
  const [query, setQuery] = useState("");
  const [selection, setSelection] = useState({ query: "", index: -1 });
  const searchMessages = useThrottledValue(messages, SEARCH_INPUT_THROTTLE_MS);

  const cues = useMemo(
    () => buildChatSearchCues(searchMessages, selectedBranches),
    [searchMessages, selectedBranches],
  );
  const matches = useMemo(
    () => transcriptMatchIndexes(cues, query),
    [cues, query],
  );

  useEffect(() => {
    inputRef.current?.focus();
  }, [focusRequest]);

  const jump = useCallback(
    (key: string) => {
      onJump(key);
    },
    [onJump],
  );

  // The first match is the selection for a fresh query; stepping writes an
  // explicit index. Deriving it keeps the reset out of an effect.
  const current = !matches.length
    ? -1
    : selection.query === query
      ? Math.min(Math.max(selection.index, 0), matches.length - 1)
      : 0;
  const activeKey = current >= 0 ? cues[matches[current]].key : null;

  useEffect(() => {
    if (activeKey) jump(activeKey);
  }, [activeKey, jump]);

  const step = (direction: 1 | -1) => {
    if (!matches.length) return;
    const next = stepTranscriptMatch(current, matches.length, direction);
    if (next < 0) return;
    setSelection({ query, index: next });
  };

  return (
    <div className="pointer-events-none absolute inset-x-0 top-2 z-30 flex justify-end px-6">
      <div
        role="search"
        className="pointer-events-auto flex items-center gap-1 rounded-xl border border-[var(--border)] bg-[var(--popover)] px-2 py-1 text-[var(--popover-foreground)] shadow-[0_10px_30px_-16px_var(--overlay)]"
      >
        <input
          ref={inputRef}
          type="search"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Escape") {
              event.preventDefault();
              onClose();
            } else if (event.key === "Enter") {
              event.preventDefault();
              step(event.shiftKey ? -1 : 1);
            }
          }}
          aria-label={t("Find in this conversation")}
          placeholder={t("Find in this conversation")}
          className="w-[min(220px,40vw)] border-0 bg-transparent px-1 text-[12.5px] outline-hidden placeholder:text-[var(--muted-foreground)]"
        />
        <span
          data-testid="chat-find-counter"
          aria-live="polite"
          className="min-w-8 text-center text-[11px] tabular-nums text-[var(--muted-foreground)]"
        >
          {matches.length ? `${current + 1}/${matches.length}` : "0/0"}
        </span>
        <button
          type="button"
          onClick={() => step(-1)}
          disabled={!matches.length}
          aria-label={t("Previous match")}
          className="inline-flex size-6 items-center justify-center rounded-md text-[var(--muted-foreground)] transition hover:bg-[var(--muted)] hover:text-[var(--foreground)] disabled:opacity-35"
        >
          <ChevronUp size={14} />
        </button>
        <button
          type="button"
          onClick={() => step(1)}
          disabled={!matches.length}
          aria-label={t("Next match")}
          className="inline-flex size-6 items-center justify-center rounded-md text-[var(--muted-foreground)] transition hover:bg-[var(--muted)] hover:text-[var(--foreground)] disabled:opacity-35"
        >
          <ChevronDown size={14} />
        </button>
        <button
          type="button"
          onClick={onClose}
          aria-label={t("Close find bar")}
          className="inline-flex size-6 items-center justify-center rounded-md text-[var(--muted-foreground)] transition hover:bg-[var(--muted)] hover:text-[var(--foreground)]"
        >
          <X size={14} />
        </button>
      </div>
    </div>
  );
}
