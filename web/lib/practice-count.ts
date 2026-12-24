// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * How many questions a practice set asks for.
 *
 * The number is a browser preference, not an account setting: chapter
 * practice and free practice keep separate keys so choosing ten questions for
 * one chapter does not change the free-practice default. Storage can be
 * unavailable (private mode, blocked cookies), so every read and write falls
 * back to the default instead of throwing; the shared storage boundary owns
 * the browser access.
 */

import {
  browserStorage,
  defineStorageKey,
  type StorageStore,
} from "@/shared/storage";

export const PRACTICE_COUNT_DEFAULT = 5
export const PRACTICE_COUNT_MIN = 1
export const PRACTICE_COUNT_MAX = 20

export type PracticeCountKind = 'chapter' | 'free'

/** Clamp anything a stored value or an input can hold to 1–20; junk means the default. */
export function clampPracticeCount(value: unknown): number {
  const parsed =
    typeof value === 'number' ? value : Number.parseInt(String(value ?? ''), 10)
  if (!Number.isFinite(parsed)) return PRACTICE_COUNT_DEFAULT
  return Math.min(PRACTICE_COUNT_MAX, Math.max(PRACTICE_COUNT_MIN, Math.round(parsed)))
}

const isPracticeCount = (value: unknown): value is number =>
  typeof value === "number" &&
  Number.isInteger(value) &&
  value >= PRACTICE_COUNT_MIN &&
  value <= PRACTICE_COUNT_MAX;

const STORAGE_KEYS = {
  chapter: defineStorageKey<number>({
    name: "practice.count.chapter",
    scope: "local",
    version: 1,
    fallback: PRACTICE_COUNT_DEFAULT,
    validate: isPracticeCount,
  }),
  free: defineStorageKey<number>({
    name: "practice.count.free",
    scope: "local",
    version: 1,
    fallback: PRACTICE_COUNT_DEFAULT,
    validate: isPracticeCount,
  }),
} satisfies Record<PracticeCountKind, unknown>;

export function readPracticeCount(
  kind: PracticeCountKind,
  storage: Pick<StorageStore, "read"> = browserStorage,
): number {
  return clampPracticeCount(storage.read(STORAGE_KEYS[kind]))
}

/** Store the clamped value (written when practice actually starts) and return it. */
export function savePracticeCount(
  kind: PracticeCountKind,
  value: unknown,
  storage: Pick<StorageStore, "write"> = browserStorage,
): number {
  const count = clampPracticeCount(value)
  // `write` returns false instead of throwing when storage is blocked; the
  // preference is a convenience and must not stop practice.
  storage.write(STORAGE_KEYS[kind], count)
  return count
}
