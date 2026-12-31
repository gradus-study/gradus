// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/lib/session-api.ts.
import type { LLMSelection, StreamEvent } from "./protocol";
import type { MessageTraceMetadata } from "./trace-memory";

/** Recovery must either wait for a live turn or stop for manual verification. */
export class SubmissionRecoveryError extends Error {
  constructor(readonly reason: "pending" | "review") {
    super(`Submission recovery ${reason}`);
  }
}

/** A message as the server stores it. */
export interface SessionMessage {
  id: number;
  session_id: string;
  role: "user" | "assistant" | "system";
  content: string;
  capability?: string;
  events: StreamEvent[];
  attachments: Array<{
    type: string;
    filename?: string;
    base64?: string;
    url?: string;
    mime_type?: string;
    id?: string;
    extracted_text?: string;
    generated?: boolean;
    size_bytes?: number;
    origin?: "workspace";
    workspace_id?: string;
    workspace_item_id?: string;
    relative_path?: string;
    sha256?: string;
    title?: string;
    caption?: string;
  }>;
  metadata?: Record<string, unknown> & {
    orphaned_failed_turn?: OrphanedFailedTurn;
  };
  trace?: MessageTraceMetadata;
  created_at: number;
  /** Edit-branching: id of the message this row continues. `null` for the
   *  first message in a session. Siblings share the same parent. */
  parent_message_id?: number | null;
}

/** A persisted failed turn with a saved user row but no assistant reply. */
export interface OrphanedFailedTurn {
  turn_id: string;
  error: string;
  failure_code: string;
  retryable: boolean;
  finished_at: number;
}

export interface MessageTracePage {
  session_id: string;
  message_id: number;
  turn_id?: string | null;
  events: StreamEvent[];
  total: number;
  last_seq: number;
  next_seq: number | null;
  complete: boolean;
}

export interface SessionPreferences {
  workspace_id?: string | null;
  capability?: string;
  /** Stable learning surface, independent of the action used for a turn. */
  workspace_mode?: "mastery_path" | "";
  tools?: string[];
  knowledge_bases?: string[];
  language?: string;
  llm_selection?: LLMSelection | null;
  /** Persistent mastery state associated with this conversation. */
  mastery_path_id?: string;
  /** "outline" | "study" | "review" — what this mastery conversation is for. */
  mastery_session_mode?: string;
  /** Create mode: the artifact kind ("skill" | "persona") every turn of this
   *  conversation authors towards; "" / absent when not in create mode. */
  create_target?: string;
  /** Session-level persona preference; "" / absent = Default (no persona). */
  persona?: string;
  /** What this conversation narrowed its skill / MCP reach to. Absent or empty
   *  means it inherits everything its workspace allows. */
  skills?: string[];
  mcp?: string[];
  /** Edit-branching: maps a parent_message_id → the child id currently
   *  shown at that branch point. Missing keys default to the latest
   *  sibling (most recently created child). */
  selected_branches?: Record<string, number>;
  /** The conversation a side chat was opened beside. */
  parent_session_id?: string;
  /** ``selection_tutor`` marks a side chat (the name predates side chats). */
  session_kind?: "chat" | "selection_tutor";
  /** ``selection`` tutored one passage; ``conversation`` is about the whole
   *  parent conversation. Written by the backend on each side-chat turn. */
  tutor_scope?: "selection" | "conversation";
  /** The passage a ``selection`` thread was opened from, clipped by the server. */
  tutor_selected_text?: string;
  /** The message a side chat was opened from; absent for a bare side chat and
   *  for threads created before this was recorded. Drives the message-level
   *  Little Tutor entry. */
  tutor_source_message_id?: number | string | null;
  /** Internal: the legacy-thread backfill has already run for this row, so a
   *  detached thread is not attached again. */
  tutor_source_backfill_attempted?: boolean;
  /** The book page whose tutor chat this is, written with the book's own record. */
  book_id?: string;
  book_page_id?: string;
  pinned?: boolean;
  archived?: boolean;
}

export interface ActiveTurnSummary {
  id: string;
  turn_id: string;
  session_id: string;
  capability: string;
  status: "running" | "completed" | "failed" | "cancelled" | "rejected";
  error: string;
  created_at: number;
  updated_at: number;
  finished_at?: number | null;
  last_seq: number;
}

export interface SessionDetail {
  id: string;
  session_id: string;
  title: string;
  created_at: number;
  updated_at: number;
  status?:
    "idle" | "running" | "completed" | "failed" | "cancelled" | "rejected";
  active_turn_id?: string;
  compressed_summary?: string;
  summary_up_to_msg_id?: number | string;
  preferences?: SessionPreferences;
  messages: SessionMessage[];
  active_turns?: ActiveTurnSummary[];
}

/** What the server answers when it has put a new message in the place of an unsent one. */
export type SubmissionReplacementReceipt = {
  status: "started" | "adopted"; session_id: string; submission_id: string;
  turn: { id: string; status: string };
};

/** Another page changed the conversation, so the server kept the request out.
 *  The message says so in the learner's language. */
export class ConversationChangedError extends Error {}
