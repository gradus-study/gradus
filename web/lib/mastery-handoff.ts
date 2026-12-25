// Modified by the Gradus project, 2026.
import type { StudyLink } from "@/core/turn/study-links";
import { chatSessionRoute, learningChatRoute } from "@/lib/learning-routes";

export {
  studyLinkOf as masteryHandoffFrom,
  studyLinksOf as extractMasteryHandoffs,
  type StudyLink as MasteryHandoffPayload,
  type StudyLinkKind as MasteryHandoffKind,
} from "@/core/turn/study-links";

/**
 * Resolve a hand-off to an in-app route.
 *
 * A new learning conversation on that topic is the chat page in learning mode
 * on its path, which is exactly what `kind: "new"` means; an existing one is
 * the conversation itself. The ids are percent-encoded rather than
 * trusted — they reached us through a model, and a path segment is the one
 * place a stray slash would change which page opens.
 */
export function masteryHandoffHref(payload: StudyLink): string {
  return payload.kind === "open"
    ? chatSessionRoute(payload.session_id)
    : learningChatRoute({ pathId: payload.path_id });
}
