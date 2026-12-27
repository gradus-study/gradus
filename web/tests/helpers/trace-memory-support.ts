// Modified by the Gradus project, 2026.
// Builds stream events for trace memory tests.
import type { StreamEvent } from "../../features/chat/model/protocol";

export function event(
  type: StreamEvent["type"],
  content = "",
  metadata: Record<string, unknown> = {},
): StreamEvent {
  return {
    type,
    source: "chat",
    stage: "",
    content,
    metadata,
    timestamp: 1,
  };
}
