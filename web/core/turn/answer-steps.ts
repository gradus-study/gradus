// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/features/chat/ChatStateAdapter.tsx.
/** The steps behind each answer, read in full from the server only while the student looks at them. */
import type { Conversations } from "./conversation-reducer";
import type { StreamEvent } from "./protocol";
import type { MessageTracePage } from "./session-message";
import {
  TraceCache,
  compactTracePreview,
  type MessageTraceMetadata,
  type TraceSnapshot,
} from "./trace-memory";

export interface AnswerStepsServer {
  getMessageTrace(
    sessionId: string,
    messageId: number,
    afterSeq?: number,
    signal?: AbortSignal,
  ): Promise<MessageTracePage>;
}

export interface AnswerSteps {
  /** Read the steps of a saved answer. Does nothing when they are all there or still being added. */
  show(sessionId: string, messageId: number): Promise<void>;
  /** Go back to the few steps shown before. */
  hide(sessionId: string, messageId: number): void;
  /** The student is in this conversation now: hide the steps of every other. */
  hideOthers(sessionId: string): void;
  /** This conversation is about to be read again, with none of its steps open. */
  startOver(sessionId: string): void;
  /** Stop what is still being read. */
  stop(): void;
  /** Stop, and forget what was open. */
  reset(): void;
}

export function createAnswerSteps(
  conversations: Conversations,
  server: AnswerStepsServer,
): AnswerSteps {
  // What the answers whose steps are open showed before, by "<conversation>:<message>".
  const opened = new TraceCache();
  const reading = new Map<string, AbortController>();

  const collapse = (snapshots: Iterable<[string, TraceSnapshot]>) => {
    for (const [key, snapshot] of snapshots) {
      const [sessionId, messageId] = key.split(":");
      conversations.dispatch({
        type: "SET_MESSAGE_TRACE",
        key: sessionId,
        messageId: Number(messageId),
        events: snapshot.events,
        trace: snapshot.metadata ?? {},
      });
    }
  };

  async function show(sessionId: string, messageId: number): Promise<void> {
    const key = `${sessionId}:${messageId}`;
    if (opened.has(key) || reading.has(key)) return;
    const session = conversations.get().sessions[sessionId];
    if (!session || session.isStreaming || session.status === "running") return;
    const message = session.messages.find(
      (item) => item.id === messageId && item.role === "assistant",
    );
    if (!message?.trace?.turn_id) return;
    // Already holding the whole thing — the turn that just finished keeps
    // its events. Fetching would replace them with an identical list and
    // repaint the trace for nothing.
    if (
      !message.trace.truncated &&
      (message.events?.length ?? 0) >= (message.trace.total ?? 0)
    ) {
      return;
    }

    const controller = new AbortController();
    reading.set(key, controller);
    try {
      const events: StreamEvent[] = [];
      let afterSeq = 0;
      let page: MessageTracePage | null = null;
      for (let pageCount = 0; pageCount < 1000; pageCount += 1) {
        page = await server.getMessageTrace(
          sessionId,
          messageId,
          afterSeq,
          controller.signal,
        );
        if (controller.signal.aborted) return;
        events.push(...page.events);
        if (page.complete || page.next_seq == null) break;
        if (page.next_seq <= afterSeq) return;
        afterSeq = page.next_seq;
      }
      if (!page || controller.signal.aborted) return;
      const metadata: MessageTraceMetadata = {
        turn_id: page.turn_id,
        total: page.total,
        last_seq: page.last_seq,
        truncated: false,
        // The turn's span is measured over the whole stream and the trace
        // pages do not carry it, so dropping it here left the duration to be
        // re-derived from whatever events came back — and a turn that read
        // "11s" while collapsed read "12s" the moment it was opened.
        ...(typeof message.trace.started_at === "number"
          ? { started_at: message.trace.started_at }
          : {}),
        ...(typeof message.trace.ended_at === "number"
          ? { ended_at: message.trace.ended_at }
          : {}),
      };
      const preview = compactTracePreview(message.events ?? []);
      const evicted = opened.retain(key, {
        events: preview.events,
        metadata: message.trace,
      });
      collapse(evicted);
      conversations.dispatch({
        type: "SET_MESSAGE_TRACE",
        key: sessionId,
        messageId,
        events,
        trace: metadata,
      });
    } catch (reason) {
      if (!(reason instanceof DOMException && reason.name === "AbortError")) {
        console.warn("Failed to load message trace", reason);
      }
    } finally {
      if (reading.get(key) === controller) {
        reading.delete(key);
      }
    }
  }

  function hide(sessionId: string, messageId: number): void {
    const key = `${sessionId}:${messageId}`;
    reading.get(key)?.abort();
    reading.delete(key);
    const preview = opened.release(key);
    if (preview) collapse([[key, preview]]);
  }

  const stop = () => {
    reading.forEach((controller) => controller.abort());
    reading.clear();
  };

  return {
    show,
    hide,
    hideOthers(sessionId) {
      for (const [key, controller] of reading) {
        if (key.startsWith(`${sessionId}:`)) continue;
        controller.abort();
        reading.delete(key);
      }
      collapse(opened.releaseExcept(sessionId));
    },
    startOver(sessionId) {
      // Other conversations' opened traces go back to their previews, as on
      // any switch; this one's are moot, its messages are read afresh.
      // Clearing outright left those traces whole in memory for good.
      collapse(opened.releaseExcept(sessionId));
      opened.clear();
    },
    stop,
    reset() {
      stop();
      opened.clear();
    },
  };
}
