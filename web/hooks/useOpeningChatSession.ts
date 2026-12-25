// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useSyncExternalStore } from "react";

import {
  openingChatSession,
  subscribeToOpeningChatSession,
} from "@/lib/chat-opening";

export function useOpeningChatSession(): string | null {
  return useSyncExternalStore(
    subscribeToOpeningChatSession,
    openingChatSession,
    () => null,
  );
}
