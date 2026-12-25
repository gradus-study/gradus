// Modified by the Gradus project, 2026.
import { isAcademicEvent } from "@/features/chat/model/answered-by";
import type { StreamEvent } from "@/features/chat/model/protocol";
import { formatProgressLabel, type ToolProvider } from "@/lib/trace-tools";
import { getTraceMeta } from "@/core/turn/trace-steps";
import type { StreamingMode } from "./model";

export {
  getTraceCallKind,
  getTraceGroup,
  getTraceMeta,
  groupHasTraceSubstance,
  groupTraceEvents,
  hasRenderableCallTrace,
  isChatLoopAnswerContent,
  selectTraceDisplayItems,
} from "@/core/turn/trace-steps";

export function getTraceRole(events: StreamEvent[]): string {
  for (const event of events) {
    const value = getTraceMeta(event).trace_role;
    if (value) return String(value);
  }
  return "";
}

/**
 * The engine a retrieval or search call ran on, if it reported one.
 *
 * Two places to look, because the backend surfaces it two ways: the
 * retrieval pipeline tags its own progress events at the top level, while a
 * tool's `ToolResult.metadata` is nested under `tool_metadata` by
 * `tool_dispatch`. Both are read here so callers do not have to know which
 * kind of row they are holding.
 */
export function getCallProvider(events: StreamEvent[]): string {
  for (const event of events) {
    const meta = getTraceMeta(event);
    const nested = meta.tool_metadata;
    const value =
      (nested && typeof nested.provider === "string" ? nested.provider : "") ||
      meta.provider ||
      "";
    const trimmed = String(value).trim();
    if (trimmed && trimmed !== "none") return trimmed;
  }
  return "";
}

export function getToolProvider(events: StreamEvent[]): ToolProvider | null {
  for (const event of events) {
    const meta = getTraceMeta(event);
    if (meta.tool_source) {
      return {
        source: String(meta.tool_source),
        id: String(meta.tool_provider || ""),
      };
    }
  }
  return null;
}

export function getLatestToolProgress(events: StreamEvent[]): string {
  for (let index = events.length - 1; index >= 0; index -= 1) {
    const event = events[index];
    if (
      event.type === "progress" &&
      getTraceMeta(event).trace_kind === "tool_progress" &&
      event.content.trim()
    ) {
      return formatProgressLabel(event.content.trim());
    }
  }
  return "";
}

export function isTracePending(events: StreamEvent[]): boolean {
  let running = false;
  let terminal = false;
  for (const event of events) {
    const state = String(getTraceMeta(event).call_state || "");
    if (state === "running") running = true;
    if (state === "complete" || state === "error") terminal = true;
  }
  return running && !terminal;
}

/**
 * Has a round completed as the turn's terminal one?
 *
 * The chat loop's rounds all stream text, so "text is flowing" says nothing
 * about whether the turn is winding up. The round's own completion marker
 * does: ``finish`` is emitted only by a round that called no tools, which is
 * the one shape that ends the loop.
 *
 * Reads only the LATEST completed round, not "has one ever appeared" — a
 * token-truncated round is explicitly non-terminal, so once its own next round
 * completes, that marker supersedes this one.
 *
 * Legacy visibility metadata does not determine completion or suppress text.
 */
export function hasSettledFinalRound(events: StreamEvent[]): boolean {
  for (let idx = events.length - 1; idx >= 0; idx -= 1) {
    const meta = getTraceMeta(events[idx]);
    if (meta.trace_kind === "call_status" && meta.call_state === "complete") {
      return meta.call_role === "finish";
    }
  }
  return false;
}

export function detectStreamingMode(
  events: StreamEvent[],
  hasFinalContent: boolean,
  isStreaming: boolean,
): StreamingMode {
  if (!isStreaming) return "responded";
  for (let index = events.length - 1; index >= 0; index -= 1) {
    const event = events[index];
    const kind = getTraceMeta(event).call_kind || "";
    if (event.type === "tool_call") {
      if (event.stage === "exploring") return "exploring";
      if (event.stage === "quizzing") return "quizzing";
      return "tool_using";
    }
    if (event.type === "tool_result") continue;
    if (kind === "agent_loop_round") {
      return event.type === "content" ? "responding" : "exploring";
    }
    if (kind === "quiz_question_emitted") return "quizzing";
    if (kind === "tool_result_reflection") return "reflecting";
    if (event.type === "content" && kind === "llm_final_response") {
      if (event.stage === "exploring") return "exploring";
      return "responding";
    }
    if (kind === "llm_planning") return "planning";
    if (event.type === "thinking" && kind === "llm_reasoning") {
      if (event.stage === "exploring") return "exploring";
      if (event.stage === "quizzing") return "quizzing";
      return "reasoning";
    }
  }
  return hasFinalContent ? "responding" : "reasoning";
}

/** The stage of a teaching turn the interface has a short wording for. */
export type TeachingStage =
  | "progress_review"
  | "planning"
  | "retrieval"
  | "writing"
  | "review"
  | "output";

const TEACHING_STAGES = new Set<string>([
  "progress_review", "planning", "retrieval", "writing", "review", "output",
]);

/**
 * The stage the tutor has reached, read from the turn's own events so a turn
 * picked up after a refresh (its events replayed from the start) lands on the
 * stage it is at now. Null once the answer has started, when academic affairs
 * has taken the turn over, when the tutor's last status is closed, or when no valid stage field has been reported.
 */
export function currentTeachingStage(events: StreamEvent[]): TeachingStage | null {
  for (let index = events.length - 1; index >= 0; index -= 1) {
    const event = events[index];
    if (event.type === "content" || event.type === "done" || event.type === "error") {
      return null;
    }
    if (isAcademicEvent(event)) return null;
    if (event.type !== "progress") continue;
    const meta = (event.metadata ?? {}) as { tm_event?: unknown; tm_done?: unknown };
    if (meta.tm_event !== "status") continue;
    if (meta.tm_done === true) return null;
    return TEACHING_STAGES.has(event.stage) ? (event.stage as TeachingStage) : null;
  }
  return null;
}
