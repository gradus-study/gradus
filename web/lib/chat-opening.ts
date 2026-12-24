// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useSyncExternalStore } from "react";

export const COMPOSER_SLIDE_EASING = "cubic-bezier(0.16, 1, 0.3, 1)";
export const COMPOSER_OPEN_SLIDE_DURATION_MS = 250;
export const OPENING_CHAT_TIMEOUT_MS = 3000;

let openingSessionId: string | null = null;
let openingTimer: ReturnType<typeof setTimeout> | null = null;
const listeners = new Set<() => void>();

function clearOpeningTimer(): void {
  if (openingTimer !== null) {
    clearTimeout(openingTimer);
    openingTimer = null;
  }
}

function notify(): void {
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function getSnapshot(): string | null {
  return openingSessionId;
}

function getServerSnapshot(): string | null {
  return null;
}

/**
 * Extract the target sessionId if `path` points to `/chat/<sessionId>`,
 * or null for `/chat` (new chat) and non-chat routes.
 */
export function extractChatSessionId(path: string): string | null {
  const pathname = path.split(/[?#]/, 1)[0] ?? "";
  const match = pathname.match(/^\/chat\/([^/]+)$/);
  if (!match?.[1]) return null;
  try {
    return decodeURIComponent(match[1]).trim() || null;
  } catch {
    return match[1].trim() || null;
  }
}

/**
 * Synchronously mark an existing `/chat/<id>` session as opening before
 * `router.push` runs, so `ChatWorkspace` can switch to the bottom/loading
 * layout on the very next frame without waiting for Next.js route params.
 */
export function beginOpeningChatSession(sessionId: string | null): void {
  const normalized = sessionId?.trim() || null;
  clearOpeningTimer();
  if (normalized === null) {
    if (openingSessionId === null) return;
    openingSessionId = null;
    notify();
    return;
  }
  const changed = openingSessionId !== normalized;
  openingSessionId = normalized;
  // Guard against soft-lock if router.push fails or is cancelled without
  // updating sessionIdParam.
  openingTimer = setTimeout(() => {
    openingTimer = null;
    if (openingSessionId === normalized) {
      openingSessionId = null;
      notify();
    }
  }, OPENING_CHAT_TIMEOUT_MS);
  if (changed) notify();
}

export function beginOpeningChatRoute(path: string): void {
  beginOpeningChatSession(extractChatSessionId(path));
}

export function clearOpeningChatSession(sessionId?: string | null): void {
  if (openingSessionId === null) return;
  const normalized = sessionId?.trim() || null;
  if (normalized !== null && openingSessionId !== normalized) return;
  clearOpeningTimer();
  openingSessionId = null;
  notify();
}

export function clearOpeningChatRoute(path: string): void {
  clearOpeningChatSession(extractChatSessionId(path));
}

export function useOpeningChatSession(): string | null {
  return useSyncExternalStore(subscribe, getSnapshot, getServerSnapshot);
}
