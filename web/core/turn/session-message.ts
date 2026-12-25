// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/lib/session-api.ts.
import type { StreamEvent } from "./protocol";
import type { MessageTraceMetadata } from "./trace-memory";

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
