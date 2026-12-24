// Modified by the Gradus project, 2026.
import { activeWorkspaceId, scopedUrl } from "@/lib/workspace-scope";

const inWorkspace = (path: string, id: string) => id ? scopedUrl(path, id) : path;

/** Canonical browser routes for personalized learning. Never use these for API requests. */
export const LEARNING_HUB = '/learning'
export const PRACTICE_HOME = `${LEARNING_HUB}/practice`
export const MASTERY_HOME = `${LEARNING_HUB}/mastery`
export const READER_HOME = `${LEARNING_HUB}/reader`

const segment = (value: string) => encodeURIComponent(value.trim())

/** The Gradus reader opens a knowledge-base document at a page. */
export function readerPageRoute(
  bookId: string,
  pageId?: string | null,
  options: { source?: string | null; workspaceId?: string } = {},
): string {
  const query = new URLSearchParams()
  if (pageId?.trim()) query.set("page", pageId.trim())
  if (options.source?.trim()) query.set("source", options.source.trim())
  const suffix = query.size ? `?${query.toString()}` : ""
  return inWorkspace(`${READER_HOME}/${segment(bookId)}${suffix}`, options.workspaceId ?? activeWorkspaceId())
}
/** Gradus: a course's detail page, opened from "My learning" and the sidebar's course folders. */
export function courseDetailRoute(courseId: string): string {
  return `${LEARNING_HUB}/courses/${segment(courseId)}`
}
export function masteryTopicRoute(pathId: string, workspaceId = activeWorkspaceId()): string {
  return inWorkspace(`${MASTERY_HOME}/${segment(pathId)}`, workspaceId)
}
/**
 * Learning conversations are chat conversations in learning mode: one
 * chat page for both modes. A conversation on the server opens at
 * `/chat/<id>`, whatever its mode; the mode is the conversation's own.
 */
export function chatSessionRoute(sessionId: string, workspaceId = activeWorkspaceId()): string {
  return inWorkspace(`/chat/${segment(sessionId)}`, workspaceId)
}
/** The query that opens a new conversation in learning mode on `/chat`. */
export const LEARNING_MODE_PARAM = 'mode'
export const LEARNING_MODE_VALUE = 'learning'
export const LEARNING_PATH_PARAM = 'path'
export const LEARNING_KIND_PARAM = 'kind'
/**
 * A new learning conversation: without a course, or on a course's
 * path in one of its conversation types (study is the default).
 */
export function learningChatRoute(
  { pathId, kind }: { pathId?: string | null; kind?: string | null } = {},
  workspaceId = activeWorkspaceId(),
): string {
  const params = new URLSearchParams({ [LEARNING_MODE_PARAM]: LEARNING_MODE_VALUE })
  if (pathId?.trim()) params.set(LEARNING_PATH_PARAM, pathId.trim())
  if (kind && kind !== 'study') params.set(LEARNING_KIND_PARAM, kind)
  return inWorkspace(`/chat?${params.toString()}`, workspaceId)
}
/** What a `/chat` URL asks a new conversation to be; null for normal mode. */
export function learningChatRequest(
  search: Pick<URLSearchParams, 'get'> | null | undefined,
): { pathId: string | null; kind: string } | null {
  if (search?.get(LEARNING_MODE_PARAM) !== LEARNING_MODE_VALUE) return null
  return {
    pathId: search.get(LEARNING_PATH_PARAM)?.trim() || null,
    kind: search.get(LEARNING_KIND_PARAM)?.trim() || 'study',
  }
}
export function practiceRoute(query?: URLSearchParams, workspaceId = activeWorkspaceId()): string {
  const suffix = query?.toString();
  return inWorkspace(`${PRACTICE_HOME}${suffix ? `?${suffix}` : ""}`, workspaceId);
}

export function questionBankRoute(query?: URLSearchParams, workspaceId = activeWorkspaceId()): string {
  const suffix = query?.toString();
  return inWorkspace(`/space/questions${suffix ? `?${suffix}` : ""}`, workspaceId);
}
