"use client";
// Modified by the Gradus project, 2026.

import { useEffect, useSyncExternalStore } from "react";
import { useRouter } from "next/navigation";
import { legacySettingsDestination } from "@/features/settings/navigation/settings-pages";
import { SETTINGS_ANCHOR_EVENT } from "@/features/settings/navigation/settings-scroll";
import SettingsPageContent from "@/components/settings/SettingsPageContent";

function subscribeToHash(onStoreChange: () => void): () => void {
  window.addEventListener("hashchange", onStoreChange);
  window.addEventListener(SETTINGS_ANCHOR_EVENT, onStoreChange);
  return () => {
    window.removeEventListener("hashchange", onStoreChange);
    window.removeEventListener(SETTINGS_ANCHOR_EVENT, onStoreChange);
  };
}

/**
 * The settings root. A pre-upgrade `#section` bookmark is rewritten to
 * `/settings/<key>`; without a fragment the shell decides what to show — the
 * tab list on mobile, the first tab on desktop.
 */
export default function SettingsEntry() {
  const router = useRouter();
  // The hash is client-only state: the server snapshot is empty, and the
  // store re-renders on hashchange / in-app anchor events. Reading it in a
  // useState initializer would disagree with the server render (hydration).
  const hash = useSyncExternalStore(
    subscribeToHash,
    () => window.location.hash,
    () => "",
  );
  const rawKey = hash.replace(/^#/, "").split("?")[0];
  useEffect(() => {
    if (!rawKey) return;
    router.replace(
      legacySettingsDestination(hash, window.location.search),
      { scroll: false },
    );
  }, [hash, rawKey, router]);
  if (rawKey) return <div className="min-h-48" aria-busy="true" />;
  return <SettingsPageContent section="" />;
}
