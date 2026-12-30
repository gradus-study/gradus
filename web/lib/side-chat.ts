// Modified by the Gradus project, 2026.
/**
 * A side chat: a conversation with Dito opened next to the main one, about
 * it, that never writes back into it. Dito reads the whole parent
 * conversation; a quoted passage rides along as an attachment.
 */

export interface SideChatContext {
  /** The conversation it is about; null when opened beside a draft, where
   *  there is nothing to read yet and the side chat simply stands alone. */
  parentSessionId: string | null;
  /** The tip of the branch the learner was looking at; null before a reply. */
  leafMessageId: number | null;
  /** The message the quoted passage came from, when this thread was opened
   *  from a selection. Null for a side chat about the whole conversation. */
  sourceMessageId?: number | string | null;
  /** Shown on the side chat's context card; never sent. */
  parentTitle?: string;
}

/** The turn fields that make a send a side-chat turn for ``context``. */
export function sideChatTurnConfig(
  context: SideChatContext,
): Record<string, unknown> {
  return {
    ...(context.parentSessionId
      ? {
          selection_tutor_context: {
            parent_session_id: context.parentSessionId,
            source_message_id: context.leafMessageId,
            // Which message the quote came from. The branch tip above is a
            // reading bound; this is what the message-level entry point files
            // the thread under. Sent every turn, like ``create_target``: null
            // is an explicit detach, and a new id moves the thread.
            quoted_message_id: context.sourceMessageId ?? null,
          },
        }
      : {}),
  };
}

/** A fresh side chat each time one is started; its thread is found again by
 *  session id once the backend assigns one. */
export function sideChatKey(parentSessionId: string | null): string {
  return `side-chat:${parentSessionId ?? "new"}:${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`;
}
