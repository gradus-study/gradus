// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/lib/message-content.ts.
export type MessageContentItem = {
  type: string;
  text?: string;
  content?: string;
  message?: string;
  url?: string;
  alt?: string;
};

export type RawMessageContent = unknown;

function stringifyObject(value: Record<string, unknown>): string {
  try {
    return JSON.stringify(value);
  } catch {
    return String(value);
  }
}

function normalizeObjectContent(item: Record<string, unknown>): string {
  for (const key of ["text", "content", "message", "alt"]) {
    const value = item[key];
    if (typeof value === "string" && value) return value;
  }
  if (item.type === "image" || item.type === "image_url") return "[image]";
  return stringifyObject(item);
}

export function normalizeMessageContent(content: RawMessageContent): string {
  if (content == null) return "";
  if (typeof content === "string") return content;
  if (Array.isArray(content)) {
    return content
      .map((item) => {
        if (item == null) return "";
        if (typeof item !== "object") return String(item);
        return normalizeObjectContent(item as Record<string, unknown>);
      })
      .filter(Boolean)
      .join(" ");
  }
  if (typeof content === "object") {
    return normalizeObjectContent(content as Record<string, unknown>);
  }
  return String(content);
}

export function truncateText(text: string, maxLength: number = 100): string {
  if (!text) return "";
  if (text.length <= maxLength) return text;
  return text.substring(0, maxLength) + "…";
}

/**
 * Backend grounding the user never typed (quiz scoring hand-off). It is
 * filtered from the bubble list in ``UserMessage``, so it must not earn
 * a tick either.
 */
const SYNTHETIC_USER_PREFIX = "[Quiz Performance]";

/**
 * A backend-synthesised quiz hand-off. ``UserMessage`` renders nothing for
 * it, so it has no ``data-turn-key`` row anchor and must stay out of both the
 * outline and search — otherwise a match points at a row that cannot be
 * scrolled to.
 */
export function isSyntheticUserMessage(
  message: { role: string; content: string },
): boolean {
  return (
    message.role === "user" &&
    message.content.startsWith(SYNTHETIC_USER_PREFIX)
  );
}
