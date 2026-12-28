// Modified by the Gradus project, 2026.
import { clearFailedSubmission } from "@/core/turn/failed-submissions";
import { scopedUrl } from "@/lib/workspace-scope";
import { notifySessionsChanged } from "@/lib/session-events";
import { apiFetch, apiUrl } from "@/core/http/client";
import { invalidateClientCache, withClientCache } from "@/core/client-cache";
import { expectJson } from "@/core/turn/conversation-server";
import type { SessionDetail, SessionPreferences } from "@/core/turn/session-message";

export type {
  ActiveTurnSummary,
  MessageTracePage,
  OrphanedFailedTurn,
  SessionDetail,
  SessionMessage,
  SessionPreferences,
  SubmissionReplacementReceipt,
} from "@/core/turn/session-message";
export { ConversationChangedError } from "@/core/turn/session-message";
export {
  deleteMessage,
  getMessageTrace,
  getSession,
  replaceSubmission,
  supportsSubmissionReplacement,
  updateBranchSelection,
  updateSessionTitle,
} from "@/core/turn/conversation-server";
export type { DeleteMessageResult } from "@/core/turn/conversation-server";
export type { MessageTraceMetadata } from "@/core/turn/trace-memory";

export interface SessionSummary {
  /** Authoritative storage scope, supplied by the account navigation index. */
  content_workspace_id?: string;
  id: string;
  session_id: string;
  title: string;
  created_at: number;
  updated_at: number;
  message_count: number;
  last_message: string;
  status?:
    "idle" | "running" | "completed" | "failed" | "cancelled" | "rejected";
  active_turn_id?: string;
  preferences?: SessionPreferences;
}

export interface SessionSearchResult extends SessionSummary {
  match_excerpt: string;
  match_role?: "user" | "assistant" | null;
  match_message_id?: number | string | null;
  match_created_at?: number | null;
}

export interface SessionSearchPage {
  sessions: SessionSearchResult[];
  total: number;
  limit: number;
  offset: number;
}

export interface QuizResultItem {
  question_id?: string;
  question: string;
  question_type?: string;
  options?: Record<string, string>;
  user_answer: string;
  correct_answer: string;
  explanation?: string;
  difficulty?: string;
  is_correct: boolean;
}

export async function listSessions(
  limit = 50,
  offset = 0,
  options?: { force?: boolean; workspaceId?: string; allWorkspaces?: boolean },
): Promise<SessionSummary[]> {
  const qs = new URLSearchParams({
    limit: String(limit),
    offset: String(offset),
  });
  if (options?.allWorkspaces) qs.set("all_workspaces", "true");
  if (options?.workspaceId !== undefined) qs.set("dt_workspace", options.workspaceId);
  return withClientCache<SessionSummary[]>(
    `sessions:${limit}:${offset}:${options?.allWorkspaces ? "account" : "scope"}${options?.workspaceId !== undefined ? `:workspace:${options.workspaceId}` : ""}`,
    async () => {
      const response = await apiFetch(
        apiUrl(`/api/sessions?${qs.toString()}`),
        {
          cache: "no-store",
        },
      );
      const data = await expectJson<{ sessions: SessionSummary[] }>(response);
      return data.sessions ?? [];
    },
    {
      force: options?.force,
      ttlMs: 15_000,
    },
  );
}

/** Fetch the complete session index in bounded pages for conversation organization. */
export async function listAllSessions(options?: {
  force?: boolean;
  allWorkspaces?: boolean;
}): Promise<SessionSummary[]> {
  const pageSize = 200;
  const sessions: SessionSummary[] = [];
  const seen = new Set<string>();
  for (let offset = 0; ; offset += pageSize) {
    const page = await listSessions(pageSize, offset, options);
    // Updates can move a row between offset pages while the index is loading.
    // Scope is part of identity: migration/imports can reuse a session id.
    for (const session of page) {
      const key = `${sessionWorkspaceId(session)}:${session.session_id}`;
      if (!seen.has(key)) { seen.add(key); sessions.push(session); }
    }
    if (page.length < pageSize) return sessions;
  }
}

export async function searchSessions(
  query: string,
  limit = 50,
  offset = 0,
  signal?: AbortSignal,
): Promise<SessionSearchPage> {
  const qs = new URLSearchParams({
    q: query,
    limit: String(limit),
    offset: String(offset),
  });
  const response = await apiFetch(apiUrl(`/api/sessions/search?${qs}`), {
    cache: "no-store",
    signal,
  });
  return expectJson<SessionSearchPage>(response);
}

/** Fetch every full-text search hit in bounded pages for the history console. */
export async function searchAllSessions(
  query: string,
  signal?: AbortSignal,
): Promise<SessionSearchResult[]> {
  const pageSize = 100;
  const sessions: SessionSearchResult[] = [];
  const seen = new Set<string>();
  for (let offset = 0; ; offset += pageSize) {
    const page = await searchSessions(
      query,
      pageSize,
      offset,
      signal,
    );
    for (const session of page.sessions) {
      const key = `${sessionWorkspaceId(session)}:${session.session_id}`;
      if (seen.has(key)) continue;
      seen.add(key);
      sessions.push(session);
    }
    if (sessions.length >= page.total || page.sessions.length < pageSize) {
      return sessions;
    }
  }
}

export type SessionOrganizationPatch = Partial<{
  workspace_id: string | null;
  parent_session_id: string;
  session_kind: "chat" | "selection_tutor";
  pinned: boolean;
  archived: boolean;
  /** Which message a Little Tutor thread is filed under; null detaches it. */
  tutor_source_message_id: number | string | null;
}>;

export async function updateSessionOrganization(
  sessionId: string,
  patch: SessionOrganizationPatch,
  workspaceId?: string,
): Promise<SessionDetail> {
  const response = await apiFetch(
    apiUrl(scopedUrl(`/api/sessions/${sessionId}/organization`, workspaceId)),
    {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(patch),
    },
  );
  const data = await expectJson<{ session: SessionDetail }>(response);
  invalidateClientCache("sessions:");
  notifySessionsChanged();
  return data.session;
}

/** A conversation's title, status and preferences — no transcript. */
export async function getSessionOrganization(
  sessionId: string,
  workspaceId?: string,
  signal?: AbortSignal,
): Promise<SessionSummary> {
  const response = await apiFetch(
    apiUrl(scopedUrl(`/api/sessions/${sessionId}/organization`, workspaceId)),
    { cache: "no-store", signal },
  );
  const data = await expectJson<{ session: SessionSummary }>(response);
  return data.session;
}

/** The side chats opened from a conversation, newest first. */
export async function listSessionThreads(
  sessionId: string,
  workspaceId?: string,
  signal?: AbortSignal,
): Promise<SessionSummary[]> {
  const response = await apiFetch(
    apiUrl(scopedUrl(`/api/sessions/${sessionId}/threads`, workspaceId)),
    { cache: "no-store", signal },
  );
  const data = await expectJson<{ threads: SessionSummary[] }>(response);
  return data.threads ?? [];
}

export async function deleteSession(sessionId: string, workspaceId?: string): Promise<void> {
  const response = await apiFetch(apiUrl(scopedUrl(`/api/sessions/${sessionId}`, workspaceId)), {
    method: "DELETE",
  });
  const data = await expectJson<{ deleted: boolean }>(response);
  if (!data.deleted) throw new Error("Session was not deleted");
  clearFailedSubmission(sessionId);
  invalidateClientCache("sessions:");
  notifySessionsChanged();
}

export async function recordQuizResults(
  sessionId: string,
  answers: QuizResultItem[],
  turnId?: string | null,
): Promise<void> {
  const response = await apiFetch(
    apiUrl(`/api/sessions/${sessionId}/quiz-results`),
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ answers, turn_id: turnId || "" }),
    },
  );
  await expectJson<{ recorded: boolean }>(response);
}

export function sessionWorkspaceId(session?: SessionSummary): string {
  return session?.content_workspace_id ?? session?.preferences?.workspace_id ?? '';
}
