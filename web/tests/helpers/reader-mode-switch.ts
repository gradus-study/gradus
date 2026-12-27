// MIT-licensed project file (not derived from DeepTutor sources).
// Assertions shared by reader mode switch scenarios.

import { expect } from "vitest";

export function assertNoReaderWrites(reported: string[], saved: string[]) {
  expect(reported).toEqual([]);
  expect(saved).toEqual([]);
}
