// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/features/chat/ChatStateAdapter.tsx.
import { hasPendingAskUserInMessages } from "./ask-user-state";
import type { SubmitUserReplyMessage } from "./protocol";
import type { MessageItem } from "./conversation-state";

/** Free text, or one answer for each question asked. `turnId` is the turn that asked: another version
 *  of the answer can be the one that waits. */
export type TutorReply =
  | string
  | { text?: string; answers?: Array<{ questionId: string; text: string }>; turnId?: string };

/** What takes the student's answer to the turn that waits for it; undefined when none does. */
export function replyCommand(
  { messages, activeTurnId, isStreaming }: {
    messages: Pick<MessageItem, "events">[]; activeTurnId: string | null; isStreaming: boolean;
  },
  given: TutorReply,
): SubmitUserReplyMessage | undefined {
  // A turn that waits can be shown as not running, so the question on screen counts too.
  if (!activeTurnId ||
      (!isStreaming && !hasPendingAskUserInMessages(messages, activeTurnId))) return undefined;
  const { text, answers, turnId } = typeof given === "string" ? { text: given } : given;
  if (turnId && turnId !== activeTurnId) return undefined;
  return {
    type: "submit_user_reply",
    turn_id: activeTurnId,
    ...(typeof text === "string" ? { text } : {}),
    ...(Array.isArray(answers) ? { answers } : {}),
  };
}
