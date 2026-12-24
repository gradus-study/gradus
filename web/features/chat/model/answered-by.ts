// MIT-licensed project file (not derived from DeepTutor sources).
import type { StreamEvent } from "@/features/chat/model/protocol";

/**
 * Set when academic affairs answered a turn that teaching passed on. The message keeps
 * the capability it was sent with, so that a retry starts with teaching again.
 */
export type AnsweredBy = "academic";

/** Live: academic affairs signs every event it writes. */
export function isAcademicEvent(event: StreamEvent): boolean {
  return event.source === "academic";
}

/** Stored: the answer's metadata says it. */
export function storedAnsweredBy(
  metadata: Record<string, unknown> | undefined,
): AnsweredBy | undefined {
  return metadata?.answered_by === "academic" ? "academic" : undefined;
}
