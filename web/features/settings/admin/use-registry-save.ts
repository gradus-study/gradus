"use client";
// MIT-licensed project file (not derived from DeepTutor sources).

import { useCallback, useEffect, useRef, useState } from "react";
import type { RegistryEdit } from "@/lib/provider-registry";
import { useSettings } from "@/features/settings/store/SettingsStore";

export type RegistrySaveStatus = "idle" | "saving" | "error";

export type RegistrySaveState = {
  status: RegistrySaveStatus;
  message: string | null;
};

const IDLE: RegistrySaveState = { status: "idle", message: null };

/**
 * Save one registry edit and keep a per-row status for it.
 *
 * The admin provider, model and task-model pages save each thing where it is
 * changed instead of staging a page-wide draft. A row only needs to know about
 * its own request, so statuses are keyed rather than global; a response that
 * lands after the editor is gone is dropped by the mounted guard.
 */
export function useRegistrySave() {
  const { saveRegistry, saveRegistryWithStatus } = useSettings();
  const [states, setStates] = useState<Record<string, RegistrySaveState>>({});
  const alive = useRef(true);
  useEffect(
    () => () => {
      alive.current = false;
    },
    [],
  );
  // `saveRegistryWithStatus` is optional in tests that mock the settings
  // context; the boolean method is always there.
  const detailed = saveRegistryWithStatus ?? null;

  const setState = useCallback((key: string, state: RegistrySaveState) => {
    if (!alive.current) return;
    setStates((current) => ({ ...current, [key]: state }));
  }, []);

  const save = useCallback(
    async (key: string, edit: RegistryEdit): Promise<boolean> => {
      setState(key, { status: "saving", message: null });
      let result: { ok: boolean; message: string | null };
      try {
        result = detailed
          ? await detailed(edit)
          : { ok: await saveRegistry(edit), message: null };
      } catch (error) {
        result = {
          ok: false,
          message: error instanceof Error ? error.message : String(error),
        };
      }
      setState(
        key,
        result.ok
          ? IDLE
          : { status: "error", message: result.message },
      );
      return result.ok;
    },
    [detailed, saveRegistry, setState],
  );

  const stateFor = useCallback(
    (key: string): RegistrySaveState => states[key] ?? IDLE,
    [states],
  );

  const reset = useCallback((key: string) => {
    setStates((current) => {
      if (!(key in current)) return current;
      const next = { ...current };
      delete next[key];
      return next;
    });
  }, []);

  return { save, stateFor, reset };
}
