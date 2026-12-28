// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useCallback, useEffect, useState } from "react";

import type { SettingsAccess } from "@/features/settings/navigation/settings-access";
import { apiFetch, apiUrl } from "@/core/http/client";

export type LibraryLoadState = "loading" | "ready" | "unavailable" | "error";

export interface LibraryStorageOutcome {
  kind: LibraryLoadState;
  bytes: number;
}

/**
 * The Library tab's storage probe, shared by the rail (which hides the tab
 * when a role has no rows) and the tab itself. Discovery is closed to learner
 * accounts with learning restrictions (403): for them the row is omitted entirely.
 * Retry is only meaningful for transient failures (network / 5xx), so a 4xx
 * outcome is cached as "unavailable" and never retried automatically.
 * The cache is keyed on the account id: signing in as someone else (or out)
 * must never reuse the previous account's probe.
 */
let probe: {
  owner: string | null;
  promise: Promise<LibraryStorageOutcome>;
} | null = null;

export function resetLibraryProbeCache(): void {
  probe = null;
}

export function probeLibraryStorage(
  force = false,
  owner: string | null = null,
): Promise<LibraryStorageOutcome> {
  if (!probe || force || probe.owner !== owner) {
    const promise = (async (): Promise<LibraryStorageOutcome> => {
      try {
        const response = await apiFetch(
          apiUrl("/api/settings/workspace/data/discover"),
        );
        if (!response.ok) {
          return {
            kind: response.status >= 500 ? "error" : "unavailable",
            bytes: 0,
          };
        }
        const payload = (await response.json()) as {
          features?: { feature: string; bytes: number }[];
        };
        const kb = (payload.features ?? []).find(
          (feature) => feature.feature === "knowledge_bases",
        );
        return { kind: "ready", bytes: kb?.bytes ?? 0 };
      } catch {
        return { kind: "error", bytes: 0 };
      }
    })();
    probe = { owner, promise };
  }
  return probe.promise;
}

export function useLibraryStorage(access: SettingsAccess) {
  const [outcome, setOutcome] = useState<LibraryStorageOutcome>({
    kind: "loading",
    bytes: 0,
  });
  const owner = access.userId ?? null;
  // A pure read resolves through `apply`, keeping the mount effect clear of
  // react-hooks/set-state-in-effect.
  const apply = useCallback((next: LibraryStorageOutcome) => {
    setOutcome(next);
  }, []);

  useEffect(() => {
    void probeLibraryStorage(false, owner).then(apply);
  }, [apply, owner]);

  const retry = useCallback(() => {
    setOutcome({ kind: "loading", bytes: 0 });
    void probeLibraryStorage(true, owner).then(apply);
  }, [apply, owner]);

  // The Library tab shows the same rows for every role now (the engine
  // configuration moved to the admin Models & services group), so the same
  // rule hides it for anyone whose discovery is closed: no rows, no tab.
  const available = outcome.kind !== "unavailable";

  return { state: outcome.kind, bytes: outcome.bytes, available, retry };
}
