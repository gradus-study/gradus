"use client";
// Modified by the Gradus project, 2026.

import { usePathname, useRouter } from "next/navigation";

import { extractChatSessionId } from "@/lib/chat-opening";

export function shouldRevalidateCachedSession(input: {
  routeSessionId: string | null;
  selectedSessionId: string | null;
  hasCachedMessages: boolean;
  isStreaming: boolean;
}): boolean {
  return Boolean(
    input.routeSessionId &&
    input.hasCachedMessages &&
    !input.isStreaming &&
    input.routeSessionId === input.selectedSessionId,
  );
}

export function useChatRouteSession() {
  const router = useRouter();
  // Route params stay behind when only the address changes; see moveWithinChat.
  const sessionId = extractChatSessionId(usePathname() ?? "");
  return { router, sessionId };
}
