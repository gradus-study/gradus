// Modified by the Gradus project, 2026.
import { scopedUrl } from "@/lib/workspace-scope";
import { sessionWorkspaceId } from "@/lib/session-api";
/**
 * Which surface a conversation belongs to — the one place that decides.
 *
 * A mastery study conversation is an ordinary chat session that happens to
 * carry `mastery_path_id` in its preferences. Two surfaces need to read that:
 * the sidebar, to file the conversation under its topic, and the learning
 * overviews. It opens on `/chat` like any conversation: learning is a mode
 * of the one chat page, not a page of its own.
 *
 * Workspace mode and path id are both required. The capability is a per-turn
 * action (Chat, Quiz, Research, ...), so it never decides which product
 * surface owns the conversation.
 *
 */

import type { SessionSummary } from "@/lib/session-api";

export function masteryPathIdOf(session: SessionSummary): string {
  const preferences = session.preferences;
  if (!preferences) return "";
  if (preferences.workspace_mode !== "mastery_path") return "";
  return String(preferences.mastery_path_id || "");
}

/**
 * A tutoring conversation opened from the learning home that has no
 * path yet (its first turn had not filed it under a course).
 */
export function isUnfiledMasterySession(
  session: Pick<SessionSummary, "preferences">,
): boolean {
  const preferences = session.preferences;
  return Boolean(
    preferences &&
    preferences.workspace_mode === "mastery_path" &&
    !String(preferences.mastery_path_id || "").trim(),
  );
}

/** Where clicking this conversation should land. */
export function sessionRoute(session: SessionSummary): string {
  return scopedUrl(surfaceRoute(session), sessionWorkspaceId(session));
}

function surfaceRoute(session: SessionSummary): string {
  const sessionId = encodeURIComponent(session.session_id);
  // A learning conversation (on a path or not yet) is a chat conversation in
  // learning mode: it falls through to `/chat/<id>` below.
  return `/chat/${sessionId}`;
}
