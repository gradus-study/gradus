// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useEffect } from "react";

import { handleShortcutHelpKey } from "@/lib/shortcut-help";

/**
 * The `?` / Ctrl-⌘-/ help hotkey for surfaces without a shell hotkey handler
 * (the standalone settings shell). The workspace shells call
 * `handleShortcutHelpKey` from their existing listener instead of mounting
 * this hook, so the keys are never bound twice.
 */
export function useShortcutHelpHotkey(): void {
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      handleShortcutHelpKey(event);
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);
}
