"use client";

// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * Which sections of a course outline the learner has opened.
 *
 * Every list starts folded; the choice is remembered per page scope (a draft path, a course path)
 * in localStorage, so a reload does not undo it. Storage failures only cost the memory, never the
 * toggle — `browserStorage` swallows a disabled or full store.
 *
 * localStorage is an external store here rather than state filled by an effect: the page renders
 * the saved state on the client and the folded state on the server, so hydration stays equal.
 */

import { useCallback, useSyncExternalStore } from "react";

import { browserStorage } from "@/shared/storage";

const STORAGE_PREFIX = "gradus.expanded-sections.v1";
const EMPTY: Record<string, boolean> = {};

function storageKey(scope: string): string {
  return `${STORAGE_PREFIX}:${scope}`;
}

function readExpanded(scope: string, raw: string | null): Record<string, boolean> {
  if (!raw) return EMPTY;
  try {
    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return EMPTY;
    const out: Record<string, boolean> = {};
    for (const [id, value] of Object.entries(parsed)) {
      if (id && value === true) out[id] = true;
    }
    return out;
  } catch {
    return EMPTY;
  }
}

function writeExpanded(scope: string, value: Record<string, boolean>): void {
  try {
    browserStorage.writeRaw("local", storageKey(scope), JSON.stringify(value));
  } catch {
    // The toggle still works for this visit.
  }
}

/** One cached object per scope keeps `getSnapshot` referentially stable between renders. */
const cache = new Map<string, { raw: string | null; value: Record<string, boolean> }>();
const listeners = new Set<() => void>();

function notify(): void {
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  const onStorage = (event: StorageEvent) => {
    if (!event.key || event.key.startsWith(STORAGE_PREFIX)) {
      cache.clear();
      notify();
    }
  };
  window.addEventListener("storage", onStorage);
  return () => {
    listeners.delete(listener);
    window.removeEventListener("storage", onStorage);
  };
}

function getSnapshot(scope: string): Record<string, boolean> {
  let raw: string | null = null;
  try {
    raw = browserStorage.readRaw("local", storageKey(scope));
  } catch {
    raw = null;
  }
  const cached = cache.get(scope);
  if (cached && cached.raw === raw) return cached.value;
  const value = readExpanded(scope, raw);
  cache.set(scope, { raw, value });
  return value;
}

function serverSnapshot(): Record<string, boolean> {
  return EMPTY;
}

export interface ExpandedSections {
  isOpen: (id: string) => boolean;
  toggle: (id: string) => void;
}

export function useExpandedSections(scope: string): ExpandedSections {
  const snapshot = useCallback(() => getSnapshot(scope), [scope]);
  const expanded = useSyncExternalStore(subscribe, snapshot, serverSnapshot);
  const toggle = useCallback(
    (id: string) => {
      const current = getSnapshot(scope);
      const next = { ...current, [id]: !current[id] };
      if (!next[id]) delete next[id];
      writeExpanded(scope, next);
      cache.clear();
      notify();
    },
    [scope],
  );
  const isOpen = useCallback((id: string) => expanded[id] === true, [expanded]);
  return { isOpen, toggle };
}
