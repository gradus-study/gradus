// Modified by the Gradus project, 2026.
import type { MessageItem } from "@/features/chat/ChatStateAdapter";
import {
  isSyntheticUserMessage,
  plainTextPreview,
  turnAnchorKey,
} from "@/lib/chat-outline";
import { buildDeepResearchMerge } from "@/lib/deep-research-report";
import { buildVisiblePath } from "@/lib/message-branches";

export type SearchableTranscriptCue = { text: string }

export interface ChatSearchCue {
  /** Matches the ``data-turn-key`` attribute on the rendered row. */
  key: string;
  /** Position within the visible branch. */
  index: number;
  text: string;
}

/**
 * The visible branch as searchable plain text, one cue per message.
 *
 * The walk is the same one the transcript and the outline use, so a search
 * never reveals a sibling branch the reader cannot see. Markdown is flattened
 * with the outline's preview extractor, keeping fenced code because the reader
 * can see it. Rows without a ``data-turn-key`` (system grounding, draft
 * notices, and a Deep Research follow-up folded into its parent) are skipped
 * so every match can be jumped to; the parent is indexed by its merged report,
 * which is the text actually rendered. Backend-synthesised user rows use the
 * same predicate ``UserMessage`` renders with, so a match is never indexed for
 * a row that has no anchor. The cap is only a guard against a pathological
 * paste, not a display budget.
 */
export function buildChatSearchCues(
  messages: MessageItem[],
  selectedBranches?: Record<string, number>
): ChatSearchCue[] {
  const { messages: visible } = buildVisiblePath(messages, selectedBranches)
  const { mergedByParent, followupIndices } = buildDeepResearchMerge(visible)
  const cues: ChatSearchCue[] = []
  visible.forEach((message, index) => {
    if (message.role === "system" || message.draftNotice) return
    if (isSyntheticUserMessage(message)) return
    if (followupIndices.has(index)) return
    const content =
      mergedByParent.get(index)?.mergedContent ?? message.content
    const text = plainTextPreview(content, 100_000, { keepCode: true })
    if (!text) return
    cues.push({ key: turnAnchorKey(message, index), index, text })
  })
  return cues
}

/** Return source cue indexes so filtered rows retain stable identity. */
export function transcriptMatchIndexes(
  cues: readonly SearchableTranscriptCue[],
  query: string
): number[] {
  const needle = query.trim().toLocaleLowerCase()
  if (!needle) return []
  const matches: number[] = []
  cues.forEach((cue, index) => {
    if (cue.text.toLocaleLowerCase().includes(needle)) matches.push(index)
  })
  return matches
}

/** Move through a filtered match list, wrapping at either end. */
export function stepTranscriptMatch(
  current: number,
  matchCount: number,
  direction: 1 | -1
): number {
  if (matchCount <= 0) return -1
  if (current < 0 || current >= matchCount) {
    return direction === 1 ? 0 : matchCount - 1
  }
  return (current + direction + matchCount) % matchCount
}
