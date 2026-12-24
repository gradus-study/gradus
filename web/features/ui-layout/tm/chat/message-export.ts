// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * One reply, taken out of the conversation (the message actions): its
 * Markdown file. The PDF export builds its document
 * from the same Markdown in `reply-pdf.ts`.
 */
import { buildChatMarkdown, downloadChatMarkdown, type ExportableMessage } from "@/lib/chat-export";

export interface ReplyTurn {
  /** The question the reply answers; empty when it has none (an opening turn). */
  question: string;
  answer: string;
  capability?: string;
  sessionId?: string | null;
  messageId?: number | null;
}

const TITLE_LIMIT = 80;

/** A turn is named by its question, as whole-conversation saves are. */
export function replyTitle(turn: ReplyTurn, fallback: string): string {
  const line = turn.question.trim().split("\n")[0]?.trim() ?? "";
  return (line || fallback).slice(0, TITLE_LIMIT);
}

function turnMessages(turn: ReplyTurn): ExportableMessage[] {
  const messages: ExportableMessage[] = [];
  if (turn.question.trim()) messages.push({ role: "user", content: turn.question });
  messages.push({ role: "assistant", content: turn.answer, capability: turn.capability });
  return messages;
}

export function replyMarkdown(turn: ReplyTurn, title: string, exportedAt?: Date): string {
  return buildChatMarkdown(turnMessages(turn), { title, exportedAt });
}

export function downloadReplyMarkdown(turn: ReplyTurn, title: string): void {
  downloadChatMarkdown(turnMessages(turn), { title });
}
