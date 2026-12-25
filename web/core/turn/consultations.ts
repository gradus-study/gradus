// MIT-licensed project file (not derived from DeepTutor sources).
/** What the tutor asked an outside agent, and what came back. */
import type { StreamEvent } from "./protocol";
import { toolResultMetadata } from "./tool-event";

export interface Consultation {
  /** The name is the one the student gave it; `kind` says which program it is. Either can be empty
   *  while it is still at work. */
  agent: { name: string; kind: string };
  question: string;
  /** Empty until it is done. */
  answer: string;
  /** `stopped`: the turn ended before there was an answer. */
  state: "asking" | "answered" | "failed" | "stopped";
  /** Why it failed, in the server's words. Absent when the agent was not asked at all. */
  problem?: string;
}

// The result is written for the tutor: `ConsultSubagentTool` ends it with a line on how often it
// can still ask.
const NOTE = /\n\n\[[^\n]*\]$/;
// Only in this line do old answers name the agent.
const OLD_NOTE =
  /\[(?:\d+ consult\(s\) left with (.+) this turn\.|No consults left with (.+) — answer the user now\.)\]$/;
/** The short form of a saved answer ends a long text with this. */
const CUT = "...[truncated]";
const NO_ANSWER = /^\[The agent returned no answer: ([\s\S]*)\]$/;

/** The consultations among some events, by the id of their call. */
export function consultationsOf(
  events: readonly StreamEvent[], isWriting: boolean,
): Map<string, Consultation> {
  const found = new Map<string, Consultation>();
  const failed = new Set<string>();
  for (const { type, content, metadata } of events) {
    const id = String(metadata?.call_id ?? "");
    if (type === "tool_call" && content === "consult_subagent" && id) {
      const args = metadata.args as Record<string, unknown> | undefined;
      found.set(id, {
        agent: { name: "", kind: "" }, question: String(args?.question ?? ""), answer: "",
        state: isWriting ? "asking" : "stopped",
      });
      continue;
    }
    const consultation = found.get(id);
    if (!consultation) continue;
    const { agent } = consultation;
    if (metadata.subagent_name) agent.name = String(metadata.subagent_name);
    if (metadata.subagent_kind) agent.kind = String(metadata.subagent_kind);
    if (metadata.trace_kind === "call_status" && metadata.call_state === "error") failed.add(id);
    if (type !== "tool_result") continue;
    const details = toolResultMetadata(metadata);
    const oldNote = OLD_NOTE.exec(content);
    agent.name ||= String(details?.subagent_name ?? oldNote?.[1] ?? oldNote?.[2] ?? "");
    agent.kind ||= String(details?.subagent_kind ?? "");
    const isFailed = details?.success === false || failed.has(id);
    consultation.state = isFailed ? "failed" : "answered";
    // A call that did not get as far as the agent has no number, and its result only tells the
    // tutor what to do instead.
    if (details?.consult_index === undefined) {
      consultation.state = "failed";
      continue;
    }
    const noAnswer = NO_ANSWER.exec(content);
    const note = details.consult_remaining === undefined ? null : NOTE.exec(content);
    // Every answer has the note, unless its end was cut off.
    if (noAnswer || (!note && !content.endsWith(CUT))) {
      consultation.state = "failed";
      consultation.problem = noAnswer?.[1] ?? content;
    } else {
      consultation.answer = note ? content.slice(0, note.index) : content;
    }
  }
  return found;
}
