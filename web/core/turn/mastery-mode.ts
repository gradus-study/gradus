// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/lib/mastery-mode.ts.
/**
 * What a mastery conversation is doing right now — the client's half of
 * ``deeptutor/capabilities/mastery/mode.py``.
 *
 * Three modes, and the conversation moves between them: the outline mode
 * designs the map, study works it forward, review re-tests what is already
 * mastered. The tutor switches with `mastery_mode`; the learner switches by
 * pressing one of the three above the transcript.
 *
 * It is not a label. The server refuses a tool that does not belong to the
 * current mode, so this is what the conversation can actually do — which is
 * why the UI shows all three and marks the live one, rather than naming the
 * current one and leaving the others to be guessed at.
 */

export const MASTERY_MODES = ["outline", "study", "review"] as const;

export type MasteryMode = (typeof MASTERY_MODES)[number];

/** Mirrors the server: an unknown mode is shown as the ordinary study mode. */
export const DEFAULT_MASTERY_MODE: MasteryMode = "study";

export function normalizeMasteryMode(value: unknown): MasteryMode {
  const candidate = String(value ?? "")
    .trim()
    .toLowerCase();
  return (MASTERY_MODES as readonly string[]).includes(candidate)
    ? (candidate as MasteryMode)
    : DEFAULT_MASTERY_MODE;
}
