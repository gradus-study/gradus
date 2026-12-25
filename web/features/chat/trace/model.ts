// Modified by the Gradus project, 2026.
import type { StreamEvent } from "@/features/chat/model/protocol";

export type { TraceDisplayItem, TraceItem, TraceMetadata } from "@/core/turn/trace-steps";

export type ResearchStageId =
  | "understand"
  | "decompose"
  | "evidence"
  | "result";

export interface ResearchStageCard {
  id: ResearchStageId;
  title: string;
  hint: string;
  events: StreamEvent[];
}

export type StreamingMode =
  | "reasoning"
  | "tool_using"
  | "responding"
  | "responded"
  | "planning"
  | "exploring"
  | "quizzing"
  | "reflecting";
