// MIT-licensed project file (not derived from DeepTutor sources).
import { useSyncExternalStore } from "react";

import {
  currentUrl,
  movedFileCount,
  subscribeToUploads,
  uploadsVersion,
} from "@/features/chat/controllers/uploads";

/** Render again whenever an upload of this page moves on. */
export function useUploads(): void {
  useSyncExternalStore(subscribeToUploads, uploadsVersion, () => 0);
}

/** `currentUrl`, followed while the component is shown. */
export function useCurrentUrl(url: string | undefined): string | undefined {
  return useSyncExternalStore(
    subscribeToUploads,
    () => currentUrl(url),
    () => url,
  );
}

/** Render again when files of this page move into a conversation. */
export function useMovedFiles(): void {
  useSyncExternalStore(subscribeToUploads, movedFileCount, () => 0);
}
