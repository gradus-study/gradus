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
  /** Why it failed, in the server's words. */
  problem?: string;
}

// The result is written for the tutor: `ConsultSubagentTool` ends it with a line on how often it
// can still ask, which names the agent. Nothing else in a saved answer does.
const CONSULTS_LEFT =
  /\n\n\[(?:\d+ consult\(s\) left with (.+) this turn\.|No consults left with (.+) — answer the user now\.)\]$/;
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
    const left = CONSULTS_LEFT.exec(content);
    const noAnswer = NO_ANSWER.exec(content);
    agent.name ||= left?.[1] ?? left?.[2] ?? "";
    agent.kind ||= String(details?.subagent_kind ?? "");
    // A call that did not get as far as the agent has no number.
    if (noAnswer || details?.consult_index === undefined) {
      consultation.state = "failed";
      consultation.problem = noAnswer?.[1] ?? content;
    } else {
      consultation.state = failed.has(id) ? "failed" : "answered";
      consultation.answer = left ? content.slice(0, left.index) : content;
    }
  }
  return found;
}
