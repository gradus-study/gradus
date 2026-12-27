// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/features/chat/trace/selectors.ts.
/** The steps of the work behind an answer, and which of them are worth showing. */
import type { StreamEvent } from "./protocol";

export interface TraceMetadata {
  call_id?: string;
  phase?: string;
  label?: string;
  call_kind?: string;
  trace_role?: string;
  trace_group?: string;
  trace_kind?: string;
  trace_id?: string;
  call_state?: string;
  call_role?: string;
  answer_visible?: boolean;
  reasoning_chars?: number;
  finish_reason?: string;
  requested_max_tokens?: number;
  usage_reported?: boolean;
  prompt_tokens?: number | "unavailable";
  completion_tokens?: number | "unavailable";
  total_tokens?: number | "unavailable";
  reasoning_tokens?: number | "unavailable";
  output_chars?: number;
  content_chars?: number;
  tool_call_chars?: number;
  tool_call_count?: number;
  reasoning_budget_exhausted?: boolean;
  absorbed_into_final?: boolean;
  step_id?: string;
  round?: number;
  query?: string;
  tool_name?: string;
  tool_source?: string;
  tool_provider?: string;
  /**
   * The engine a retrieval / search call actually ran on ("perplexity",
   * "library_search", …). The retrieval pipeline puts it here on its progress
   * events; a tool's own `ToolResult.metadata` arrives under
   * `tool_metadata` instead (see below).
   */
  provider?: string;
  /**
   * A tool's own returned metadata. `tool_dispatch` nests `ToolResult.metadata`
   * under this key rather than merging it into the event metadata, so anything
   * a tool reports about itself is one level down.
   */
  tool_metadata?: Record<string, unknown>;
  progress_fraction?: number;
  elapsed_s?: number;
  block_id?: string;
  trace_layer?: string;
  output_mode?: string;
  quality?: string;
  sources?: Array<Record<string, unknown>>;
  question_index?: number;
  total_questions?: number;
  qa_pair?: Record<string, unknown>;
  research_status_key?: string;
  topic_index?: number | string;
  topic_title?: string;
  report_part?: string;
  section_index?: number | string;
  section_count?: number | string;
  section_title?: string;
  subagent_channel?: string;
  subagent_kind?: string;
  subagent_name?: string;
  consult_index?: number;
  subagent_merge_id?: string;
}

export interface TraceItem {
  callId: string;
  events: StreamEvent[];
}

export type TraceDisplayItem =
  | { kind: "trace"; trace: TraceItem }
  | { kind: "step"; stepId: string; traces: TraceItem[] };

export function getTraceMeta(event: StreamEvent): TraceMetadata {
  return (event.metadata ?? {}) as TraceMetadata;
}

export function getTraceCallKind(events: StreamEvent[]): string {
  for (const event of events) {
    const value = getTraceMeta(event).call_kind;
    if (value) return String(value);
  }
  return "";
}

export function getTraceGroup(events: StreamEvent[]): string {
  for (const event of events) {
    const value = getTraceMeta(event).trace_group;
    if (value) return String(value);
  }
  return "";
}

export function groupTraceEvents(events: StreamEvent[]): TraceItem[] {
  const groups = new Map<string, StreamEvent[]>();
  for (const event of events) {
    // Older turns stored server log lines in this layer; never show them.
    if (getTraceMeta(event).trace_layer === "raw") continue;
    const callId = String(getTraceMeta(event).call_id || "");
    if (!callId) continue;
    const group = groups.get(callId);
    if (group) group.push(event);
    else groups.set(callId, [event]);
  }
  return [...groups].map(([callId, groupedEvents]) => ({
    callId,
    events: groupedEvents,
  }));
}

export function isChatLoopAnswerContent(event: StreamEvent): boolean {
  return (
    event.type === "content" &&
    getTraceMeta(event).call_kind === "agent_loop_round"
  );
}

export function groupHasTraceSubstance(events: StreamEvent[]): boolean {
  return events.some((event) => {
    if (
      event.type === "tool_call" ||
      event.type === "tool_result" ||
      event.type === "error"
    ) {
      return true;
    }
    if (event.type === "thinking" || event.type === "observation") {
      return Boolean(event.content.trim());
    }
    if (event.type === "progress") {
      return (
        getTraceMeta(event).trace_kind !== "call_status" &&
        Boolean(event.content.trim())
      );
    }
    if (event.type === "content") {
      return (
        !isChatLoopAnswerContent(event) &&
        Boolean(event.content.trim())
      );
    }
    return false;
  });
}

export function selectTraceDisplayItems(
  traceGroups: TraceItem[],
): TraceDisplayItem[] {
  const items: TraceDisplayItem[] = [];
  let currentStep: string | null = null;
  let stepTraces: TraceItem[] = [];
  const flush = () => {
    if (currentStep !== null && stepTraces.length) {
      items.push({ kind: "step", stepId: currentStep, traces: stepTraces });
    }
    currentStep = null;
    stepTraces = [];
  };

  for (const group of traceGroups) {
    const meta = getTraceMeta(group.events[0]);
    const groupType = getTraceGroup(group.events);
    const stepId = meta.step_id ? String(meta.step_id) : "";
    const kind = getTraceCallKind(group.events);
    if (kind === "llm_final_response") continue;
    if (
      group.events.some(
        (event) => getTraceMeta(event).absorbed_into_final === true,
      )
    )
      continue;
    if (!groupHasTraceSubstance(group.events)) continue;

    if (groupType === "react_round" && stepId) {
      if (currentStep === stepId) stepTraces.push(group);
      else {
        flush();
        currentStep = stepId;
        stepTraces = [group];
      }
    } else if (currentStep !== null && kind !== "llm_generation") {
      stepTraces.push(group);
    } else {
      flush();
      items.push({ kind: "trace", trace: group });
    }
  }
  flush();
  return items;
}

export function hasRenderableCallTrace(events: StreamEvent[]): boolean {
  return selectTraceDisplayItems(groupTraceEvents(events)).length > 0;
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
